"""Real local voice filters against independent synthetic PCM controls."""

import hashlib
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
import test_clips_real as real

from workers.rendering.audio_processing import prepare_audio_processing
from workers.rendering.clips import ClipRenderer
from workers.rendering.edl import edit_decision_list
from workers.rendering.media import MediaProbe

pytestmark = pytest.mark.real_media
runner = real.runner


def fixture(runner, directory, *, amplitude, noise):
    rate = 48000
    t = np.arange(rate * 4) / rate
    random = np.random.default_rng(510).normal(size=len(t)) * noise
    voice = np.sin(t * np.pi * 880) * amplitude * ((t >= 1) & (t < 3))
    samples = np.column_stack((voice + random, voice - random))
    audio = directory / "original-procedural.wav"
    with wave.open(str(audio), "wb") as stream:
        stream.setparams((2, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes((samples * 32767).astype("<i2").tobytes())
    source = directory / "original.mp4"
    subprocess.run(
        [
            runner.ffmpeg_path,
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            "color=blue:size=320x180:rate=30:duration=4",
            "-i",
            str(audio),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            str(source),
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    segments = [
        {
            "start_us": 1_000_000,
            "end_us": 3_000_000,
            "text": "Fala fictícia",
            "words": [
                {"start_us": 1_000_000, "end_us": 2_000_000, "text": "Fala"},
                {"start_us": 2_000_000, "end_us": 3_000_000, "text": "fictícia"},
            ],
        }
    ]
    return source, segments


def decode(runner, path):
    raw = subprocess.run(
        [
            runner.ffmpeg_path,
            "-v",
            "error",
            "-i",
            str(path),
            "-vn",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-f",
            "f32le",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
        timeout=20,
    ).stdout
    return np.frombuffer(raw, dtype="<f4").reshape(-1, 2)[:192000]


def render(runner, source, segments, path, plan=None):
    return ClipRenderer(runner).render_clip(
        source,
        path,
        start_us=0,
        end_us=4_000_000,
        segments=segments,
        words=[w for s in segments for w in s["words"]],
        crop={"mode": "fit"},
        audio_processing=plan,
    )


def test_default_audio_processing_preserves_exact_export(runner, tmp_path):
    runner.cpu_threads = 2
    source, segments = fixture(runner, tmp_path, amplitude=0.06, noise=0.003)
    first = render(runner, source, segments, tmp_path / "baseline.mp4")
    disabled = prepare_audio_processing(
        source,
        tmp_path,
        MediaProbe(runner).inspect(source),
        edit_decision_list(0, 4_000_000, None),
        segments,
        {},
        runner=runner,
        complete=True,
    )
    assert disabled is None
    second = render(runner, source, segments, tmp_path / "explicit-opt-out.mp4", disabled)
    assert (
        hashlib.sha256(Path(first["path"]).read_bytes()).digest()
        == hashlib.sha256(Path(second["path"]).read_bytes()).digest()
    )


def test_normalization_has_measured_gain_and_preserves_caption_timing_and_source(runner, tmp_path):
    runner.cpu_threads = 2
    source, segments = fixture(runner, tmp_path, amplitude=0.025, noise=0.001)
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    baseline = render(runner, source, segments, tmp_path / "baseline.mp4")
    plan = prepare_audio_processing(
        source,
        tmp_path,
        MediaProbe(runner).inspect(source),
        edit_decision_list(0, 4_000_000, None),
        segments,
        {"normalize_audio": True},
        runner=runner,
        complete=True,
    )
    assert plan.normalization_applied and plan.gain_db == 6
    normalized = render(runner, source, segments, tmp_path / "normalized.mp4", plan)
    before, after = decode(runner, baseline["path"]), decode(runner, normalized["path"])
    voice_before, voice_after = before[72000:120000], after[72000:120000]
    gain = 20 * np.log10(np.sqrt(np.mean(voice_after**2)) / np.sqrt(np.mean(voice_before**2)))
    assert gain == pytest.approx(6, abs=0.3)
    assert np.corrcoef(voice_before[:, 0], voice_after[:, 0])[0, 1] > 0.995
    assert len(before) == len(after) == 192000 and np.isfinite(after).all()
    assert np.max(np.abs(after)) < 0.88
    assert normalized["output_duration_us"] == baseline["output_duration_us"] == 4_000_000
    assert (
        Path(normalized["caption_paths"]["srt"]).read_bytes()
        == Path(baseline["caption_paths"]["srt"]).read_bytes()
    )
    assert hashlib.sha256(source.read_bytes()).hexdigest() == checksum


def test_bounded_denoise_reduces_stationary_noise_without_retiming_voice(runner, tmp_path):
    runner.cpu_threads = 2
    source, segments = fixture(runner, tmp_path, amplitude=0.06, noise=0.008)
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    baseline = render(runner, source, segments, tmp_path / "baseline.mp4")
    plan = prepare_audio_processing(
        source,
        tmp_path,
        MediaProbe(runner).inspect(source),
        edit_decision_list(0, 4_000_000, None),
        segments,
        {"reduce_noise": True},
        runner=runner,
        complete=True,
    )
    assert plan.noise_removal_applied and plan.noise_reduction_db == 6
    denoised = render(runner, source, segments, tmp_path / "denoised.mp4", plan)
    before, after = decode(runner, baseline["path"]), decode(runner, denoised["path"])
    noise_before, noise_after = before[14400:33600], after[14400:33600]
    attenuation_db = 20 * np.log10(
        np.sqrt(np.mean(noise_after**2)) / np.sqrt(np.mean(noise_before**2))
    )
    assert attenuation_db < -1
    voice_before, voice_after = before[72000:120000, 0], after[72000:120000, 0]
    assert np.corrcoef(voice_before, voice_after)[0, 1] > 0.97
    assert 0.85 < np.sqrt(np.mean(voice_after**2)) / np.sqrt(np.mean(voice_before**2)) < 1.15
    assert len(before) == len(after) == 192000 and np.isfinite(after).all()
    assert denoised["output_duration_us"] == baseline["output_duration_us"]
    assert (
        Path(denoised["caption_paths"]["srt"]).read_bytes()
        == Path(baseline["caption_paths"]["srt"]).read_bytes()
    )
    assert hashlib.sha256(source.read_bytes()).hexdigest() == checksum
