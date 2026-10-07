"""Bounded, cancellable local Faster Whisper inference in an owned process."""

import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from workers.model_manager.usage import mark
from workers.rendering.media import MediaAbort
from workers.transcription.model import MAX_OUTPUT_BYTES, TranscriptionError


def _child_environment() -> dict[str, str]:
    permitted = {"path", "systemroot", "windir", "temp", "tmp", "pathext", "lang", "lc_all"}
    environment = {key: value for key, value in os.environ.items() if key.lower() in permitted}
    environment.update(
        {
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONUTF8": "1",
            "HF_HUB_OFFLINE": "1",
            "HF_DATASETS_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
            "DO_NOT_TRACK": "1",
        }
    )
    return environment


def _stop_owned(process):
    if process.poll() is None:
        try:
            process.terminate()
        except OSError:
            if process.poll() is not None:
                return
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


class FasterWhisperTranscriber:
    def __init__(self, model_dir: Path, *, timeout_seconds: float = 300, cpu_threads: int = 4):
        if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 7200:
            raise ValueError("Invalid ASR timeout")
        if type(cpu_threads) is not int or not 1 <= cpu_threads <= 16:
            raise ValueError("Invalid ASR CPU thread count")
        self.model_dir = Path(model_dir)
        self.timeout_seconds, self.cpu_threads = timeout_seconds, cpu_threads

    def transcribe(
        self,
        audio: Path,
        *,
        source_origin_us: int = 0,
        source_duration_us: int,
        language: str | None = None,
        progress=None,
    ) -> dict:
        if (
            type(source_origin_us) is not int
            or abs(source_origin_us) > 14_400_000_000
            or type(source_duration_us) is not int
            or not 0 < source_duration_us <= 14_400_000_000
            or (
                language is not None
                and (not isinstance(language, str) or not re.fullmatch(r"[a-z]{2,3}", language))
            )
        ):
            raise TranscriptionError("ASR_REQUEST_INVALID", "Parâmetros de transcrição inválidos.")
        try:
            request = {
                "model_dir": str(self.model_dir.resolve(strict=True)),
                "audio": str(Path(audio).resolve(strict=True)),
                "source_origin_us": source_origin_us,
                "source_duration_us": source_duration_us,
                "language": language,
                "cpu_threads": self.cpu_threads,
            }
        except (OSError, ValueError):
            raise TranscriptionError(
                "ASR_SOURCE_MISSING", "Modelo ou áudio local indisponível."
            ) from None
        encoded_request = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
        if len(encoded_request) > 8192:
            raise TranscriptionError("ASR_REQUEST_INVALID", "Parâmetros de transcrição inválidos.")
        try:
            process = subprocess.Popen(
                [sys.executable, "-B", "-m", "workers.transcription.runner"],
                shell=False,
                env=_child_environment(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
            )
        except OSError:
            raise TranscriptionError(
                "ASR_PROCESS_UNAVAILABLE", "O processo local de transcrição não iniciou."
            ) from None
        events, finished = queue.Queue(maxsize=32), threading.Event()

        def read_output():
            total = 0
            try:
                while not finished.is_set():
                    line = process.stdout.readline(MAX_OUTPUT_BYTES + 1)
                    total += len(line)
                    oversized = total > MAX_OUTPUT_BYTES or len(line) > MAX_OUTPUT_BYTES
                    event = "oversized" if oversized else line
                    while not finished.is_set():
                        try:
                            events.put(event, timeout=0.1)
                            break
                        except queue.Full:
                            pass
                    if not line or oversized:
                        return
            except (OSError, ValueError):
                return

        reader = threading.Thread(target=read_output, daemon=True, name="studio-asr-output")
        deadline, last_callback, processed_us = time.monotonic() + self.timeout_seconds, 0.0, 0
        reader.start()
        try:
            process.stdin.write(encoded_request)
            process.stdin.close()
            while True:
                now = time.monotonic()
                if now >= deadline:
                    raise TranscriptionError(
                        "ASR_TIMEOUT", "A transcrição excedeu o limite de tempo."
                    )
                if progress and now - last_callback >= 0.5:
                    try:
                        progress({"stage": "transcription", "processed_us": processed_us})
                    except MediaAbort:
                        raise
                    except Exception:
                        raise TranscriptionError(
                            "ASR_CANCELLED", "A transcrição foi interrompida."
                        ) from None
                    last_callback = now
                try:
                    raw = events.get(timeout=min(0.1, deadline - now))
                except queue.Empty:
                    continue
                if raw == "oversized":
                    raise TranscriptionError(
                        "ASR_OUTPUT_LIMIT", "A transcrição excedeu os limites de saída."
                    )
                if not raw:
                    raise TranscriptionError(
                        "ASR_PROCESS_FAILED",
                        "O processo local de transcrição terminou sem resultado.",
                    )
                try:
                    event = json.loads(raw)
                except (ValueError, UnicodeError):
                    raise TranscriptionError(
                        "ASR_PROTOCOL_INVALID", "Resposta de transcrição inválida."
                    ) from None
                if not isinstance(event, dict):
                    raise TranscriptionError(
                        "ASR_PROTOCOL_INVALID", "Resposta de transcrição inválida."
                    )
                if event.get("type") == "progress":
                    value = event.get("processed_us")
                    if type(value) is not int or not 0 <= value <= source_duration_us:
                        raise TranscriptionError(
                            "ASR_PROTOCOL_INVALID", "Resposta de transcrição inválida."
                        )
                    processed_us = max(processed_us, value)
                elif event.get("type") == "error":
                    code = event.get("code", "ASR_INFERENCE_FAILED")
                    if not isinstance(code, str) or not re.fullmatch(r"ASR_[A-Z_]+", code):
                        code = "ASR_INFERENCE_FAILED"
                    raise TranscriptionError(code, "A transcrição local não pôde ser concluída.")
                elif event.get("type") == "result":
                    result = event.get("result")
                    if not isinstance(result, dict) or result.get("status") not in {
                        "COMPLETED",
                        "NO_SPEECH",
                    }:
                        raise TranscriptionError(
                            "ASR_PROTOCOL_INVALID", "Resposta de transcrição inválida."
                        )
                    process.wait(timeout=max(0.01, deadline - time.monotonic()))
                    if process.returncode:
                        raise TranscriptionError(
                            "ASR_PROCESS_FAILED", "O processo local de transcrição falhou."
                        )
                    mark("whisper-tiny")
                    return result
                else:
                    raise TranscriptionError(
                        "ASR_PROTOCOL_INVALID", "Resposta de transcrição inválida."
                    )
        except (OSError, subprocess.SubprocessError):
            raise TranscriptionError(
                "ASR_PROCESS_FAILED", "O processo local de transcrição falhou."
            ) from None
        finally:
            finished.set()
            _stop_owned(process)
            reader.join(timeout=2)
            for stream in (process.stdin, process.stdout):
                if stream is not None and not stream.closed:
                    stream.close()
