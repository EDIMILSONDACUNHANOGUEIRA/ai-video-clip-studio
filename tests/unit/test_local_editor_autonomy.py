"""Fictional catalog and transport checks; no model, download or real user database."""

import copy
import json
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError
from test_ai_editor import FakeLLMProvider, context_document

from backend.schemas.editing import (
    AIEditRequest,
    EditingContext,
    EditingOptions,
    EditingSuggestions,
    OwnedVisualAsset,
)
from workers.ai_editor import DirectorAgent, ReviewerAgent
from workers.ai_editor.autonomy import validated_catalog
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.effects_registry import EffectsAgent
from workers.assets.editing import compile_visuals, own_visual_catalog
from workers.llm import OllamaProvider
from workers.llm.providers import _structured_messages
from workers.rendering.media import MediaError
from workers.tasks.ai_editing import prepare_ai_edit

PROJECT = UUID("00000000-0000-4000-8000-000000000701")
ASSET = "00000000-0000-4000-8000-000000000702"
OTHER = "00000000-0000-4000-8000-000000000703"
HASH = "a" * 64
NEW_OPTIONS = (
    "creative_presets",
    "local_visual_assets",
    "normalize_audio",
    "reduce_noise",
    "auto_music",
)


def evidence():
    data = context_document()
    data["segments"][0]["text"] = "Importante conceito Python e software."
    return EditingContext.model_validate(data)


def asset(**changes):
    return OwnedVisualAsset.model_validate(
        {
            "artifact_id": ASSET,
            "sha256": HASH,
            "kind": "image",
            "topic": "technology",
            "duration_us": 2_000_000,
            "eligible_segment_indices": [0],
            **changes,
        }
    )


def metadata(**changes):
    return {
        "provider": "local",
        "license": "owned",
        "authorization_declared": True,
        "normalization": "asset-normalization-v1",
        "kind": "image",
        "topic": "technology",
        "duration_us": 2_000_000,
        **changes,
    }


def row(identifier=ASSET, **changes):
    return SimpleNamespace(
        id=UUID(identifier),
        project_id=changes.pop("project_id", PROJECT),
        kind=changes.pop("kind", "EXTERNAL_ASSET"),
        checksum=changes.pop("checksum", HASH),
        storage_key=f"fictional/{identifier}.png",
        metadata_json=changes.pop("metadata_json", metadata()),
        **changes,
    )


def sessions(rows):
    class Session:
        def scalars(self, statement):
            assert (
                "media_artifacts.project_id" in str(statement)
                and statement._limit_clause.value == 256
            )
            return rows

        def get(self, _model, identifier):
            return next((item for item in rows if item.id == identifier), None)

    @contextmanager
    def factory():
        yield Session()

    return factory


def visual_suggestion(**changes):
    return {
        "type": "visual_asset",
        "segment_index": 0,
        "artifact_id": ASSET,
        "reason": "Ilustrar software mencionado.",
        **changes,
    }


def creative_suggestion(**changes):
    return {
        "type": "creative_preset",
        "segment_index": 0,
        "name": "color_grade",
        "reason": "Tratamento visual suave do trecho.",
        **changes,
    }


def planned(suggestions=None, **flags):
    source = evidence()
    options = EditingOptions(
        category="educational", creative_presets=True, local_visual_assets=True, **flags
    )
    provider = FakeLLMProvider(
        {
            "suggestions": suggestions
            if suggestions is not None
            else [creative_suggestion(), visual_suggestion()]
        }
    )
    directed = DirectorAgent(provider=provider).direct(source, options, visual_catalog=(asset(),))
    compiled = compile_edit(directed.plan, source, options, tool_calls=directed.calls)
    return source, options, provider, directed, compiled


