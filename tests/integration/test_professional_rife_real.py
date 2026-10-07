"""Actual NCNN/FFmpeg preview when official local RIFE bundle is supplied."""
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from workers.advanced.interpolation import BINARY_SHA, RifeInterpolation
from workers.advanced.video_tools import ProfessionalVideoTools
from workers.rendering.media import FFmpegRunner, MediaProbe


@pytest.mark.real_media
def test_rife_preview_is_actual_60fps_with_audio_and_preserves_the_export(tmp_path, media_paths):
    root = os.getenv("STUDIO_TEST_RIFE_ROOT")
    if not root:
        pytest.skip("Verified local RIFE bundle not provided")
    ffmpeg, ffprobe = media_paths
    settings = SimpleNamespace(ffmpeg_path=ffmpeg, ffprobe_path=ffprobe, media_cpu_threads=1,
                               advanced_video_timeout_seconds=90, advanced_offline_verified=True,
                               rife_enabled=True, rife_binary_path=Path(root) / "rife_linux/rife-ncnn-vulkan",
                               rife_binary_sha256=BINARY_SHA, rife_model_directory=Path(root) / "rife-v4.6")
    runner = FFmpegRunner(ffmpeg, ffprobe, 90, cpu_threads=1)
    source = tmp_path / "source.mp4"
    runner._run([ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i", "testsrc2=size=128x128:rate=30:duration=1",
                 "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1", "-threads", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-shortest", str(source)], code="FIXTURE_FAILED", phase="fixture")
    checksum = hashlib.sha256(source.read_bytes()).hexdigest()
    service = ProfessionalVideoTools(settings, tmp_path)
    with service.runner.total_budget(90):
        preview, report = service.interpolate(source, 1_000_000, 500_000)
    assert preview is not None and report["applied"]
    assert report["interpolated_midpoints"] > 0
    metadata = MediaProbe(runner).inspect(preview)
    assert metadata["avg_frame_rate"] == "60/1" and metadata["has_audio"]
    assert metadata["width"] == metadata["height"] == 128
    assert abs(metadata["duration_us"] - 500_000) < 60_000
    runner.decode(preview)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == checksum
    assert report["output_sha256"] == hashlib.sha256(preview.read_bytes()).hexdigest()
    assert "path" not in report


def test_interpolator_refuses_unverified_binary_before_any_inference():
    settings = SimpleNamespace(rife_enabled=True, advanced_offline_verified=True, rife_binary_sha256="0" * 64)
    assert RifeInterpolation(settings).readiness() == "unsupported_binary"


def test_no_selected_visual_tools_does_not_read_source_or_allocate_outputs(tmp_path):
    settings = SimpleNamespace(ffmpeg_path="missing", ffprobe_path="missing", advanced_video_timeout_seconds=60, media_cpu_threads=1)
    options = SimpleNamespace(object_tracking=False, segment_subject=False, upscale=False, interpolate=False)
    assert ProfessionalVideoTools(settings, tmp_path).run(tmp_path / "absent.mp4", options, clip_id=uuid4(), revision_id=uuid4()) == ([], {})
