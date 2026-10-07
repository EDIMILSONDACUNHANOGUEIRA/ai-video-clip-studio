"""Private JSON-line subprocess protocol. No inference-time downloads."""

import importlib.metadata
import json
import logging
import sys
import wave
from pathlib import Path

from workers.transcription.model import MAX_OUTPUT_BYTES, TranscriptionError, verify_model
from workers.transcription.normalize import normalize_transcription

INFERENCE_CONFIG = {
    "device": "cpu",
    "compute_type": "int8",
    "word_timestamps": True,
    "beam_size": 5,
    "temperature": 0.0,
    "condition_on_previous_text": False,
    "vad_filter": True,
    "vad_parameters": {"min_silence_duration_ms": 500, "speech_pad_ms": 200},
    "compression_ratio_threshold": 2.4,
    "log_prob_threshold": -1.0,
    "no_speech_threshold": 0.6,
}


def audio_duration_us(audio: Path) -> int:
    try:
        audio = Path(audio).resolve(strict=True)
        if not audio.is_file() or audio.stat().st_size > 512 * 1024**2:
            raise ValueError
        with wave.open(str(audio), "rb") as stream:
            if (
                stream.getnchannels(),
                stream.getsampwidth(),
                stream.getframerate(),
                stream.getcomptype(),
            ) != (1, 2, 16000, "NONE"):
                raise ValueError
            frames = stream.getnframes()
            if not 0 < frames <= 14400 * 16000:
                raise ValueError
        return frames * 1_000_000 // 16000
    except (OSError, ValueError, EOFError, wave.Error):
        raise TranscriptionError(
            "ASR_AUDIO_INVALID", "Use áudio local WAV PCM16 mono de 16 kHz."
        ) from None


def _emit(value: dict):
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise TranscriptionError("ASR_OUTPUT_LIMIT", "A transcrição excedeu os limites de saída.")
    print(encoded, flush=True)


def _pcm_samples(audio: Path):
    import numpy as np

    try:
        with wave.open(str(audio), "rb") as stream:
            frames = stream.getnframes()
            raw = stream.readframes(frames)
        if len(raw) != frames * 2:
            raise ValueError
        return np.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0
    except (OSError, ValueError, EOFError, wave.Error):
        raise TranscriptionError(
            "ASR_AUDIO_INVALID", "O WAV local está incompleto ou inválido."
        ) from None


def infer(request: dict, *, model_factory=None) -> dict:
    metadata = verify_model(Path(request["model_dir"]))
    duration = audio_duration_us(Path(request["audio"]))
    if model_factory is None:
        from faster_whisper import WhisperModel

        model_factory = WhisperModel
    model = model_factory(
        str(Path(request["model_dir"]).resolve()),
        device="cpu",
        compute_type="int8",
        cpu_threads=request["cpu_threads"],
        num_workers=1,
        local_files_only=True,
    )
    segments, info = model.transcribe(
        _pcm_samples(Path(request["audio"])),
        language=request["language"],
        task="transcribe",
        **{
            key: value
            for key, value in INFERENCE_CONFIG.items()
            if key not in {"device", "compute_type"}
        },
    )
    metadata["config"] = INFERENCE_CONFIG | {
        "cpu_threads": request["cpu_threads"],
        "num_workers": 1,
    }
    metadata["libraries"] = {
        name: importlib.metadata.version(name) for name in ("faster-whisper", "ctranslate2")
    }
    return normalize_transcription(
        segments,
        info,
        source_origin_us=request["source_origin_us"],
        source_duration_us=request["source_duration_us"],
        audio_duration_us=duration,
        model=metadata,
        requested_language=request["language"],
        progress=lambda event: _emit({"type": "progress", **event}),
    )


def main() -> int:
    logging.disable(logging.CRITICAL)
    try:
        line = sys.stdin.buffer.readline(8193)
        if not line or len(line) > 8192:
            raise ValueError
        request = json.loads(line)
        result = infer(request)
        _emit({"type": "result", "result": result})
        return 0
    except TranscriptionError as exc:
        _emit({"type": "error", "code": exc.code})
    except ImportError:
        _emit({"type": "error", "code": "ASR_DEPENDENCY_MISSING"})
    except Exception:
        _emit({"type": "error", "code": "ASR_INFERENCE_FAILED"})
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