def resolved(source, directed, compiled, rows=None):
    controls = compiled.report.get("autonomous_controls", {}).get("items", [])
    visuals = [item["control"] for item in controls if item["type"] == "visual_asset"]
    expected = {
        ASSET: {"sha256": HASH, "kind": "image", "topic": "technology", "duration_us": 2_000_000}
    }
    cues = compile_visuals(
        visuals,
        compiled,
        source,
        PROJECT,
        sessions(rows or [row()]),
        lambda *_: Path("fictional.png"),
        expected_assets=expected,
    )
    compiled = replace(compiled, visuals=cues)
    compiled.report["creative_effects"] = (
        EffectsAgent()
        .compile(
            [item["control"] for item in controls if item["type"] == "creative_preset"],
            compiled.edl,
        )
        .model_dump(mode="json")
    )
    return compiled


def test_default_serialization_preserves_exact_legacy_options_and_nested_hash_inputs():
    original = {
        "category": None,
        "intensity": "professional",
        "captions": True,
        "caption_emphasis": True,
        "zoom": True,
        "remove_pauses": False,
        "transitions": False,
        "sound_effects": False,
    }
    defaults = EditingOptions()
    assert all(getattr(defaults, key) is False for key in NEW_OPTIONS)
    assert defaults.model_dump() == original
    assert json.loads(defaults.model_dump_json()) == original
    nested = AIEditRequest(expected_revision=1)
    assert nested.model_dump()["options"] == original
    assert json.loads(nested.model_dump_json())["options"] == original
    assert EditingOptions(**dict.fromkeys(NEW_OPTIONS, False)).model_dump() == original


@pytest.mark.parametrize("key", NEW_OPTIONS)
def test_new_options_are_explicit_opt_ins_and_strict_booleans(key):
    selected = EditingOptions(**{key: True})
    assert selected.model_dump()[key] is True
    assert EditingOptions.model_validate(selected.model_dump()) == selected
    with pytest.raises(ValidationError):
        EditingOptions(**{key: "true"})


def test_director_uses_one_bounded_call_and_preserves_source_and_catalog():
    source, options, provider, directed, compiled = planned()
    before = source.model_dump_json()
    assert directed.plan.llm_status == "applied"
    assert len(provider.requests) == 1
    request = provider.requests[0]
    assert request["response_budget"]["max_suggestions"] == 2
    assert request["creative_presets"] == ["color_grade"]
    assert request["visual_catalog"] == [
        {
            "artifact_id": ASSET,
            "kind": "image",
            "topic": "technology",
            "eligible_segment_indices": [0],
        }
    ]
    assert "sha256" not in json.dumps(request["visual_catalog"])
    selections = [
        item
        for item in directed.plan.timeline
        if item.action.type in {"creative_preset", "visual_asset"}
    ]
    assert len(selections) == 2 and all(
        (item.start_us, item.end_us) == (0, 2_000_000) for item in selections
    )
    assert selections[1].action.sha256 == HASH
    ready = resolved(source, directed, compiled)
    assert (
        ReviewerAgent().review_compilation(directed.plan, source, options, ready).status
        == "approved"
    )
    assert source.model_dump_json() == before


@pytest.mark.parametrize(
    "suggestion",
    [
        visual_suggestion(artifact_id=OTHER),
        visual_suggestion(segment_index=1),
        visual_suggestion(segment_index=4999),
        creative_suggestion(name="vignette"),
        creative_suggestion(segment_index=4999),
        creative_suggestion(name="callout"),
        visual_suggestion(path="C:/private.mp4"),
        visual_suggestion(url="https://example.com/file"),
        creative_suggestion(strength=0.5),
        creative_suggestion(start_us=0),
        creative_suggestion(command="powershell -c fake"),
    ],
)
def test_invalid_or_ungrounded_model_payloads_fallback_atomically(suggestion):
    source, options, _, directed, _ = planned([creative_suggestion(), suggestion])
    assert directed.plan.llm_status == "fallback"
    assert "LLM_RESPONSE_INVALID" in directed.plan.warnings
    assert not any(
        item.action.type in {"creative_preset", "visual_asset"} for item in directed.plan.timeline
    )
    baseline = DirectorAgent().direct(source, options)
    assert directed.plan.timeline == baseline.plan.timeline


