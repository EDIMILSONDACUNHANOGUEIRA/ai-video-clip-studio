"""Real FFmpeg: a transparent motion overlay replaces the static lower third for its duration.

The overlay here is a synthetic PNG-in-MOV with alpha, the same container the motion worker
produces; HyperFrames itself is exercised in the worker-motion image acceptance.
"""

from __future__ import annotations

import struct
import subprocess
import zlib

import pytest
from test_brand_real import frame, png
from test_clips_real import _fixture, runner  # noqa: F401  (fixture reuse)

from workers.rendering.clips import ClipRenderer
from workers.rendering.media import MediaProbe

pytestmark = pytest.mark.real_media
LOWER_THIRD = {"title": "Studio Fictício", "subtitle": "Marca de teste", "duration_us": 2_000_000,
               "text_color": "#FFFFFF", "accent_color": "#7C5CFF"}


def card_png(path):
    """1080x1920 RGBA: fully transparent except an opaque white card where the lower third sits."""
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    clear, card = bytes(4 * 70), bytes([255, 255, 255, 255]) * 400
    rows = []
    for y in range(1920):
        inside = 1420 <= y < 1620
        rows.append(b"\0" + (clear + card + bytes(4 * (1080 - 470)) if inside else bytes(4 * 1080)))
    path.write_bytes(bytes([137, 80, 78, 71, 13, 10, 26, 10])
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", 1080, 1920, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b""))
    return path


def overlay(runner, path):  # noqa: F811
    # 2 s at 30 fps, the PNG-in-MOV container with alpha that the motion worker produces.
    card = card_png(path.with_suffix(".png"))
    subprocess.run([
        runner.ffmpeg_path, "-v", "error", "-nostdin", "-loop", "1", "-framerate", "30", "-t", "2",
        "-i", str(card), "-c:v", "png", "-pix_fmt", "rgba", "-f", "mov", str(path),
    ], check=True, capture_output=True, timeout=60)
    return path


def test_motion_overlay_shows_for_its_duration_then_the_clip_continues(runner, tmp_path):  # noqa: F811
    source = _fixture(runner, tmp_path / "source.mp4", audio=True)
    logo = tmp_path / "logo.png"
    logo.write_bytes(png(200, 100))
    result = ClipRenderer(runner).render_clip(
        source, tmp_path / "motion.mp4", start_us=0, end_us=3_000_000, style="Bold",
        crop={"mode": "center"},
        branding={
            "watermark": {"path": logo, "position": "top_right", "opacity": 1.0, "scale": 0.2},
            "lower_third": dict(LOWER_THIRD),
            "motion_lower_third": {"path": overlay(runner, tmp_path / "lower-third.mov"), "duration_us": 2_000_000},
        },
    )
    during, after = frame(runner, tmp_path / "motion.mp4", 1.0), frame(runner, tmp_path / "motion.mp4", 2.5)
    # Card at x=70..470, y=1420..1620 → 1/10 scale for the sample.
    assert during[145:160, 10:45].mean() > 200
    assert after[145:160, 10:45].mean() < 30  # overlay ended; the black clip passes through
    assert during[13:21, 82:100].mean() > 200 and after[13:21, 82:100].mean() > 200  # logo stays
    # The static ASS card is not drawn on top of the animated one.
    ass = open(result["caption_paths"]["ass"], encoding="utf-8").read()
    assert "Style: LowerThird" not in ass and "Studio Fictício" not in ass
    output = MediaProbe(runner).inspect(tmp_path / "motion.mp4")
    assert (output["width"], output["height"]) == (1080, 1920)
    assert abs(output["duration_us"] - 3_000_000) <= 70_000  # not cut at the overlay's end


def test_without_motion_entry_the_static_card_is_unchanged(runner, tmp_path):  # noqa: F811
    source = _fixture(runner, tmp_path / "source.mp4", audio=True)
    result = ClipRenderer(runner).render_clip(
        source, tmp_path / "static.mp4", start_us=0, end_us=2_000_000, style="Bold",
        crop={"mode": "center"}, branding={"lower_third": dict(LOWER_THIRD)},
    )
    ass = open(result["caption_paths"]["ass"], encoding="utf-8").read()
    assert "Style: LowerThird" in ass and "Studio Fictício" in ass
