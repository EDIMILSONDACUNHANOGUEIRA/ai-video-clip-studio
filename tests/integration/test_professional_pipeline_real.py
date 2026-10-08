"""Actual local FFmpeg EDL preparation and transactional artifact inputs."""

import hashlib
import json
import os
import shutil
import wave
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest

from backend.schemas.advanced_editing import AdvancedEditingOptions
from backend.schemas.output import OUTPUT_SIZES
from workers.advanced.pipeline import ProfessionalPipeline, exported_srt_cues, prepare_voice_pcm
from workers.rendering.clips import ClipRenderer
from workers.rendering.edl import edit_decision_list
from workers.rendering.media import FFmpegRunner, MediaProbe

pytestmark = pytest.mark.real_media


@pytest.fixture
def advanced_runner():
    ffmpeg = os.environ.get("STUDIO_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("STUDIO_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():
        pytest.skip("FFmpeg/ffprobe ausentes; pipeline profissional real não foi executado.")
    return FFmpegRunner(ffmpeg, ffprobe, timeout_seconds=90, cpu_threads=2)


def video_fixture(runner, path):
    runner._run(
        [
            runner.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=180x320:rate=30:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-threads",
            "2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(path),
        ],
        code="ADVANCED_FIXTURE_FAILED",
        phase="fixture",
    )
    return path


def test_exact_edl_pcm_before_music_uses_48k_stereo_and_preserves_source(advanced_runner, tmp_path):
    source = video_fixture(advanced_runner, tmp_path / "source.mp4")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    metadata = MediaProbe(advanced_runner).inspect(source)
    edl = edit_decision_list(
        0, 2_000_000, [{"start_us": 0, "end_us": 500000}, {"start_us": 1500000, "end_us": 2000000}]
    )
    pcm = prepare_voice_pcm(source, tmp_path / "edl.wav", metadata, edl, runner=advanced_runner)
    quiet = prepare_voice_pcm(
        source,
        tmp_path / "edl-quiet.wav",
        metadata,
        edl,
        runner=advanced_runner,
        voice_filter="volume=0.5",
    )
    with wave.open(str(pcm), "rb") as stream:
        assert (
            stream.getframerate() == 48000
            and stream.getnchannels() == 2
            and stream.getnframes() == 48000
        )
        values = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2")
    with wave.open(str(quiet), "rb") as stream:
        quieter = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2")
    assert np.sqrt(np.mean(quieter.astype(float) ** 2)) / np.sqrt(
        np.mean(values.astype(float) ** 2)
    ) == pytest.approx(0.5, abs=0.002)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("output_format", list(OUTPUT_SIZES))
def test_real_professional_quality_uses_the_requested_export_canvas(advanced_runner, tmp_path, output_format):
    source = video_fixture(advanced_runner, tmp_path / "source.mp4")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    metadata = MediaProbe(advanced_runner).inspect(source)
    settings = SimpleNamespace(
        ffmpeg_path=advanced_runner.ffmpeg_path,
        ffprobe_path=advanced_runner.ffprobe_path,
        analysis_timeout_seconds=40,
        professional_quality_enabled=True,
    )
    instance = ProfessionalPipeline(AdvancedEditingOptions(quality_review=True), settings, tmp_path)
    edl = edit_decision_list(0, 1_000_000, None)
    prepared = instance.prepare(source, metadata, edl, [])
    result = ClipRenderer(advanced_runner).render_clip(
        source, tmp_path / "clip.mp4", start_us=0, end_us=1_000_000,
        output_format=output_format, crop={"mode": "fit"},
    )
    items, public = instance.finish(
        result, prepared, clip_id=uuid4(), revision_id=uuid4(),
        expected_audio=True, expected_size=OUTPUT_SIZES[output_format],
    )
    quality = public["professional_quality"]
    assert quality["decoded"] is True and quality["status"] in {"PASS", "WARNING"}
    dimensions = next(check for check in quality["checks"] if check["code"] == "EXPECTED_DIMENSIONS")
    assert dimensions["status"] == "PASS"
    assert len(items) == 1
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_real_quality_and_thumbnail_artifact_inputs_with_output_captions(advanced_runner, tmp_path):
    source = video_fixture(advanced_runner, tmp_path / "source.mp4")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    metadata = MediaProbe(advanced_runner).inspect(source)
    settings = SimpleNamespace(
        ffmpeg_path=advanced_runner.ffmpeg_path,
        ffprobe_path=advanced_runner.ffprobe_path,
        analysis_timeout_seconds=40,
        professional_quality_enabled=True,
        professional_thumbnails_enabled=True,
    )
    options = AdvancedEditingOptions(quality_review=True, thumbnails=True)
    instance = ProfessionalPipeline(options, settings, tmp_path)
    edl = edit_decision_list(
        0, 2_000_000, [{"start_us": 0, "end_us": 750000}, {"start_us": 1250000, "end_us": 2000000}]
    )
    prepared = instance.prepare(source, metadata, edl, [])
    result = ClipRenderer(advanced_runner).render_clip(
        source,
        tmp_path / "clip.mp4",
        start_us=0,
        end_us=2_000_000,
        keep_intervals=[
            {"start_us": 0, "end_us": 750000},
            {"start_us": 1250000, "end_us": 2000000},
        ],
        segments=[
            {"start_us": 0, "end_us": 500000, "text": "Fala"},
            {"start_us": 1500000, "end_us": 1750000, "text": "Fim"},
        ],
        crop={"mode": "fit"},
    )
    clip_id, revision_id = uuid4(), uuid4()
    items, public = instance.finish(
        result,
        prepared,
        clip_id=clip_id,
        revision_id=revision_id,
        clip_index=2,
        expected_audio=True,
    )
    assert public["professional_quality"]["decoded"]
    assert public["professional_quality"]["status"] in {"PASS", "WARNING"}
    assert public["professional_quality"]["measurements"]["caption_cues"] == len(
        exported_srt_cues(Path(result["caption_paths"]["srt"]))
    )
    assert len(public["thumbnails"]["candidates"]) == 8
    assert len(set(item["id"] for item in items)) == 10
    assert len(set(item["kind"] for item in items)) == 10
    byid = {item["id"]: item for item in items}
    for candidate in public["thumbnails"]["candidates"]:
        assert candidate["content_url"] == f"/v1/artifacts/{candidate['id']}/content"
        item = byid[candidate["id"]]
        assert item["kind"].startswith("thumbnail_2_")
        assert hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest() == candidate["sha256"]
        assert item["metadata"]["clip_id"] == str(clip_id)
    assert str(tmp_path) not in json.dumps(public)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