@pytest.mark.parametrize(
    "suggestions",
    [
        [creative_suggestion(), creative_suggestion(segment_index=1)],
        [visual_suggestion(), visual_suggestion()],
        [
            creative_suggestion(),
            visual_suggestion(),
            {"type": "zoom", "segment_index": 0, "scale": 1.05, "reason": "Extra"},
        ],
    ],
)
def test_per_kind_and_global_suggestion_budgets_are_atomic(suggestions):
    _, _, _, directed, _ = planned(suggestions)
    assert directed.plan.llm_status == "fallback"


def test_no_catalog_or_opt_in_never_creates_automatic_visual_or_preset():
    source = evidence()
    provider = FakeLLMProvider({"suggestions": [visual_suggestion()]})
    plan = DirectorAgent(provider=provider).direct(source, EditingOptions())
    assert plan.plan.llm_status == "fallback"
    assert (
        "visual_catalog" not in provider.requests[0]
        and "creative_presets" not in provider.requests[0]
    )
    assert not any(item.action.type == "visual_asset" for item in plan.plan.timeline)
    with pytest.raises(ValueError):
        DirectorAgent().direct(source, EditingOptions(), visual_catalog=(asset(),))


@pytest.mark.parametrize(
    "change",
    [
        {"project_id": UUID(OTHER)},
        {"kind": "AI_EDIT_PLAN"},
        {"metadata_json": metadata(provider="pexels", license="Pexels")},
        {"metadata_json": metadata(authorization_declared=False)},
        {"metadata_json": metadata(normalization="raw")},
        {"metadata_json": metadata(topic="nature")},
        {"metadata_json": metadata(duration_us=1)},
        {"metadata_json": metadata(kind="sound")},
        {"checksum": "bad"},
    ],
)
def test_catalog_does_not_include_foreign_external_unlicensed_raw_or_unrelated_assets(change):
    assert own_visual_catalog(evidence(), PROJECT, sessions([row(**change)])) == ()


def test_catalog_is_bounded_and_contains_no_path_title_url_or_user_text():
    rows = [
        row(
            str(UUID(int=800 + i)),
            metadata_json=metadata(title="private title", source_url="https://example.com/private"),
        )
        for i in range(6)
    ]
    catalog = own_visual_catalog(evidence(), PROJECT, sessions(rows))
    assert len(catalog) == 4
    serialized = json.dumps([item.model_dump() for item in catalog])
    assert (
        "private" not in serialized
        and "source_url" not in serialized
        and "storage_key" not in serialized
    )


@pytest.mark.parametrize(
    "change",
    [{"eligible_segment_indices": [1]}, {"topic": "nature"}, {"eligible_segment_indices": [0, 0]}],
)
def test_catalog_indexes_are_original_grounded_not_arbitrary(change):
    with pytest.raises(ValueError):
        validated_catalog([asset().model_dump() | change], evidence())


def test_saved_plan_replay_uses_pinned_catalog_snapshot_without_llm_or_new_selection():
    source, options, provider, directed, compiled = planned()
    ready = resolved(source, directed, compiled)
    replay = DirectorAgent.replay(directed.plan)
    again = compile_edit(replay.plan, source, options, tool_calls=replay.calls)
    again = resolved(source, replay, again)
    assert again.report == ready.report
    assert len(provider.requests) == 1
    assert (
        ReviewerAgent().review_compilation(replay.plan, source, options, again).status == "approved"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"checksum": "b" * 64},
        {"project_id": UUID(OTHER)},
        {"metadata_json": metadata(kind="video")},
        {"metadata_json": metadata(topic="education")},
        {"metadata_json": metadata(duration_us=3_000_000)},
        {"metadata_json": metadata(provider="pexels", license="Pexels")},
    ],
)
def test_replay_rejects_changed_bytes_ownership_or_catalog_metadata(change):
    source, _, _, directed, compiled = planned()
    with pytest.raises((ValueError, MediaError)):
        resolved(source, directed, compiled, [row(**change)])


