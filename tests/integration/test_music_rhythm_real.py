"""Actual WAV decoding exercises local rhythm hints and the 30-second bound."""

import hashlib
import time
import wave

import numpy as np
import pytest
import test_clips_real as real

from workers.pacing.rhythm import inspect_rhythm
from workers.rendering.music import inspect_music

pytestmark = pytest.mark.real_media
runner = real.runner


def pulse_pcm(times, duration):
    """Independent known pulses; do not depend on pytest module collection order."""
    rate = 16000
    samples = np.zeros(int(duration * rate), dtype=np.float64)
    pulse = 0.5 * np.sin(np.arange(800) * 2 * np.pi * 120 / rate) * np.exp(-np.arange(800) / 250)
    for seconds in times:
        start = round(seconds * rate)
        end = min(len(samples), start + len(pulse))
        samples[start:end] += pulse[: end - start]
    return (samples * 32767).astype("<i2").tobytes()


def test_authorized_music_has_measured_pulse_and_source_is_immutable(runner, tmp_path):
    source = tmp_path / "fictitious-pulses.wav"
    with wave.open(str(source), "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(pulse_pcm(np.arange(0.5, 35, 0.5), duration=35))
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    started = time.monotonic()
    report = inspect_rhythm(source, runner, audio_stream_index=0)
    elapsed = time.monotonic() - started
    assert report["tempo_bpm"] == 120 and report["status"] == "regular_pulse"
    assert report["sampled_duration_us"] == 30_000_000
    assert len(report["onsets_us"]) < 128
    assert report["onsets_us"][-1] < 30_000_000 and report["sync_applied"] is False
    assert elapsed < 5  # Three-second decode deadline plus bounded PCM analysis.
    metadata = inspect_music(source, runner)
    assert metadata["rhythm"] == report
    assert 34_900_000 <= metadata["duration_us"] <= 35_100_000
    assert hashlib.sha256(source.read_bytes()).hexdigest() == checksum
