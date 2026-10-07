"""Real FFmpeg: brand watermark/name card, branded export and thumbnail presets."""

from __future__ import annotations

import hashlib
import struct
import subprocess
import zlib

import pytest
from test_clips_real import _fixture, runner  # noqa: F401  (fixture reuse)

from workers.advanced.thumbnails import ThumbnailAgent
from workers.rendering.branding import branded_export
from workers.rendering.clips import ClipRenderer
from workers.rendering.media import MediaProbe

pytestmark = pytest.mark.real_media
JPEG_START = bytes([255, 216])


def png(width, height):
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    row = bytes([0]) + bytes([255]) * 4 * width
    signature = bytes([137, 80, 78, 71, 13, 10, 26, 10])
    return (signature + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


def frame(runner, path, seconds):  # noqa: F811
    np = pytest.importorskip("numpy")
    raw = runner._run([
        runner.ffmpeg_path, "-v", "error", "-ss", f"{seconds}", "-i", str(path), "-frames:v", "1",
        "-vf", "scale=108:192", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1",
    ], code="frame", phase="frame")
    return np.frombuffer(raw, dtype=np.uint8).reshape(192, 108).astype(float)


def test_watermark_and_lower_third_render_inside_safe_area(runner, tmp_path):  # noqa: F811
    source = _fixture(runner, tmp_path / "source.mp4", audio=True)
    logo = tmp_path / "logo.png"
    logo.write_bytes(png(200, 100))
    result = ClipRenderer(runner).render_clip(
        source, tmp_path / "brand.mp4", start_us=0, end_us=2_000_000, style="Bold",
        crop={"mode": "center"},
        branding={
            "watermark": {"path": logo, "position": "top_right", "opacity": 1.0, "scale": 0.2},
            "lower_third": {"title": "Studio Fictício", "subtitle": "Marca de teste",
                            "duration_us": 2_000_000, "text_color": "#FFFFFF",
                            "accent_color": "#7C5CFF"},
        },
    )
    image = frame(runner, tmp_path / "brand.mp4", 1.0)
    # 216 px logo at x=799..1015, y=115..223 → scaled 1/10 for the sample.
    assert image[13:21, 82:100].mean() > 200  # white logo, top-right, 6% margin
    assert image[0:10, 0:30].mean() < 30  # rest of the black frame untouched
    assert image[130:170, 5:60].mean() > 15  # name card box in the lower-left
    ass = open(result["caption_paths"]["ass"], encoding="utf-8").read()
    assert "Style: LowerThird" in ass and "Studio Fictício" in ass
    assert MediaProbe(runner).inspect(tmp_path / "brand.mp4")["width"] == 1080


def silent_card(runner, path, color):  # noqa: F811
    subprocess.run([
        runner.ffmpeg_path, "-v", "error", "-nostdin", "-f", "lavfi", "-i",
        f"color={color}:size=1080x1920:rate=30:duration=1.5", "-c:v", "libx264",
        "-pix_fmt", "yuv420p", str(path),
    ], check=True, capture_output=True, timeout=60)
    return path


def test_branded_export_concatenates_intro_main_outro(runner, tmp_path):  # noqa: F811
    source = _fixture(runner, tmp_path / "source.mp4", audio=True)
    main = tmp_path / "main.mp4"
    ClipRenderer(runner).render_clip(source, main, start_us=0, end_us=2_000_000, crop={"mode": "center"})
    before = hashlib.sha256(main.read_bytes()).hexdigest()
    intro = silent_card(runner, tmp_path / "intro.mp4", "blue")
    outro = silent_card(runner, tmp_path / "outro.mp4", "green")
    result = branded_export(runner, main, tmp_path / "branded.mp4", intro=intro, outro=outro)
    metadata = MediaProbe(runner).inspect(tmp_path / "branded.mp4")
    assert abs(metadata["duration_us"] - 5_000_000) <= 150_000 and metadata["has_audio"]
    assert result["main_offset_us"] == pytest.approx(1_500_000, abs=40_000)
    assert hashlib.sha256(main.read_bytes()).hexdigest() == before


def test_thumbnail_presets_are_platform_sized_jpegs(runner, tmp_path):  # noqa: F811
    source = _fixture(runner, tmp_path / "source.mp4", audio=True)
    export = tmp_path / "export.mp4"
    ClipRenderer(runner).render_clip(source, export, start_us=0, end_us=2_000_000, crop={"mode": "center"})
    digest = hashlib.sha256(export.read_bytes()).hexdigest()
    directory = tmp_path / "thumbs"
    directory.mkdir()
    presets = ThumbnailAgent(runner).presets(
        export, directory, expected_sha256=digest, time_us=1_000_000,
        title="Python para dados", cta="Veja o passo a passo",
    )
    sizes = {p["format"]: (p["width"], p["height"]) for p in presets["files"]}
    assert sizes == {"cover": (1080, 1920), "youtube": (1280, 720)}
    for item in presets["files"]:
        content = open(item["path"], "rb").read()
        assert content[:2] == JPEG_START and hashlib.sha256(content).hexdigest() == item["sha256"]
        assert item["text_overlay"] is True
