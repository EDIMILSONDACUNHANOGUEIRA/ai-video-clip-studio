"""Local media commands; sanitized errors and explicit timeline origins."""

from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path

ProgressCallback = Callable[[dict], None]
_STDERR_LIMIT = 8192
_STDOUT_LIMIT = 1024 * 1024
_PROXY_FILTER = (
    "scale=w='max(2,trunc(iw*sar*min(1,640/ih)/2)*2)'"
    ":h='max(2,trunc(ih*min(1,640/ih)/2)*2)',setsar=1"
)


class MediaError(Exception):
    """Public error that never contains command output or user media text."""

    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


class MediaAbort(MediaError):
    """Explicit control signal from the owner of a running media attempt.

    Unlike informational observer errors, this stops this subprocess group and is
    raised again on the calling thread so a lost lease cannot be hidden.
    """


def _source(path: Path) -> Path:
    try:
        resolved = Path(path).resolve(strict=True)
        if not resolved.is_file():
            raise OSError
    except (OSError, ValueError, RuntimeError):
        raise MediaError("media_source_missing", "A mídia local não está disponível.") from None
    return resolved


def _destination(path: Path, source: Path) -> Path:
    try:
        resolved = Path(path).resolve(strict=False)
        if resolved == source or resolved.exists():
            raise MediaError(
                "media_output_exists", "O destino já existe; nenhum arquivo foi sobrescrito."
            )
        if not resolved.parent.is_dir():
            raise MediaError("media_output_directory", "A pasta de saída não está disponível.")
    except (OSError, ValueError, RuntimeError):
        raise MediaError(
            "media_output_directory", "A pasta de saída não está disponível."
        ) from None
    return resolved


def _microseconds(value: object, *, required: bool = False) -> int | None:
    if value is None or value == "N/A":
        if required:
            raise MediaError(
                "media_duration_invalid", "A duração da mídia não pôde ser determinada."
            )
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite() or abs(number) > Decimal("1000000000000"):
            raise InvalidOperation
        return int((number * 1_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))
    except (InvalidOperation, ValueError, OverflowError):
        raise MediaError("media_timing_invalid", "A mídia contém tempos inválidos.") from None


def _positive_integer(value: object) -> int:
    try:
        number = int(value)
        if isinstance(value, bool) or str(number) != str(value) or number <= 0:
            raise ValueError
        return number
    except (ValueError, TypeError, OverflowError):
        raise MediaError("media_dimensions_invalid", "A resolução da mídia é inválida.") from None


