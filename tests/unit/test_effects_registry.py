import pytest
from pydantic import ValidationError
from test_ai_editor import context, measured_audio

from backend.schemas.editing import AIEditRequest, EditingOptions
from backend.schemas.effects import CreativeEffect
from workers.ai_editor import DirectorAgent
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.effects_registry import EffectsRegistry, MotionAgent


def test_fixed_presets_project_canonical_time_and_catalog_marks_unavailable():
    source = context(start_us=1_000_000)
    compiled = compile_edit(DirectorAgent().direct(source).plan, source, EditingOptions())
    result = EffectsRegistry().compile(
        [{"name": "color_grade", "start_us": 2_000_000, "end_us": 3_000_000}], compiled.edl
    )
    assert result.items[0].start_us == 1_000_000
    assert "eq=contrast=" in EffectsRegistry().filter(result, result.duration_us)
    assert EffectsRegistry.catalog["particles"] == "requires_asset_or_benchmark"


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "arbitrary_ffmpeg"},
        {"strength": 2.0},
        {"strength": float("nan")},
        {"filter": "movie=/private"},
        {"end_us": 9_000_000},
    ],
)
def test_tools_reject_untrusted_filters_and_excessive_parameters(changes):
    raw = {"name": "blur", "start_us": 1_000_000, "end_us": 2_000_000, **changes}
    with pytest.raises(ValidationError):
        AIEditRequest(expected_revision=1, creative_effects=[raw])


def test_effect_crossing_removed_pause_is_rejected():
    source = context(audio=measured_audio())
    options = EditingOptions(category="educational", remove_pauses=True)
    compiled = compile_edit(DirectorAgent().direct(source, options).plan, source, options)
    with pytest.raises(ValueError):
        EffectsRegistry().compile(
            [{"name": "grain", "start_us": 1_000_000, "end_us": 4_000_000}], compiled.edl
        )


@pytest.mark.parametrize(
    "region",
    [
        None,
        {"x": 0.9, "y": 0.2, "width": 0.2, "height": 0.3},
        {"x": 0.2, "y": 0.6, "width": 0.6, "height": 0.3},
        {"x": float("nan"), "y": 0.2, "width": 0.6, "height": 0.3},
        {"x": 0.2, "y": 0.2, "width": 0.01, "height": 0.3},
        {"x": 0.2, "y": 0.2, "width": 0.6, "height": 0.3, "text": "untrusted"},
    ],
)
def test_callout_rejects_missing_unsafe_or_untrusted_region(region):
    with pytest.raises(ValidationError):
        CreativeEffect(name="callout", start_us=0, end_us=1_000_000, region=region)


def test_only_callout_accepts_region_and_reports_manual_motion():
    region = {"x": 0.2, "y": 0.2, "width": 0.6, "height": 0.3}
    with pytest.raises(ValidationError):
        CreativeEffect(name="blur", start_us=0, end_us=1_000_000, region=region)
    source = context(start_us=1_000_000)
    directed = DirectorAgent().direct(source)
    compiled = compile_edit(directed.plan, source, EditingOptions())
    effect = {"name": "callout", "start_us": 2_000_000, "end_us": 3_000_000, "region": region}
    timeline = EffectsRegistry().compile([effect], compiled.edl)
    filters = EffectsRegistry().filter(timeline, timeline.duration_us)
    assert timeline.items[0].start_us == 1_000_000
    assert filters.count("drawbox=") == 2
    assert "gte(t,1.000000)*lt(t,1.250000)" in filters
    assert "gte(t,1.250000)*lt(t,2.000000)" in filters
    assert EffectsRegistry.catalog["callout"] == "creative_preset"
    report = MotionAgent().assess(directed.plan, timeline.model_dump()["items"])
    assert report["manual_callouts"] == 1 and report["semantic_tracking"] is False