def test_manual_disable_omits_autonomous_controls_and_allows_original_sources():
    source, options, _, directed, _ = planned()
    disabled = [
        i
        for i, item in enumerate(directed.plan.timeline)
        if item.action.type in {"visual_asset", "creative_preset"}
    ]
    compiled = compile_edit(directed.plan, source, options, disabled_decisions=disabled)
    assert "autonomous_controls" not in compiled.report
    assert all(item["code"] == "DISABLED_BY_USER" for item in compiled.report["skipped_decisions"])
    assert (
        ReviewerAgent()
        .review_compilation(directed.plan, source, options, compiled, disabled=disabled)
        .status
        == "approved"
    )


@pytest.mark.parametrize("field", ["checksum", "preset", "controls", "visual_time"])
def test_reviewer_rejects_mutation_after_compilation(field):
    source, options, _, directed, compiled = planned()
    compiled = resolved(source, directed, compiled)
    if field == "checksum":
        compiled = replace(compiled, visuals=(replace(compiled.visuals[0], checksum="b" * 64),))
    elif field == "visual_time":
        compiled = replace(compiled, visuals=(replace(compiled.visuals[0], start_us=1),))
    elif field == "preset":
        compiled.report["creative_effects"]["items"][0]["strength"] = 0.5
    else:
        compiled.report["autonomous_controls"]["items"][0]["control"]["end_us"] = 1
    with pytest.raises(MediaError, match="revisão técnica"):
        ReviewerAgent().review_compilation(directed.plan, source, options, compiled)


def test_restricted_ollama_grammar_binds_each_owned_id_to_eligible_original_segment():
    _, _, provider, _, _ = planned()
    request = provider.requests[0]
    before = copy.deepcopy(request)
    grammar = OllamaProvider._editor_format(request, EditingSuggestions)
    assert grammar["properties"]["suggestions"]["maxItems"] == 2
    visual = [
        branch
        for branch in grammar["properties"]["suggestions"]["items"]["anyOf"]
        if branch.get("properties", {}).get("type", {}).get("const") == "visual_asset"
    ]
    assert len(visual) == 1
    assert visual[0]["properties"]["artifact_id"]["enum"] == [ASSET]
    assert visual[0]["properties"]["segment_index"]["enum"] == [0]
    assert "path" not in visual[0]["properties"] and visual[0]["additionalProperties"] is False
    assert grammar["$defs"]["SuggestedCreativePreset"]["properties"]["name"]["enum"] == [
        "color_grade"
    ]
    assert request == before
    assert "artifact_id" in _structured_messages(request)[0]["content"]


def test_legacy_grammar_has_no_new_opt_in_branches_and_empty_evidence_permits_no_actions():
    source = evidence()
    provider = FakeLLMProvider()
    DirectorAgent(provider=provider).direct(source)
    grammar = OllamaProvider._editor_format(provider.requests[0], EditingSuggestions)
    assert all(
        "SuggestedCreativePreset" not in str(branch) and "SuggestedVisualAsset" not in str(branch)
        for branch in grammar["properties"]["suggestions"]["items"]["anyOf"]
    )
    no_evidence = OllamaProvider._editor_format({"segments": []}, EditingSuggestions)
    assert no_evidence["properties"]["suggestions"]["enum"] == [[]]


