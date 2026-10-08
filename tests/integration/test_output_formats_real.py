"""Dimensions, decoded pixels, mixed graphs and source integrity on synthetic footage."""

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from backend.schemas.output import OUTPUT_SIZES
from workers.ai_editor.quality_gate import quality_gate
from workers.rendering.clips import ClipRenderer
from workers.rendering.media import FFmpegRunner

pytestmark = pytest.mark.real_media


@pytest.fixture
def renderer(tmp_path):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg ausente; formatos reais não renderizados.")
    runner = FFmpegRunner("ffmpeg", "ffprobe", timeout_seconds=180)
    source = tmp_path / "synthetic.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
                    "testsrc2=s=640x360:r=30:d=2", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=48000:duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                   check=True, capture_output=True, timeout=30)
    return ClipRenderer(runner), source


def frame(path):
    import numpy as np
    data = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", "0.7", "-i", str(path),
                           "-vf", "scale=360:640", "-frames:v", "1", "-pix_fmt", "rgb24",
                           "-f", "rawvideo", "pipe:1"], check=True, capture_output=True, timeout=30).stdout
    return np.frombuffer(data, dtype=np.uint8).reshape((640, 360, 3)).astype(float)


@pytest.mark.parametrize("format", list(OUTPUT_SIZES))
def test_full_exports_have_requested_dimensions_and_preserve_audio_and_captions(renderer, tmp_path, format):
    tool, source = renderer
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    result = tool.render_clip(source, tmp_path / "output.mp4", start_us=0, end_us=1_000_000,
        output_format=format, crop={"mode":"center"},
        words=[{"start_us":0, "end_us":950_000, "text":"Teste local", "timestamp_source":"asr_word"}],
        style="Impacto", smart_captions={"punctuation_breaks":True})
    assert (result["width"], result["height"]) == OUTPUT_SIZES[format]
    assert result["metadata"]["has_audio"]
    gate = quality_gate(result, {"output_format": format}, None, None)
    assert gate["status"] == "PASS" and gate["blocks_export"] is False
    ass = Path(result["caption_paths"]["ass"]).read_text()
    assert f"PlayResX: {result['width']}" in ass and f"PlayResY: {result['height']}" in ass
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("format", list(OUTPUT_SIZES))
@pytest.mark.parametrize("mode", ["fit_blur","split"])
def test_new_layouts_work_on_an_edited_timeline(renderer, tmp_path, format, mode):
    tool, source = renderer
    result = tool.render_clip(source, tmp_path / "layout.mp4", start_us=0, end_us=2_000_000,
        output_format=format, crop={"mode":mode}, preview_width=360,
        keep_intervals=[{"start_us":0,"end_us":800_000},{"start_us":1_200_000,"end_us":2_000_000}])
    width, height = OUTPUT_SIZES[format]
    assert result["width"] == 360 and result["height"] == round(360 * height / width / 2) * 2
    assert abs(result["duration_us"] - 1_600_000) < 70_000
    assert result["metadata"]["has_audio"]
    gate = quality_gate(result, {"output_format": format}, None, None)
    assert gate["status"] == "PASS" and gate["blocks_export"] is False


def test_blurred_background_is_visible_and_the_center_stays_sharp(renderer, tmp_path):
    import numpy as np
    tool, source = renderer
    plain = tool.render_clip(source, tmp_path / "fit.mp4", start_us=0, end_us=1_200_000,
                            crop={"mode":"fit"}, preview_width=360)
    blur = tool.render_clip(source, tmp_path / "blur.mp4", start_us=0, end_us=1_200_000,
                           crop={"mode":"fit_blur"}, preview_width=360)
    fitted, blurred = frame(plain["path"]), frame(blur["path"])
    assert fitted[:150].mean() < 2
    assert blurred[:150].mean() > 20
    assert np.abs(fitted[235:400] - blurred[235:400]).mean() < 10
