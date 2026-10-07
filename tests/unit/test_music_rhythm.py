import numpy as np
import pytest

from workers.pacing.rhythm import RATE, analyze_pcm, inspect_rhythm
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError


def pulse_pcm(times, duration=5):
    samples = np.zeros(int(duration * RATE), dtype=np.float64)
    pulse = 0.5 * np.sin(np.arange(800) * 2 * np.pi * 120 / RATE) * np.exp(-np.arange(800) / 250)
    for seconds in times:
        start = round(seconds * RATE)
        end = min(len(samples), start + len(pulse))
        samples[start:end] += pulse[: end - start]
    return (samples * 32767).astype("<i2").tobytes()


def test_regular_synthetic_pulses_have_known_tempo_and_bounded_timestamps():
    result = analyze_pcm(pulse_pcm(np.arange(0.5, 5, 0.5)))
    assert result["status"] == "regular_pulse" and result["tempo_bpm"] == 120
    assert result["regularity"] == 1
    assert all(
        abs(a - b) <= 20_000
        for a, b in zip(result["onsets_us"], range(500_000, 5_000_000, 500_000), strict=True)
    )
    assert result["sampled_duration_us"] == 5_000_000 and result["sync_applied"] is False


@pytest.mark.parametrize("times", [[], [0.5, 1], [0.4, 0.9, 1.1, 1.9, 2.3, 3.3, 3.6, 4.4]])
def test_silence_sparse_or_irregular_onsets_do_not_invent_a_tempo(times):
    result = analyze_pcm(pulse_pcm(times))
    assert result["status"] == "unreliable" and result["tempo_bpm"] is None


def test_constant_tone_is_not_reported_as_pulse():
    samples = np.sin(np.arange(5 * RATE) * 2 * np.pi * 500 / RATE) * 0.2
    assert analyze_pcm((samples * 32767).astype("<i2").tobytes())["tempo_bpm"] is None


@pytest.mark.parametrize(
    "payload", [b"x", bytes(30 * RATE * 2 + 2)], ids=["odd-bytes", "too-large"]
)
def test_analysis_rejects_incomplete_or_oversized_pcm(payload):
    with pytest.raises(ValueError):
        analyze_pcm(payload)


def test_optional_decode_failure_has_explicit_fallback_and_cancellation_propagates(
    monkeypatch, tmp_path
):
    source = tmp_path / "fictitious.wav"
    source.write_bytes(b"fictitious")

    def fail(*args, **kwargs):
        raise MediaError("media_timeout", "Fixture timeout")

    monkeypatch.setattr(FFmpegRunner, "_run", fail)
    report = inspect_rhythm(source, FFmpegRunner(), audio_stream_index=0)
    assert report["status"] == "unavailable" and report["onsets_us"] == []

    def cancelled(event):
        raise MediaAbort("LEASE_LOST", "Fixture cancellation")

    with pytest.raises(MediaAbort):
        inspect_rhythm(source, FFmpegRunner(), audio_stream_index=0, progress=cancelled)
