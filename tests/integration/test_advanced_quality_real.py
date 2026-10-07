"""Actual FFmpeg decode/sampling/JPEG tests on fictitious synthetic media."""

import hashlib
import os
import shutil
from pathlib import Path

import pytest

from workers.advanced.quality import ProfessionalQualityGate
from workers.advanced.thumbnails import ThumbnailAgent
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError

pytestmark = pytest.mark.real_media


@pytest.fixture
def quality_runner():
    ffmpeg = os.environ.get("STUDIO_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("STUDIO_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():
        pytest.skip("FFmpeg/ffprobe ausentes; a revisão real não foi executada.")
    return FFmpegRunner(ffmpeg, ffprobe, timeout_seconds=90, cpu_threads=2)


def synthetic(runner, path, *, black=False, audio=True):
    pattern = (
        "color=black:size=180x320:rate=12:duration=2"
        if black
        else "testsrc2=size=180x320:rate=12:duration=2"
    )
    args = [
        runner.ffmpeg_path,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-f",
        "lavfi",
        "-i",
        pattern,
    ]
    if audio:
        args += [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:a",
            "aac",
        ]
    args += [
        "-threads",
        "2",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(path),
    ]
    runner._run(args, code="QUALITY_FIXTURE_FAILED", phase="fixture")
    return path


def test_real_export_decoding_pcm_and_frames_are_measured_without_editing(quality_runner, tmp_path):
    source = synthetic(quality_runner, tmp_path / "fictitious.mp4")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    report = ProfessionalQualityGate(quality_runner).run(
        source,
        expected_duration_us=2_000_000,
        expected_size=(180, 320),
        expected_audio=True,
        expected_sha256=before,
    )
    assert report.status == "PASS"
    assert report.decoded
    assert report.measurements.sampled_frames == 8
    assert report.measurements.near_black_samples == 0
    assert report.measurements.pcm_sample_count > 15000
    assert report.measurements.sample_peak > 0.01
    assert report.measurements.saturated_sample_fraction == 0
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_actual_black_frames_and_fast_caption_produce_warnings_not_automatic_changes(
    quality_runner, tmp_path
):
    source = synthetic(quality_runner, tmp_path / "fictitious-black.mp4", black=True, audio=False)
    report = ProfessionalQualityGate(quality_runner).run(
        source,
        expected_size=(180, 320),
        expected_audio=False,
        captions=[{"start_us": 0, "end_us": 100000, "text": "Legenda fictícia rápida"}],
    )
    assert report.status == "WARNING"
    assert report.decoded
    assert report.measurements.near_black_samples == 8
    assert report.measurements.near_black_pixel_fraction == 1
    assert report.measurements.fast_caption_cues == 1
    assert report.measurements.short_caption_cues == 1
    assert report.automatic_changes is False


def test_real_jpeg_thumbnails_are_bounded_ranked_and_source_is_immutable(quality_runner, tmp_path):
    source = synthetic(quality_runner, tmp_path / "fictitious-thumbnails.mp4", audio=False)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    destination = tmp_path / "new-thumbnails"
    destination.mkdir()
    batch = ThumbnailAgent(quality_runner).generate(
        source, destination, expected_sha256=before, context_times_us=(800000,), limit=3
    )
    assert len(batch.artifacts) == 8
    assert len(batch.report.selected_candidate_indices) == 3
    assert batch.report.generated_content is False
    assert batch.report.aesthetic_quality_assessed is False
    assert 800000 in [c.output_time_us for c in batch.report.candidates]
    assert str(tmp_path) not in str(batch.public_report())
    for artifact in batch.artifacts:
        data = artifact.path.read_bytes()
        assert data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")
        assert hashlib.sha256(data).hexdigest() == artifact.sha256
        pixels = quality_runner._run(
            [
                quality_runner.ffmpeg_path,
                "-hide_banner",
                "-v",
                "error",
                "-nostdin",
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                str(artifact.path),
                "-vf",
                "scale=16:16,format=gray",
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "pipe:1",
            ],
            code="THUMBNAIL_VERIFY_FAILED",
            phase="verify",
        )
        assert len(pixels) == 16 * 16
        assert len(set(pixels)) > 10
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    existing_hashes = [hashlib.sha256(a.path.read_bytes()).hexdigest() for a in batch.artifacts]
    with pytest.raises(MediaError) as error:
        ThumbnailAgent(quality_runner).generate(
            source, destination, expected_sha256=before, context_times_us=(800000,), limit=3
        )
    assert error.value.code == "THUMBNAIL_OUTPUT_EXISTS"
    assert existing_hashes == [
        hashlib.sha256(a.path.read_bytes()).hexdigest() for a in batch.artifacts
    ]


def test_real_thumbnail_cancellation_preserves_source(quality_runner, tmp_path):
    source = synthetic(quality_runner, tmp_path / "fictitious-cancelled.mp4", audio=False)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    destination = tmp_path / "cancelled-thumbnails"
    destination.mkdir()

    def cancel():
        raise MediaAbort("JOB_CANCELLED", "Cancelado.")

    with pytest.raises(MediaAbort):
        ThumbnailAgent(quality_runner).generate(
            source, destination, expected_sha256=before, check=cancel
        )
    assert not list(destination.iterdir())
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
