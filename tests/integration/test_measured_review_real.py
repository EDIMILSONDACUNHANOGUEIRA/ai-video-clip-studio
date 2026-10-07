from types import SimpleNamespace
from uuid import uuid4

import pytest
import test_clips_real as real

from backend.schemas.editing import EditingContext, EditingOptions
from workers.ai_editor import DirectorAgent
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.corrections import measure_render
from workers.rendering.clips import ClipRenderer

pytestmark = pytest.mark.real_media
runner = real.runner


def test_reviewer_decodes_actual_output_frames_and_pcm(runner, tmp_path):
    source = real._fixture(runner, tmp_path / "source.mp4", moving=True, audio=True)
    context = EditingContext(
        video_id=uuid4(), source_duration_us=3_000_000, start_us=0, end_us=3_000_000
    )
    compiled = compile_edit(DirectorAgent().direct(context).plan, context, EditingOptions())
    result = ClipRenderer(runner).render_clip(
        source, tmp_path / "clip.mp4", start_us=0, end_us=3_000_000, crop={"mode": "fit"}
    )
    settings = SimpleNamespace(
        ffmpeg_path=runner.ffmpeg_path,
        ffprobe_path=runner.ffprobe_path,
        analysis_timeout_seconds=30,
    )
    review = measure_render(
        result,
        {"proposal": {"video_id": str(context.video_id)}},
        {},
        compiled,
        workspace=tmp_path,
        settings=settings,
        remaining=lambda n: n,
        cancelled=lambda: False,
        iteration=0,
    )
    assert 2 <= review.measured["sampled_frames"] <= 8
    assert review.measured["audio_bins"] >= 29
    assert review.measured["saturation_fraction"] == 0
    assert not any(i.action for i in review.issues)
