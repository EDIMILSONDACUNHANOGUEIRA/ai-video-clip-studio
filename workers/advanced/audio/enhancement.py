"""DeepFilterNet3 Rust/ONNX voice enhancement, preserving PCM timing and source."""

import math
import wave
from pathlib import Path
from uuid import uuid4

import numpy as np

from backend.schemas.advanced_audio import VoiceEnhancementReport
from workers.advanced.audio.runtime import file_digest, run_bounded, verified
from workers.model_manager.usage import mark

# This model's CLI removes 480 STFT + 2*480 lookahead samples. Flush the
# recurrent pipeline with tail zeros before compensation and exact trimming.
DELAY_SAMPLES = 1440
HOP = 480
MAX_FRAMES = 48_000 * 120
MODEL_SHA256 = "c94d91f70911001c946e0fabb4aa9adc37045f45a03b56008cb0c8244cb63616"
LINUX_BINARY_SHA256 = "70775e251eee44c0f2451a1e833326cf8bcbbe304d3e7cd12851e6fce72ef7da"
WINDOWS_BINARY_SHA256 = "75e11fa16445f560cb6b021521ddb89e89270d13b83089705d98776f58fd7915"


def read_pcm(path, *, max_frames=MAX_FRAMES):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > max_frames * 4 + 4096:
        raise ValueError("Invalid generated voice PCM")
    with wave.open(str(path), "rb") as stream:
        channels, frames = stream.getnchannels(), stream.getnframes()
        if channels not in (1, 2) or stream.getsampwidth() != 2 or stream.getframerate() != 48000 or stream.getcomptype() != "NONE" or not 0 < frames <= max_frames:
            raise ValueError("Expected bounded PCM16/48 kHz voice")
        raw = stream.readframes(frames)
        if len(raw) != channels * frames * 2:
            raise ValueError("Truncated PCM")
    return np.frombuffer(raw, dtype="<i2").reshape(frames, channels).copy()


def write_pcm_new(path, samples):
    # 'xb' provides the final no-overwrite guarantee, even after a race.
    with Path(path).open("xb") as target, wave.open(target, "wb") as stream:
        stream.setparams((samples.shape[1], 2, 48000, 0, "NONE", "not compressed"))
        stream.writeframes(samples.astype("<i2").tobytes())


def metrics(samples):
    values = samples.astype(np.float64) / 32768.0
    return math.sqrt(float(np.mean(values**2))), float(np.max(np.abs(values)))


