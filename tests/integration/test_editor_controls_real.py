"""Real FFmpeg renders: low-res preview, smart captions and eased smart zoom."""

from __future__ import annotations

from fractions import Fraction

import pytest
from test_clips_real import _fixture, runner  # noqa: F401  (fixture reuse)

from workers.ai_editor.compiler import OutputEffect, TimelineEffects
from workers.rendering.clips import ClipRenderer
from workers.rendering.media import MediaError, MediaProbe

pytestmark = pytest.mark.real_media

WORDS = [
    {"start_us": i * 300_000, "end_us": i * 300_000 + 250_000, "text": t, "timestamp_source": "asr_word"}
    for i, t in enumerate("Atenção: crescemos 47% neste trimestre importante.".split())
]


@pytest.mark.parametrize("width", [360, 540])
def test_preview_renders_small_vertical_mp4_with_same_duration(runner, tmp_path, width):  # noqa: F811
    source = _fixture(runner, tmp_path / "source.mp4", audio=True)
    renderer = ClipRenderer(runner)
    final = renderer.render_clip(source, tmp_path / "final.mp4", start_us=0, end_us=2_000_000,
                                 words=WORDS, style="Bold", crop={"mode": "center"})
    preview = renderer.render_clip(source, tmp_path / "preview.mp4", start_us=0, end_us=2_000_000,
                                   words=WORDS, style="Bold", crop={"mode": "center"},
                                   preview_width=width)
    metadata = MediaProbe(runner).inspect(tmp_path / "preview.mp4")
    assert (metadata["width"], metadata["height"]) == (width, width * 16 // 9)
    assert Fraction(metadata["avg_frame_rate"]) == 30 and metadata["has_audio"]
    assert abs(metadata["duration_us"] - final["metadata"]["duration_us"]) <= 70_000
    assert preview["preview"] == {"width": width, "height": width * 16 // 9}
    assert (tmp_path / "preview.mp4").stat().st_size < (tmp_path / "final.mp4").stat().st_size
    with pytest.raises(MediaError):
        renderer.render_clip(source, tmp_path / "bad.mp4", start_us=0, end_us=1_000_000,
                             preview_width=720)


def test_smart_captions_render_and_report(runner, tmp_path):  # noqa: F811
    source = _fixture(runner, tmp_path / "source.mp4", audio=True)
    result = ClipRenderer(runner).render_clip(
        source, tmp_path / "smart.mp4", start_us=0, end_us=2_300_000, words=WORDS,
        style={"preset": "Clean", "font_size": 90},
        crop={"mode": "center"},
        smart_captions={"max_lines": 2, "keyword_emphasis": True, "emoji": True},
    )
    smart = result["captions"]["smart"]
    assert smart["keyword_highlights"] and smart["keyword_highlights"][0]["text"] == "47%"
    ass = open(result["caption_paths"]["ass"], encoding="utf-8").read()
    assert "\\N" in ass and "⚠" in ass
    assert MediaProbe(runner).inspect(tmp_path / "smart.mp4")["width"] == 1080


def test_eased_zoom_renders_and_differs_from_step_zoom(runner, tmp_path):  # noqa: F811
    import subprocess

    np = pytest.importorskip("numpy")
    source = tmp_path / "pattern.mp4"
    subprocess.run([
        runner.ffmpeg_path, "-v", "error", "-nostdin", "-f", "lavfi", "-i",
        "testsrc2=size=640x360:rate=30:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        str(source),
    ], check=True, capture_output=True, timeout=40)

    def render(name, ramp):
        effects = TimelineEffects(duration_us=2_000_000, items=[
            OutputEffect(type="zoom", start_us=500_000, end_us=1_700_000, scale=1.2, ramp_us=ramp)
        ])
        return ClipRenderer(runner).render_clip(
            source, tmp_path / name, start_us=0, end_us=2_000_000, crop={"mode": "center"},
            effects=effects,
        )

    render("step.mp4", 0)
    render("eased.mp4", 350_000)

    def frame(name, seconds):
        raw = runner._run([
            runner.ffmpeg_path, "-v", "error", "-ss", f"{seconds}", "-i", str(tmp_path / name),
            "-frames:v", "1", "-vf", "scale=216:384", "-f", "rawvideo", "-pix_fmt", "gray",
            "pipe:1",
        ], code="frame", phase="frame")
        return np.frombuffer(raw, dtype=np.uint8).astype(float)

    # Mid-ramp frames differ; the fully zoomed middle converges.
    assert np.abs(frame("step.mp4", 0.6) - frame("eased.mp4", 0.6)).mean() > 0.05
    assert np.abs(frame("step.mp4", 1.1) - frame("eased.mp4", 1.1)).mean() < 2
