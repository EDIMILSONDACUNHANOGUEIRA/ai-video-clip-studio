"""Actual DeepFilterNet3 CPU inference on procedural audio, never personal media."""

import os
from pathlib import Path

import numpy as np
import pytest

from workers.advanced.audio.enhancement import VoiceEnhancementAgent, read_pcm, write_pcm_new
from workers.advanced.audio.runtime import file_digest


def test_deepfilter_real_cpu_pcm_timing_and_channels(tmp_path):
    binary, model = os.getenv("STUDIO_TEST_DEEPFILTER_BINARY"), os.getenv("STUDIO_TEST_DEEPFILTER_MODEL")
    if not binary or not model:
        pytest.skip("Explicit verified DeepFilterNet runtime/model required")
    pytest.importorskip("psutil")
    n = 48000 * 2 + 7
    t = np.arange(n) / 48000
    envelope = ((t >= 0.3) & (t < 1.7))
    voice = 0.2 * np.sin(2 * np.pi * 180 * t) * envelope
    noise = np.random.default_rng(741).normal(0, 0.025, n)
    samples = (np.column_stack((voice + noise, 0.8 * voice - noise)) * 32767).astype("<i2")
    source = tmp_path / "procedural-voice-like-tones-not-real-speech.wav"
    write_pcm_new(source, samples)
    before = file_digest(source)
    agent = VoiceEnhancementAgent(enabled=True, offline_verified=True,
        binary_path=Path(binary), binary_sha256=os.getenv("STUDIO_TEST_DEEPFILTER_BINARY_SHA256"),
        model_path=Path(model), model_sha256=os.getenv("STUDIO_TEST_DEEPFILTER_MODEL_SHA256"))
    output, report = agent.enhance(source, tmp_path / "enhanced.wav", work_directory=tmp_path,
                                  speech_present=True)
    assert report.applied, report.reason
    enhanced = read_pcm(output)
    assert enhanced.shape == samples.shape and file_digest(source) == before
    assert not np.array_equal(enhanced, samples)
    assert 0 < report.output_rms < report.input_rms * 2 and report.output_peak < 0.9999
    assert agent.last_process_metrics["peak_child_rss_bytes"] <= 768 * 1024**2
    assert "auditory_review_required" in report.warnings
