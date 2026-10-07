"""Manual review cannot forge effects, source evidence, placements or asset ownership."""

from uuid import uuid4

import pytest
from test_ai_editor import context, measured_audio

from backend.schemas.editing import AIEditRequest, EditingOptions
from workers.ai_editor import AIEditingDirector
from workers.ai_editor.compiler import compile_edit
from workers.assets.editing import compile_visuals


def test_manual_omission_changes_actual_edl_without_mutating_the_plan():
    evidence = context(audio=measured_audio())
    options = EditingOptions(category="educational", remove_pauses=True)
    plan = AIEditingDirector().plan(evidence, options)
    original = plan.model_dump_json()
    pauses = [i for i, d in enumerate(plan.timeline) if d.action.type == "pause_removal"]
    assert pauses
    compiled = compile_edit(plan, evidence, options, disabled_decisions=pauses)
    assert compiled.edl["output_duration_us"] == evidence.end_us - evidence.start_us
    assert plan.model_dump_json() == original
    assert all(
        {"decision": i, "code": "DISABLED_BY_USER"} in compiled.report["skipped_decisions"]
        for i in pauses
    )
    assert not set(pauses) & set(compiled.report["applied_decisions"])


@pytest.mark.parametrize("disabled", [[-1], [256], [True], ["0"]])
def test_compiler_refuses_untrusted_manual_decision_indexes(disabled):
    evidence, options = context(), EditingOptions()
    with pytest.raises(ValueError):
        compile_edit(
            AIEditingDirector().plan(evidence, options),
            evidence,
            options,
            disabled_decisions=disabled,
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"disabled_decisions": [0]},
        {"source_plan_id": "invalid"},
        {"source_plan_id": str(uuid4()), "disabled_decisions": [0, 0]},
        {"source_plan_id": str(uuid4()), "disabled_decisions": [True]},
        {"sound_asset_ids": ["invalid"]},
        {"visual_assets": [{"artifact_id": str(uuid4()), "start_us": 0, "end_us": 5_000_000}]},
        {
            "visual_assets": [
                {
                    "artifact_id": str(uuid4()),
                    "start_us": 0,
                    "end_us": 1_000_000,
                    "path": "/private",
                }
            ]
        },
    ],
)
def test_manual_request_only_accepts_owned_ids_and_bounded_controls(changes):
    with pytest.raises(ValueError):
        AIEditRequest.model_validate({"expected_revision": 1, **changes})


def test_visual_placement_preserves_source_map_and_limits_exposure(monkeypatch):
    evidence, options = context(), EditingOptions()
    compiled = compile_edit(AIEditingDirector().plan(evidence, options), evidence, options)
    identifier = str(uuid4())
    monkeypatch.setattr(
        "workers.assets.editing.owned_asset",
        lambda *args: (
            "/fictitious/path.mp4",
            "a" * 64,
            {
                "kind": "video",
                "provider": "pexels",
                "license": "Pexels",
                "authorization_declared": True,
                "normalization": "asset-normalization-v1",
                "duration_us": 4_000_000,
            },
        ),
    )
    placement = {"artifact_id": identifier, "start_us": 1_000_000, "end_us": 3_000_000}
    cues = compile_visuals([placement], compiled, evidence, uuid4(), None, None)
    assert len(cues) == 1 and cues[0].start_us == 1_000_000 and cues[0].end_us == 3_000_000
    with pytest.raises(ValueError, match="Overlapping"):
        compile_visuals([placement, placement], compiled, evidence, uuid4(), None, None)
    with pytest.raises(ValueError, match="quarter"):
        compile_visuals(
            [placement, placement | {"start_us": 5_000_000, "end_us": 9_000_000}],
            compiled,
            evidence,
            uuid4(),
            None,
            None,
        )


def test_visual_crossing_removed_pause_is_refused(monkeypatch):
    evidence, options = (
        context(audio=measured_audio()),
        EditingOptions(category="educational", remove_pauses=True),
    )
    compiled = compile_edit(AIEditingDirector().plan(evidence, options), evidence, options)
    with pytest.raises(ValueError, match="removed pause"):
        compile_visuals(
            [{"artifact_id": str(uuid4()), "start_us": 1_500_000, "end_us": 3_500_000}],
            compiled,
            evidence,
            uuid4(),
            None,
            None,
        )


def test_selected_project_sound_is_a_verified_fallback_after_local_library(tmp_path, monkeypatch):
    from test_ai_compiler import sound_library

    from workers.assets.editing import ProjectSoundLibrary

    selected_library = sound_library(tmp_path / "external")
    selected = selected_library.resolve("soft_impact")
    metadata = {
        "kind": "sound",
        "topic": "soft_impact",
        "provider": "freesound",
        "license": "CC0-1.0",
        "author": "Synthetic",
        "origin": "https://freesound.org/",
        "normalization": "asset-normalization-v1",
        "sha256": selected.checksum,
    }
    monkeypatch.setattr(
        "workers.assets.editing.owned_asset",
        lambda *args: (selected.path, selected.checksum, metadata),
    )
    identifier = str(uuid4())
    project_library = ProjectSoundLibrary(tmp_path / "empty", [identifier], uuid4(), None, None)
    assert project_library.resolve("soft_impact").attribution["provider"] == "freesound"
    assert project_library.resolve("soft_impact", "0" * 64) is None
    evidence, options = context(), EditingOptions(category="educational", sound_effects=True)
    result = compile_edit(
        AIEditingDirector().plan(evidence, options), evidence, options, library=project_library
    )
    assert result.sounds and result.report["sounds"][0]["license"] == "CC0-1.0"
    sound_library(tmp_path / "local")
    preferred = ProjectSoundLibrary(tmp_path / "local", [identifier], uuid4(), None, None)
    assert preferred.resolve("soft_impact").attribution["license"] == "owned"