def _stream_index(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 1023:
        raise MediaError("media_stream_invalid", "O índice do stream da mídia é inválido.")
    return value


def _stream_selector(kind: str, index: int | None, *, optional: bool = False) -> str:
    selector = f"0:{kind}:0" if index is None else f"0:{_stream_index(index)}"
    return selector + ("?" if optional else "")


def _signature(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            header = stream.read(32768)
    except OSError:
        raise MediaError("media_source_unreadable", "Não foi possível ler a mídia local.") from None
    extension = path.suffix.lower()
    if (
        len(header) >= 12
        and extension in {".mp4", ".mov"}
        and header[4:8] in {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"}
    ):
        return "isobmff"
    if extension == ".webm" and header[:4] == b"\x1a\x45\xdf\xa3":
        index = header.find(b"\x42\x82")
        if (
            index >= 0
            and index + 7 <= len(header)
            and header[index + 2] == 0x84
            and header[index + 3 : index + 7] == b"webm"
        ):
            return "webm"
    raise MediaError(
        "media_signature_invalid", "A assinatura e o formato do arquivo não são permitidos."
    )


def _terminate_group(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            taskkill = (
                Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
            )
            subprocess.run(
                [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        if process.poll() is None:
            process.kill()
    if process.poll() is None:
        process.kill()


class FFmpegRunner:
    def __init__(
        self,
        ffmpeg_path: str = "ffmpeg",
        ffprobe_path: str = "ffprobe",
        timeout_seconds: float = 120,
        *,
        cpu_threads: int | None = None,
    ):
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")
        self.ffmpeg_path, self.ffprobe_path = str(ffmpeg_path), str(ffprobe_path)
        self.timeout_seconds = timeout_seconds
        if cpu_threads is not None and (
            isinstance(cpu_threads, bool)
            or not isinstance(cpu_threads, int)
            or not 1 <= cpu_threads <= 16
        ):
            raise ValueError("cpu_threads must be an integer between 1 and 16")
        self.cpu_threads = cpu_threads
        self.total_deadline: float | None = None

    @contextmanager
    def total_budget(self, timeout_seconds: float | None = None):
        """One deadline for the complete preparation, including every subprocess."""
        previous = self.total_deadline
        seconds = self.timeout_seconds if timeout_seconds is None else timeout_seconds
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")
        deadline = time.monotonic() + seconds
        self.total_deadline = min(previous, deadline) if previous is not None else deadline
        try:
            yield
        finally:
            self.total_deadline = previous

    def _remaining_timeout(self) -> float:
        timeout = self.timeout_seconds
        if self.total_deadline is not None:
            timeout = min(timeout, self.total_deadline - time.monotonic())
        if timeout <= 0:
            raise MediaError(
                "media_timeout", "O processamento excedeu o limite de tempo configurado."
            )
        return timeout

    def _run(
        self,
        arguments: list[str],
        *,
        code: str,
        phase: str,
        progress: ProgressCallback | None = None,
    ) -> bytes:
        self._remaining_timeout()  # Never launch a new command after budget expiry.
        options = (
            {"start_new_session": True}
            if os.name != "nt"
            else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        )
        try:
            process = subprocess.Popen(
                arguments,
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                **options,
            )
        except OSError:
            raise MediaError(
                "media_binary_unavailable", "O executável de mídia não está disponível."
            ) from None
        stdout, stderr_tail = bytearray(), bytearray()
        oversized = threading.Event()
        aborts: list[MediaAbort] = []

        def read_stdout() -> None:
            assert process.stdout is not None
            if progress:
                while True:
                    line = process.stdout.readline(_STDOUT_LIMIT + 1)
                    if not line:
                        return
                    if len(line) > _STDOUT_LIMIT:
                        oversized.set()
                        continue
                    key, _, value = line.decode("ascii", errors="ignore").strip().partition("=")
                    event = None
                    if key == "out_time_us" and value.lstrip("-").isdigit():
                        event = {"phase": phase, "processed_us": max(0, int(value))}
                    elif key == "progress" and value == "end":
                        event = {"phase": phase, "complete": True}
                    if event:
                        try:
                            progress(event)
                        except MediaAbort as exc:
                            aborts.append(exc)
                            _terminate_group(process)
                            return
                        except Exception:
                            pass  # Observability cannot destroy a successful encode.
            else:
                while True:
                    chunk = process.stdout.read(65536)
                    if not chunk:
                        return
                    remaining = _STDOUT_LIMIT - len(stdout)
                    stdout.extend(chunk[: max(0, remaining)])
                    if len(chunk) > remaining:
                        oversized.set()

        def read_stderr() -> None:
            assert process.stderr is not None
            while True:
                chunk = process.stderr.read(65536)
                if not chunk:
                    return
                stderr_tail.extend(chunk)
                if len(stderr_tail) > _STDERR_LIMIT:
                    del stderr_tail[:-_STDERR_LIMIT]

        readers = [
            threading.Thread(target=read_stdout, daemon=True),
            threading.Thread(target=read_stderr, daemon=True),
        ]
        for reader in readers:
            reader.start()
        try:
            process.wait(timeout=self._remaining_timeout())
        except MediaError:
            _terminate_group(process)
            process.wait(timeout=5)
            raise
        except subprocess.TimeoutExpired:
            _terminate_group(process)
            process.wait(timeout=5)
            raise MediaError(
                "media_timeout", "O processamento excedeu o limite de tempo configurado."
            ) from None
        finally:
            for reader in readers:
                reader.join(timeout=5)
            if process.stdout:
                process.stdout.close()
            if process.stderr:
                process.stderr.close()
        if aborts:
            raise aborts[0]
        if oversized.is_set():
            raise MediaError(
                "media_probe_output_limit", "A saída técnica excedeu o limite permitido."
            )
        if process.returncode != 0:
            raise MediaError(code, "A mídia não pôde ser processada ou contém dados inválidos.")
        return bytes(stdout)

    def probe_json(self, source: Path) -> dict:
        source = _source(source)
        output = self._run(
            [
                self.ffprobe_path,
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-show_format",
                "-show_streams",
                "-of",
                "json",
                str(source),
            ],
            code="media_probe_failed",
            phase="probe",
        )
        try:
            data = json.loads(output)
            if not isinstance(data, dict) or not isinstance(data.get("streams"), list):
                raise ValueError
            if not isinstance(data.get("format", {}), dict) or any(
                not isinstance(stream, dict) for stream in data["streams"]
            ):
                raise ValueError
            return data
        except (ValueError, TypeError, UnicodeError):
            raise MediaError(
                "media_probe_invalid", "Os metadados da mídia são inválidos."
            ) from None

    def _input_command(self, source: Path, progress: ProgressCallback | None) -> list[str]:
        arguments = [self.ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin", "-n"]
        if progress:
            arguments.extend(["-progress", "pipe:1", "-nostats"])
        arguments.extend(["-protocol_whitelist", "file,pipe"])
        if self.cpu_threads is not None:
            arguments.extend(["-threads", str(self.cpu_threads)])
        arguments.extend(["-i", str(source)])
        return arguments

    def audio(
        self,
        source: Path,
        destination: Path,
        progress: ProgressCallback | None = None,
        *,
        audio_stream_index: int | None = None,
    ) -> Path:
        source = _source(source)
        destination = _destination(destination, source)
        arguments = self._input_command(source, progress)
        arguments.extend(
            [
                "-map",
                _stream_selector("a", audio_stream_index),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "pcm_s16le",
                "-f",
                "wav",
                str(destination),
            ]
        )
        self._run(arguments, code="media_audio_failed", phase="audio", progress=progress)
        return destination

    def proxy(
        self,
        source: Path,
        destination: Path,
        progress: ProgressCallback | None = None,
        *,
        video_stream_index: int | None = None,
        audio_stream_index: int | None = None,
    ) -> Path:
        source = _source(source)
        destination = _destination(destination, source)
        arguments = self._input_command(source, progress)
        index = arguments.index("-i")
        arguments[index:index] = ["-copyts", "-start_at_zero"]
        if self.cpu_threads is not None:
            arguments.extend(
                ["-threads", str(self.cpu_threads), "-filter_threads", str(self.cpu_threads)]
            )
        arguments.extend(
            [
                "-map",
                _stream_selector("v", video_stream_index),
                "-map",
                _stream_selector("a", audio_stream_index, optional=audio_stream_index is None),
                "-vf",
                _PROXY_FILTER,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "26",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "96k",
                "-movflags",
                "+faststart",
                "-f",
                "mp4",
                str(destination),
            ]
        )
        self._run(arguments, code="media_proxy_failed", phase="proxy", progress=progress)
        return destination

    def decode(
        self,
        source: Path,
        *,
        video_stream_index: int | None = None,
        audio_stream_index: int | None = None,
        progress: ProgressCallback | None = None,
    ) -> None:
        source = _source(source)
        arguments = self._input_command(source, progress)
        arguments.extend(
            [
                "-xerror",
                "-map",
                _stream_selector("v", video_stream_index, optional=video_stream_index is None),
                "-map",
                _stream_selector("a", audio_stream_index, optional=audio_stream_index is None),
                "-f",
                "null",
                "pipe:1",
            ]
        )
        self._run(arguments, code="media_decode_failed", phase="decode", progress=progress)


class MediaProbe:
    def __init__(self, runner: FFmpegRunner):
        self.runner = runner

    def inspect(
        self,
        path: Path,
        max_duration_seconds: float = 7200,
        max_width: int = 3840,
        max_height: int = 2160,
    ) -> dict:
        source = _source(path)
        family = _signature(source)
        data = self.runner.probe_json(source)
        format_data = data.get("format") or {}
        formats = set(str(format_data.get("format_name", "")).split(","))
        if (family == "isobmff" and not formats.intersection({"mov", "mp4"})) or (
            family == "webm" and "webm" not in formats
        ):
            raise MediaError(
                "media_container_mismatch",
                "A assinatura e o container detectado são inconsistentes.",
            )
        video = next(
            (
                s
                for s in data["streams"]
                if s.get("codec_type") == "video"
                and not (s.get("disposition") or {}).get("attached_pic")
            ),
            None,
        )
        audio = next((s for s in data["streams"] if s.get("codec_type") == "audio"), None)
        if not video or not video.get("codec_name") or video.get("codec_name") == "unknown":
            raise MediaError(
                "media_video_missing", "A fonte precisa conter um stream de vídeo válido."
            )
        width, height = (
            _positive_integer(video.get("width")),
            _positive_integer(video.get("height")),
        )
        if max(width, height) > max(max_width, max_height) or min(width, height) > min(
            max_width, max_height
        ):
            raise MediaError(
                "media_resolution_limit", "A resolução excede os limites configurados."
            )
        format_duration = _microseconds(format_data.get("duration"))
        video_duration = _microseconds(video.get("duration"))
        duration_us = video_duration if video_duration is not None else format_duration
        if duration_us is None or duration_us <= 0:
            raise MediaError("media_duration_invalid", "A duração precisa ser positiva e finita.")
        if duration_us > _microseconds(max_duration_seconds, required=True):
            raise MediaError("media_duration_limit", "A duração excede o limite configurado.")
        video_start = _microseconds(video.get("start_time"))
        audio_start = _microseconds(audio.get("start_time")) if audio else None
        format_start = _microseconds(format_data.get("start_time"))
        origin = video_start if video_start is not None else (format_start or 0)
        rotation = 0
        try:
            rotation = int((video.get("tags") or {}).get("rotate", 0))
            for side_data in video.get("side_data_list", []):
                if "rotation" in side_data:
                    rotation = int(side_data["rotation"])
        except (ValueError, TypeError, OverflowError):
            raise MediaError("media_rotation_invalid", "A rotação da mídia é inválida.") from None
        sar_value = str(video.get("sample_aspect_ratio") or "1:1")
        try:
            sar = (
                Fraction(sar_value.replace(":", "/"))
                if sar_value not in {"N/A", "0:1"}
                else Fraction(1)
            )
            display_width = width * sar
            if (
                sar <= 0
                or max(display_width, height) > max(max_width, max_height)
                or min(display_width, height) > min(max_width, max_height)
            ):
                raise ValueError
        except (ValueError, ZeroDivisionError):
            raise MediaError(
                "media_aspect_limit", "A proporção de pixels excede os limites permitidos."
            ) from None
        return {
            "duration_us": duration_us,
            "width": width,
            "height": height,
            "format_name": str(format_data.get("format_name")),
            "container_family": family,
            "has_audio": audio is not None,
            "video_stream_index": _stream_index(video.get("index")),
            "audio_stream_index": _stream_index(audio.get("index")) if audio else None,
            "video_codec": video.get("codec_name"),
            "audio_codec": audio.get("codec_name") if audio else None,
            "video_start_us": video_start,
            "audio_start_us": audio_start,
            "format_start_us": format_start,
            "canonical_origin_us": origin,
            "canonical_origin_estimated": video_start is None,
            "audio_origin_us": (audio_start - origin) if audio_start is not None else None,
            "rotation_degrees": rotation,
            "time_base": video.get("time_base"),
            "avg_frame_rate": video.get("avg_frame_rate"),
            "r_frame_rate": video.get("r_frame_rate"),
            "sample_aspect_ratio": video.get("sample_aspect_ratio"),
            "audio_sample_rate": audio.get("sample_rate") if audio else None,
        }

    def inspect_audio(self, path: Path) -> dict:
        source = _source(path)
        try:
            with source.open("rb") as stream:
                header = stream.read(12)
        except OSError:
            raise MediaError(
                "media_source_unreadable", "Não foi possível ler a mídia local."
            ) from None
        if header[:4] not in {b"RIFF", b"RF64"} or header[8:12] != b"WAVE":
            raise MediaError("media_audio_invalid", "O áudio preparado não é WAV válido.")
        data = self.runner.probe_json(source)
        audio = next((s for s in data["streams"] if s.get("codec_type") == "audio"), None)
        if (
            not audio
            or audio.get("codec_name") != "pcm_s16le"
            or str(audio.get("sample_rate")) != "16000"
            or audio.get("channels") != 1
        ):
            raise MediaError(
                "media_audio_invalid", "O áudio preparado não corresponde a PCM16 mono 16 kHz."
            )
        duration = _microseconds(
            audio.get("duration") or (data.get("format") or {}).get("duration"), required=True
        )
        if not duration or duration <= 0:
            raise MediaError("media_audio_invalid", "O áudio preparado não possui duração válida.")
        return {"duration_us": duration, "codec": "pcm_s16le", "channels": 1, "sample_rate": 16000}


class MediaPipeline:
    def __init__(
        self,
        runner: FFmpegRunner,
        max_duration_seconds: float = 7200,
        max_width: int = 3840,
        max_height: int = 2160,
        *,
        preparation_timeout_seconds: float | None = None,
    ):
        self.runner, self.probe = runner, MediaProbe(runner)
        self.max_duration_seconds, self.max_width, self.max_height = (
            max_duration_seconds,
            max_width,
            max_height,
        )
        if preparation_timeout_seconds is not None and (
            not math.isfinite(preparation_timeout_seconds) or preparation_timeout_seconds <= 0
        ):
            raise ValueError("preparation_timeout_seconds must be finite and positive")
        self.preparation_timeout_seconds = preparation_timeout_seconds

    def budget_seconds(self, duration_us: int) -> float:
        if self.preparation_timeout_seconds is None:
            return self.runner.timeout_seconds
        # Full source validation, conversion and output validation share one budget.
        return min(
            self.preparation_timeout_seconds,
            max(self.runner.timeout_seconds, duration_us / 1_000_000 * 3),
        )

    def prepare(
        self, source: Path, attempt_dir: Path, progress: ProgressCallback | None = None
    ) -> dict:
        if self.preparation_timeout_seconds is None:
            with self.runner.total_budget():
                return self._prepare(source, attempt_dir, progress)
        previous_timeout = self.runner.timeout_seconds
        started = time.monotonic()
        with self.runner.total_budget(self.preparation_timeout_seconds):
            try:
                return self._prepare(source, attempt_dir, progress, started)
            finally:
                self.runner.timeout_seconds = previous_timeout

    def _prepare(
        self,
        source: Path,
        attempt_dir: Path,
        progress: ProgressCallback | None = None,
        started: float | None = None,
    ) -> dict:
        source = _source(source)
        metadata = self.probe.inspect(
            source, self.max_duration_seconds, self.max_width, self.max_height
        )
        if self.preparation_timeout_seconds is not None:
            budget = self.budget_seconds(metadata["duration_us"])
            self.runner.timeout_seconds = budget
            self.runner.total_deadline = min(self.runner.total_deadline, started + budget)

        def report(phase):
            if progress is None:
                return None
            return lambda event: progress(
                {**event, "phase": phase, "duration_us": metadata["duration_us"]}
            )

        attempt_dir = Path(attempt_dir).resolve(strict=False)
        attempt_dir.mkdir(parents=True, exist_ok=True)
        proxy = _destination(attempt_dir / "proxy.mp4", source)
        audio = _destination(attempt_dir / "audio.wav", source) if metadata["has_audio"] else None
        self.runner.decode(
            source,
            video_stream_index=metadata["video_stream_index"],
            audio_stream_index=metadata["audio_stream_index"],
            progress=report("source_validation"),
        )
        artifacts = []
        if audio is not None:
            self.runner.audio(
                source, audio, report("audio"), audio_stream_index=metadata["audio_stream_index"]
            )
            audio_metadata = self.probe.inspect_audio(audio)
            self.runner.decode(audio, progress=report("audio_validation"))
            audio_metadata["source_origin_us"] = metadata["audio_origin_us"]
            audio_metadata["source_origin_estimated"] = metadata["audio_start_us"] is None
            artifacts.append(
                {
                    "kind": "audio",
                    "path": str(audio),
                    "mime_type": "audio/wav",
                    "metadata": audio_metadata,
                }
            )
        self.runner.proxy(
            source,
            proxy,
            report("proxy"),
            video_stream_index=metadata["video_stream_index"],
            audio_stream_index=metadata["audio_stream_index"],
        )
        proxy_metadata = self.probe.inspect(
            proxy, self.max_duration_seconds + 1, self.max_width, 640
        )
        self.runner.decode(
            proxy,
            video_stream_index=proxy_metadata["video_stream_index"],
            audio_stream_index=proxy_metadata["audio_stream_index"],
            progress=report("proxy_validation"),
        )
        tolerance = max(150_000, int(metadata["duration_us"] * 0.005))
        if (
            abs(proxy_metadata["duration_us"] - metadata["duration_us"]) > tolerance
            or proxy_metadata["has_audio"] != metadata["has_audio"]
        ):
            raise MediaError(
                "media_proxy_validation", "O proxy não preservou a duração ou os streams da fonte."
            )
        source_offset, proxy_offset = metadata["audio_origin_us"], proxy_metadata["audio_origin_us"]
        if source_offset is not None and (
            proxy_offset is None or abs(proxy_offset - source_offset) > 150_000
        ):
            raise MediaError(
                "media_proxy_sync", "O proxy não preservou o alinhamento temporal do áudio."
            )
        artifacts.append(
            {
                "kind": "proxy",
                "path": str(proxy),
                "mime_type": "video/mp4",
                "metadata": proxy_metadata,
            }
        )
        return {
            "source_metadata": metadata,
            "artifacts": artifacts,
            "timeline": {
                "origin_us": metadata["canonical_origin_us"],
                "audio_origin_us": metadata["audio_origin_us"],
                "origin_estimated": metadata["canonical_origin_estimated"],
            },
        }
