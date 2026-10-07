"""Actual pixels verify temporal/spatial limits and the two-stage manual callout."""

import hashlib

import numpy as np
import pytest
import test_clips_real as real

from workers.ai_editor.effects_registry import EffectsRegistry
from workers.rendering.clips import ClipRenderer
from workers.rendering.edl import edit_decision_list

pytestmark = pytest.mark.real_media
runner = real.runner


def test_manual_callout_enters_settles_and_leaves_without_changing_source(runner, tmp_path):
    source = real._fixture(runner, tmp_path / "source.mp4", audio=True)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    timeline = EffectsRegistry().compile(
        [
            {
                "name": "callout",
                "start_us": 1_000_000,
                "end_us": 1_600_000,
                "region": {"x": 0.2, "y": 0.2, "width": 0.6, "height": 0.3},
            }
        ],
        edit_decision_list(0, 3_000_000, None),
    )
    output = tmp_path / "callout.mp4"
    result = ClipRenderer(runner).render_clip(
        source,
        output,
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        creative_effects=timeline,
    )
    counts = []
    for seconds in (0.5, 1.1, 1.4, 1.9):
        frame = real._frame(runner, output, seconds).astype(np.int16)
        mask = (frame[:, :, 1] > 70) & (frame[:, :, 1] > frame[:, :, 0] + 15)
        counts.append(int(mask.sum()))
        if mask.any():
            y, x = np.where(mask)
            assert x.min() >= 52 and x.max() <= 217
            assert y.min() >= 94 and y.max() <= 241
        assert frame[365:, :, :].max() < 8  # Lower caption area stays clear.
    assert counts[0] == counts[3] == 0
    assert counts[1] > counts[2] > 100
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    assert abs(result["metadata"]["duration_us"] - 3_000_000) < 70_000
    assert result["metadata"]["has_audio"]
