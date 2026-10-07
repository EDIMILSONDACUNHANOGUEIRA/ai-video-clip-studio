"""Actual sparse decoding of synthetic video with nonzero source origin."""

from uuid import uuid4

import pytest
import test_clips_real as real

from backend.schemas.editing import EditingContext
from workers.ai_editor.visual_context import VisualContextBuilder
from workers.rendering.media import MediaProbe

pytestmark = pytest.mark.real_media
runner = real.runner


def test_visual_builder_reads_actual_pixels_and_canonical_timestamps(runner, tmp_path):
    source = real._fixture(runner, tmp_path / "sample.mp4", moving=True, origin=2)
    metadata = MediaProbe(runner).inspect(source)
    context = EditingContext(
        video_id=uuid4(),
        source_duration_us=metadata["duration_us"],
        start_us=0,
        end_us=metadata["duration_us"],
    )
    samples = VisualContextBuilder().build(source, metadata, context, runner=runner)
    assert 2 <= len(samples.context.frames) <= 8
    assert len(samples.images) == len(samples.context.frames)
    assert samples.context.frames[0].time_us == 0
    assert any(
        f.change_from_previous and f.change_from_previous > 0 for f in samples.context.frames
    )
    assert all(f.brightness < 0.2 for f in samples.context.frames)
    assert all(b.startswith(b"\xff\xd8") and len(b) < 180_000 for b in samples.images)
