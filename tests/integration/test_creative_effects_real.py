import pytest
import test_clips_real as real

from workers.ai_editor.effects_registry import EffectsRegistry
from workers.rendering.clips import ClipRenderer
from workers.rendering.edl import edit_decision_list

pytestmark = pytest.mark.real_media
runner = real.runner


@pytest.mark.parametrize("name", EffectsRegistry.supported)
def test_creative_presets_render_actual_video(name, runner, tmp_path):
    source = real._fixture(runner, tmp_path / "source.mp4", moving=True, audio=True)
    timeline = EffectsRegistry().compile(
        [
            {
                "name": name,
                "start_us": 1_000_000,
                "end_us": 1_500_000,
                **(
                    {"region": {"x": 0.2, "y": 0.2, "width": 0.6, "height": 0.3}}
                    if name == "callout"
                    else {}
                ),
            }
        ],
        edit_decision_list(0, 3_000_000, None),
    )
    result = ClipRenderer(runner).render_clip(
        source,
        tmp_path / (name + ".mp4"),
        start_us=0,
        end_us=3_000_000,
        crop={"mode": "fit"},
        creative_effects=timeline,
    )
    assert result["metadata"]["width"] == 1080 and result["metadata"]["has_audio"]
    assert abs(result["metadata"]["duration_us"] - 3_000_000) < 70_000
    assert real._frame(runner, tmp_path / (name + ".mp4"), 1.2).std() > 1
