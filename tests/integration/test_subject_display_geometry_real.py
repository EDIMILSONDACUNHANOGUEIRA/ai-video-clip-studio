"""Compare caption-layout geometry with actual FFmpeg autorotate/SAR pixels.

Only newly generated blue fixtures are processed. Source hashes are preserved;
no model weights or personal media are required.
"""

import hashlib
import json
import os
import shutil
import struct
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from workers.ai_editor.subject_layout import SubjectAwareLayoutAgent
from workers.rendering.clips import ClipRenderer
from workers.rendering.media import FFmpegRunner, MediaProbe

pytestmark = pytest.mark.real_media


@pytest.fixture
def runner():
    ffmpeg = os.getenv("STUDIO_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.getenv("STUDIO_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():
        pytest.skip("FFmpeg/ffprobe unavailable; display geometry has not been verified")
    return FFmpegRunner(ffmpeg, ffprobe, timeout_seconds=60, cpu_threads=2)


def command(runner, arguments):
    return [runner.ffmpeg_path, "-hide_banner", "-v", "error", "-nostdin", "-n", *arguments]


def create_source(runner, directory, sar, rotation):
    original = directory / "blue-original.mp4"
    runner._run(command(runner, [
        "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=30:d=0.4",
        "-vf", f"setsar={sar}", "-an", "-c:v", "libx264", "-threads", "2",
        "-filter_threads", "1", "-pix_fmt", "yuv420p", str(original),
    ]), code="fixture_create_failed", phase="fixture")
    if not rotation:
        return original, "none"
    rotated = directory / "blue-rotation-metadata.mp4"
    # Input display_rotation sets real stream-copy metadata, not physically
    # rotated fixture pixels. Older distro FFmpeg uses the legacy rotate tag.
    arguments = command(runner, [
        "-display_rotation:v:0", str(rotation), "-i", str(original), "-map", "0:v:0",
        "-c", "copy", "-an", str(rotated),
    ])
    result = subprocess.run(arguments, shell=False, capture_output=True, timeout=20)
    assignment = "display_rotation"
    if result.returncode and (
        b"Unrecognized option" in result.stderr or b"Option not found" in result.stderr
    ):
        assert not rotated.exists(), "A failed option probe must not leave a fixture to overwrite"
        assignment = "legacy_rotate_metadata"
        runner._run(command(runner, [
            "-i", str(original), "-map", "0:v:0", "-c", "copy", "-an",
            "-metadata:s:v:0", f"rotate={rotation}", str(rotated),
        ]), code="fixture_rotate_failed", phase="fixture")
    else:
        assert result.returncode == 0, "Rotation fixture metadata assignment failed"
    return rotated, assignment


def display_frame(runner, source):
    data = runner._run(command(runner, [
        "-protocol_whitelist", "file,pipe", "-i", str(source), "-map", "0:v:0", "-an",
        "-vf", "scale=w='max(2,trunc(iw*sar/2)*2)':h=ih,setsar=1",
        "-frames:v", "1", "-c:v", "png", "-threads", "1", "-filter_threads", "1",
        "-pix_fmt", "rgb24", "-f", "image2pipe", "pipe:1",
    ]), code="fixture_png_failed", phase="geometry")
    assert data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR"
    return struct.unpack(">II", data[16:24])


def axis_metadata(runner, source, directory):
    output = directory / "actual-autorotated-axis.mp4"
    runner._run(command(runner, [
        "-protocol_whitelist", "file,pipe", "-i", str(source), "-map", "0:v:0", "-an",
        "-frames:v", "1", "-c:v", "libx264", "-threads", "2", "-filter_threads", "1",
        "-pix_fmt", "yuv420p", "-map_metadata", "-1", str(output),
    ]), code="fixture_axis_failed", phase="geometry")
    stream = next(stream for stream in runner.probe_json(output)["streams"] if stream["codec_type"] == "video")
    return {key: stream.get(key) for key in ("width", "height", "sample_aspect_ratio")}


@pytest.mark.parametrize("sar,rotation", [("1/1", 90), ("4/3", 0), ("4/3", 90)])
def test_renderer_subject_dimensions_match_real_autorotated_square_pixel_frame(
    runner, tmp_path, monkeypatch, sar, rotation
):
    source, assignment = create_source(runner, tmp_path, sar, rotation)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    metadata = MediaProbe(runner).inspect(source)
    assert (metadata["width"], metadata["height"]) == (640, 360)
    assert abs(metadata["rotation_degrees"]) % 360 == rotation
    assert Fraction(metadata["sample_aspect_ratio"].replace(":", "/")) == Fraction(sar)
    actual_dimensions = display_frame(runner, source)
    axis = axis_metadata(runner, source, tmp_path)
    actual_sar = Fraction(axis["sample_aspect_ratio"].replace(":", "/"))
    assert (axis["width"], axis["height"]) == ((360, 640) if rotation else (640, 360))
    assert actual_sar == (1 / Fraction(sar) if rotation else Fraction(sar))
    observed = []
    original = SubjectAwareLayoutAgent.configure

    def capture(self, *args, **kwargs):
        observed.append((kwargs["source_width"], kwargs["source_height"]))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SubjectAwareLayoutAgent, "configure", capture)
    output = ClipRenderer(runner).render_clip(
        source, tmp_path / "vertical.mp4", start_us=0, end_us=400_000,
        crop={"mode": "center"}, subject_visual={"frames": []},
    )
    assert observed == [actual_dimensions]
    assert output["subject_layout"]["reason"] == "no_subject_evidence"
    runner.decode(Path(output["path"]))
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    with (tmp_path / "display-geometry-evidence.json").open("x", encoding="utf-8") as stream:
        json.dump({
            "source_sha256_preserved": True,
            "coded_dimensions": [metadata["width"], metadata["height"]],
            "coded_sar": metadata["sample_aspect_ratio"],
            "rotation_degrees": metadata["rotation_degrees"],
            "rotation_assignment": assignment,
            "actual_autorotated_axis": axis,
            "actual_square_pixel_png_dimensions": list(actual_dimensions),
            "renderer_layout_dimensions": list(observed[0]),
        }, stream, indent=2)


@pytest.mark.parametrize("missing_sar", ["N/A", "0:1", None])
def test_renderer_unknown_sar_metadata_uses_verified_square_pixel_fallback(
    runner, tmp_path, monkeypatch, missing_sar
):
    source, _ = create_source(runner, tmp_path, "1/1", 0)
    renderer = ClipRenderer(runner)
    inspect_original = renderer.probe.inspect

    def inspect(path, *args, **kwargs):
        metadata = inspect_original(path, *args, **kwargs)
        return {**metadata, "sample_aspect_ratio": missing_sar} if Path(path) == source else metadata

    monkeypatch.setattr(renderer.probe, "inspect", inspect)
    observed = []
    configure_original = SubjectAwareLayoutAgent.configure

    def configure(self, *args, **kwargs):
        observed.append((kwargs["source_width"], kwargs["source_height"]))
        return configure_original(self, *args, **kwargs)

    monkeypatch.setattr(SubjectAwareLayoutAgent, "configure", configure)
    renderer.render_clip(
        source, tmp_path / "fallback-sar.mp4", start_us=0, end_us=400_000,
        crop={"mode": "center"}, subject_visual={"frames": []},
    )
    assert observed == [display_frame(runner, source)] == [(640, 360)]