class VoiceEnhancementAgent:
    """Input is an authorized generated voice WAV, before music/SFX mixing.

    The caller persists an applied result as a new revision artifact. Source and
    manual edits are never changed. Temporary evidence stays in a new directory.
    """

    def __init__(self, *, enabled=False, offline_verified=False, binary_path=None,
                 binary_sha256=None, model_path=None, model_sha256=None,
                 timeout_seconds=60):
        if type(enabled) is not bool or type(offline_verified) is not bool:
            raise ValueError("Invalid enhancement flags")
        self.enabled, self.offline_verified = enabled, offline_verified
        self.binary_path, self.binary_sha256 = binary_path, binary_sha256
        self.model_path, self.model_sha256 = model_path, model_sha256
        self.timeout_seconds = timeout_seconds
        self.last_process_metrics = None

    @classmethod
    def from_settings(cls, settings):
        return cls(enabled=getattr(settings, "deepfilter_enabled", False),
                   offline_verified=getattr(settings, "audio_offline_verified", False),
                   binary_path=getattr(settings, "deepfilter_binary_path", None),
                   binary_sha256=getattr(settings, "deepfilter_binary_sha256", None),
                   model_path=getattr(settings, "deepfilter_model_path", None),
                   model_sha256=getattr(settings, "deepfilter_model_sha256", None),
                   timeout_seconds=getattr(settings, "audio_analysis_timeout_seconds", 60))

    def readiness(self):
        if not self.enabled:
            return "disabled"
        if not self.offline_verified:
            return "offline_guard_required"
        try:
            verified(self.binary_path, self.binary_sha256, 40 * 1024**2)
            verified(self.model_path, self.model_sha256, 10 * 1024**2)
            if self.model_sha256 != MODEL_SHA256 or self.binary_sha256 not in {LINUX_BINARY_SHA256, WINDOWS_BINARY_SHA256}:
                return "unsupported_model_or_binary"
        except (OSError, TypeError, ValueError):
            return "model_or_binary_unverified"
        return "ready"

    def enhance(self, source, destination, *, work_directory, speech_present=False,
                manual_audio=False, check=lambda: None):
        check()
        source, destination = Path(source).resolve(), Path(destination).resolve()
        if source == destination or destination.exists() or not destination.parent.is_dir():
            raise ValueError("Voice output must be a new file")
        samples = read_pcm(source)
        before = file_digest(source, maximum=MAX_FRAMES * 4 + 4096)
        input_rms, _ = metrics(samples)
        base = dict(source_sha256=before, channels=samples.shape[1], frames=len(samples), input_rms=input_rms)

        def fallback(reason):
            return None, VoiceEnhancementReport(provider="disabled" if reason == "disabled" else "unavailable", reason=reason, **base)

        reason = self.readiness()
        if reason != "ready":
            return fallback(reason)
        if manual_audio is not False:
            return fallback("manual_audio_preserved")
        if speech_present is not True:
            return fallback("speech_evidence_required")
        if input_rms < 0.0005:
            return fallback("silence_preserved")
        directory = Path(work_directory).resolve()
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError("Expected existing private temporary directory")
        attempt = directory / ("voice-" + uuid4().hex)
        attempt.mkdir(mode=0o700)
        output_directory = attempt / "out"
        output_directory.mkdir(mode=0o700)
        padding = DELAY_SAMPLES + (-len(samples) % HOP)
        padded = np.pad(samples, ((0, padding), (0, 0)))
        generated = attempt / "voice.wav"
        write_pcm_new(generated, padded)
        generated_output = output_directory / "voice.wav"
        check()
        reason, self.last_process_metrics = run_bounded([
            str(self.binary_path), "--model", str(self.model_path), "--compensate-delay",
            "--atten-lim-db", "12", "--reduce-mask", "1",
            "--output-dir", str(output_directory), str(generated),
        ], directory=attempt, timeout_seconds=self.timeout_seconds, check=check,
            output_path=generated_output, output_limit=(MAX_FRAMES + DELAY_SAMPLES + HOP) * 4 + 4096)
        if reason != "completed":
            return fallback(reason)
        try:
            enhanced = read_pcm(generated_output, max_frames=MAX_FRAMES + DELAY_SAMPLES + HOP)
        except (OSError, ValueError, EOFError, wave.Error):
            return fallback("output_invalid")
        try:
            if enhanced.shape[1] != samples.shape[1] or len(enhanced) != len(padded) - DELAY_SAMPLES:
                return fallback("output_timing_or_channels_invalid")
            enhanced = enhanced[:len(samples)].copy()
            rms, peak = metrics(enhanced)
            if peak >= 0.9999 or rms < input_rms * 0.15 or rms > min(1, input_rms * 2.0):
                return fallback("output_level_rejected")
            check()
            if file_digest(source, maximum=MAX_FRAMES * 4 + 4096) != before:
                raise ValueError("Source changed during enhancement")
            write_pcm_new(destination, enhanced)
            output_sha = file_digest(destination, maximum=MAX_FRAMES * 4 + 4096)
        except (OSError, EOFError, wave.Error):
            return fallback("output_invalid")
        mark("deepfilternet3")
        return destination, VoiceEnhancementReport(applied=True, provider="deepfilter_rust",
            reason="applied", output_sha256=output_sha, model_sha256=self.model_sha256,
            binary_sha256=self.binary_sha256, delay_compensated=True,
            output_rms=rms, output_peak=peak,
            warnings=["sparse_speech_evidence", "auditory_review_required", "not_for_mixed_music"], **base)
