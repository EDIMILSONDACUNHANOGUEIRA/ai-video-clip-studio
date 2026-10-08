"""Exercise bundled fonts through libass and actual encoded, synthetic footage."""

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from workers.captions.renderer import FONT_DIRECTORY
from workers.rendering.clips import ClipRenderer, filter_path
from workers.rendering.media import FFmpegRunner

pytestmark = pytest.mark.real_media


@pytest.mark.parametrize("smart", [False, True])
@pytest.mark.parametrize(
    ("preset", "font"),
    [("Hormozi", "Poppins-Black"), ("Neon", "Poppins-Bold"),
     ("Impacto", "Anton-Regular"), ("Caixa", "BebasNeue-Regular")],
)
def test_new_styles_are_burned_using_their_bundled_font(tmp_path, preset, font, smart):
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("FFmpeg/ffprobe ausentes; fontes reais não verificadas.")
    runner = FFmpegRunner(ffmpeg, ffprobe, timeout_seconds=120)
    source = tmp_path / "synthetic.mp4"
    subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
         "color=black:s=320x180:r=30:d=1.5", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)],
        check=True, capture_output=True, timeout=30,
    )
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    result = ClipRenderer(runner).render_clip(
        source, tmp_path / "captioned.mp4", start_us=0, end_us=1_500_000,
        words=[{"start_us": 0, "end_us": 1_400_000, "text": "Teste local",
                "timestamp_source": "asr_word"}],
        style=preset, crop={"mode": "center"}, preview_width=360,
        smart_captions={"punctuation_breaks": True} if smart else None,
    )
    assert (result["width"], result["height"]) == (360, 640)
    runner.decode(Path(result["path"]))
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash
    # Use exactly the ASS and font directory used by ClipRenderer, with libass logging.
    rendered = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "verbose", "-nostdin", "-f", "lavfi", "-i",
         "color=black:s=1080x1920:r=10:d=1",
         "-vf", f"ass='{filter_path(result['caption_paths']['ass'])}':fontsdir='{filter_path(FONT_DIRECTORY)}'",
         "-f", "null", "-"],
        check=True, capture_output=True, timeout=30,
    )
    selections = re.findall(r"fontselect:.*?-> (.*)", rendered.stderr.decode("utf-8", "replace"))
    assert selections and all(font in selection for selection in selections), selections
    pixels = subprocess.run(
        [ffmpeg, "-v", "error", "-nostdin", "-ss", "0.7", "-i", str(result["path"]),
         "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
        check=True, capture_output=True, timeout=30,
    ).stdout
    assert len(pixels) == 360 * 640 * 3
    assert sum(value > 100 for value in pixels) > 200  # Burned text visible on black footage.
