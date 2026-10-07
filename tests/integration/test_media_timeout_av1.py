"""Decode AV1 under bounded preparation budgets using generated, local media."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from workers.rendering.media import FFmpegRunner, MediaPipeline, MediaProbe

pytestmark = pytest.mark.real_media


@pytest.fixture
def av1_runner():
    ffmpeg = os.environ.get("STUDIO_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("STUDIO_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():
        pytest.skip("FFmpeg/ffprobe ausentes; o teste AV1 real não foi executado.")
    encoders = subprocess.run(
        [ffmpeg, "-hide_banner", "-encoders"],
        shell=False,
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if not any(
        len(fields := line.split()) >= 2 and fields[1] == "libaom-av1"
        for line in encoders.stdout.splitlines()
    ):
        pytest.skip("FFmpeg não inclui o encoder libaom-av1; a fixture AV1 não foi gerada.")
    return FFmpegRunner(ffmpeg, ffprobe, timeout_seconds=300, cpu_threads=2)


def _generate_av1(runner: FFmpegRunner, destination: Path) -> Path:
    # A static synthetic frame keeps this 1080p60 regression small and quick on CPU.
    subprocess.run(
        [
            runner.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-filter_threads",
            "2",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x20405f:size=1920x1080:rate=60:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libaom-av1",
            "-threads",
            "2",
            "-cpu-used",
            "8",
            "-row-mt",
            "1",
            "-crf",
            "45",
            "-b:v",
            "0",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            "-t",
            "2",
            "-movflags",
            "+faststart",
            str(destination),
        ],
        shell=False,
        check=True,
        capture_output=True,
        timeout=60,
    )
    return destination


def test_real_av1_1080p60_preparation_validates_every_phase(av1_runner, tmp_path):
    source = _generate_av1(av1_runner, tmp_path / "fictitious-av1-1080p60.mp4")
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    metadata = MediaProbe(av1_runner).inspect(source)
    assert metadata["video_codec"] == "av1"
    assert metadata["audio_codec"] == "aac"
    assert (metadata["width"], metadata["height"]) == (1920, 1080)
    assert Fraction(metadata["avg_frame_rate"]) == 60
    assert abs(metadata["duration_us"] - 2_000_000) <= 50_000

    events = []
    result = MediaPipeline(av1_runner, preparation_timeout_seconds=1800).prepare(
        source, tmp_path / "av1-attempt", events.append
    )
    assert result["source_metadata"] == metadata
    assert av1_runner.timeout_seconds == 300
    assert av1_runner.total_deadline is None
    assert {event["phase"] for event in events} == {
        "source_validation",
        "audio",
        "audio_validation",
        "proxy",
        "proxy_validation",
    }
    completed_phases = [event["phase"] for event in events if event.get("complete")]
    assert completed_phases == [
        "source_validation",
        "audio",
        "audio_validation",
        "proxy",
        "proxy_validation",
    ]
    assert all(event["duration_us"] == metadata["duration_us"] for event in events)
    assert all(event["processed_us"] >= 0 for event in events if "processed_us" in event)
    # Phase completion is decode/encode evidence; the worker publishes the job later.
    assert all("progress" not in event and "percent" not in event for event in events)

    artifacts = {item["kind"]: item for item in result["artifacts"]}
    assert set(artifacts) == {"audio", "proxy"}
    audio = artifacts["audio"]["metadata"]
    assert (audio["codec"], audio["channels"], audio["sample_rate"]) == ("pcm_s16le", 1, 16000)
    assert abs(audio["duration_us"] - 2_000_000) <= 100_000
    proxy = artifacts["proxy"]["metadata"]
    assert (proxy["video_codec"], proxy["audio_codec"]) == ("h264", "aac")
    assert (proxy["width"], proxy["height"]) == (1136, 640)
    assert Fraction(proxy["avg_frame_rate"]) == 60
    assert abs(proxy["duration_us"] - metadata["duration_us"]) <= 100_000
    assert proxy["has_audio"] is True
    assert abs(proxy["audio_origin_us"] - metadata["audio_origin_us"]) <= 150_000
    for artifact in artifacts.values():
        path = Path(artifact["path"])
        assert path.is_file() and path.stat().st_size > 0
        av1_runner.decode(path)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