@pytest.mark.parametrize("kind", ["visual", "creative"])
@pytest.mark.parametrize("saved_plan", [False, True])
def test_worker_manual_priority_preserves_captions_when_three_manual_controls_fill_budget(
    kind, saved_plan, monkeypatch, tmp_path
):
    """Exercise the actual prepare boundary: auto interval would overlap manual 0–1s."""
    import workers.tasks.ai_editing as task

    source, options, _, directed, compiled = planned()
    placements = [
        {"artifact_id": ASSET, "start_us": start, "end_us": start + 1_000_000}
        for start in (0, 5_000_000, 10_000_000)
    ]
    creative = [
        {"name": "vignette", "start_us": start, "end_us": start + 1_000_000, "strength": 0.15}
        for start in (0, 5_000_000, 10_000_000)
    ]
    controls = {"visual_assets": placements} if kind == "visual" else {"creative_effects": creative}
    provider = FakeLLMProvider()
    monkeypatch.setattr(task, "build_editing_context", lambda *args, **kwargs: source)
    monkeypatch.setattr(
        task.DirectorAgent, "from_settings", lambda _: DirectorAgent(provider=provider)
    )
    monkeypatch.setattr(task, "ProjectSoundLibrary", lambda *args: None)
    asset_row = row()
    clip_id, plan_id = str(UUID(int=910)), str(UUID(int=911))
    plan_path = tmp_path / "saved-fictional-plan.json"
    if saved_plan:
        controls["source_plan_id"] = plan_id
        plan_path.write_text(
            json.dumps(
                {
                    "options": options.model_dump(mode="json"),
                    "proposal": directed.plan.model_dump(mode="json"),
                    "compilation": compiled.report,
                }
            ),
            encoding="utf-8",
        )
    plan_row = SimpleNamespace(
        id=UUID(plan_id),
        project_id=PROJECT,
        kind="AI_EDIT_PLAN",
        metadata_json={"clip_id": clip_id},
        storage_key="fictional/plan.json",
        checksum=HASH,
    )

    @contextmanager
    def factory():
        class Session:
            def scalars(self, _statement):
                return []  # Empty fictional scene catalog.

            def get(self, _model, identifier):
                return (
                    plan_row
                    if identifier == plan_row.id
                    else asset_row
                    if identifier == asset_row.id
                    else None
                )

        yield Session()

    target = {
        "clip_id": clip_id,
        "revision_id": str(UUID(int=912)),
        "document": {"start_us": 0, "end_us": 20_000_000, "captions": [], "music_asset_id": None},
    }
    result, report, _, new = prepare_ai_edit(
        target,
        {},
        None,
        configuration={
            "ai_edit_options": options.model_dump(mode="json"),
            "ai_edit_controls": controls,
        },
        settings=SimpleNamespace(
            ai_editor_enabled=True, analysis_timeout_seconds=120, sfx_library_root="fictional"
        ),
        sessions=factory,
        duration=20_000_000,
        video_id=source.video_id,
        original_job_id=UUID(int=913),
        job_id=UUID(int=914),
        project_id=PROJECT,
        workspace=tmp_path,
        verified_path=lambda key, _: (
            plan_path if key == "fictional/plan.json" else tmp_path / "fictional.png"
        ),
        remaining=lambda seconds: seconds,
        cancelled=lambda: False,
        audio_origin_us=0,
    )
    assert new is True
    assert any(
        decision["action"]["type"] == "caption" for decision in report["proposal"]["timeline"]
    )
    if saved_plan:
        overridden = [
            i
            for i, decision in enumerate(report["proposal"]["timeline"])
            if decision["action"]["type"]
            == ("visual_asset" if kind == "visual" else "creative_preset")
        ]
        assert set(overridden) <= set(report["controls"]["disabled_decisions"])
        assert not set(overridden).intersection(result.report["applied_decisions"])
        assert all(
            {"decision": index, "code": "DISABLED_BY_USER"} in result.report["skipped_decisions"]
            for index in overridden
        )
        assert provider.requests == []
    else:
        assert len(provider.requests) == 1
        assert (
            "visual_catalog" if kind == "visual" else "creative_presets"
        ) not in provider.requests[0]
    if kind == "visual":
        assert len(result.visuals) == 3
        assert not any(
            item["type"] == "visual_asset"
            for item in result.report.get("autonomous_controls", {}).get("items", [])
        )
    else:
        assert len(result.report["creative_effects"]["items"]) == 3
        assert not any(
            item["type"] == "creative_preset"
            for item in result.report.get("autonomous_controls", {}).get("items", [])
        )
    assert report["workflow"]["compilation_review"]["status"] == "approved"
