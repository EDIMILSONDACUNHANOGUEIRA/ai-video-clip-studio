"""Actual orchestration boundaries, using only fictitious data and isolated databases."""

import copy
import time
from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from test_ai_editor import FakeLLMProvider, context, measured_audio
from test_editorial import seeded

from backend.schemas.agents import DirectedEdit, ToolCall
from backend.schemas.editing import EditingOptions
from backend.services.editorial import publish_editorial
from workers.ai_editor import AIEditingDirector, DirectorAgent, ReviewerAgent, ToolRegistry
from workers.ai_editor.compiler import compile_edit
from workers.rendering.clips import ClipRenderer
from workers.rendering.media import MediaError
from workers.tasks.ai_editing import finalize_ai_report
from workers.tasks.editorial import prepare_editorial


def planned(**changes):
    evidence = context(audio=measured_audio())
    options = EditingOptions(category="educational", remove_pauses=True, **changes)
    directed = DirectorAgent().direct(evidence, options)
    compiled = compile_edit(directed.plan, evidence, options, tool_calls=directed.calls)
    return evidence, options, directed, compiled


def rendered(compiled):
    return {
        "metadata": {
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
            "avg_frame_rate": "30/1",
            "has_audio": True,
            "audio_codec": "aac",
            "duration_us": compiled.edl["output_duration_us"],
        },
        "edit_decision_list": copy.deepcopy(compiled.edl),
        "output_duration_us": compiled.edl["output_duration_us"],
        "captions": {"cue_count": 2, "emphasis_applied": []},
    }


def test_director_registry_reviewer_preserve_the_existing_baseline_and_source():
    evidence, options, directed, compiled = planned(sound_effects=True)
    before = evidence.model_dump_json()
    assert directed.plan == AIEditingDirector().plan(evidence, options)
    assert {c.tool for c in directed.calls} <= set(ToolRegistry().names())
    approval = ReviewerAgent().review_compilation(directed.plan, evidence, options, compiled)
    assert approval.status == "approved" and approval.stage == "compilation"
    assert any(
        c["code"] == "SFX_UNAVAILABLE_OR_UNAUTHORIZED"
        for c in compiled.report["tools"]["calls"]
        if c["status"] == "skipped"
    )
    assert (
        ReviewerAgent().review_render(compiled, rendered(compiled), expected_audio=True).status
        == "approved"
    )
    assert evidence.model_dump_json() == before


def test_saved_plan_uses_registered_tools_without_another_llm_request():
    provider = FakeLLMProvider()
    evidence, options = context(), EditingOptions()
    directed = DirectorAgent(provider=provider).direct(evidence, options)
    calls_before = len(provider.requests)
    replay = DirectorAgent.replay(directed.plan)
    compiled = compile_edit(replay.plan, evidence, options, tool_calls=replay.calls)
    ReviewerAgent().review_compilation(replay.plan, evidence, options, compiled)
    assert len(provider.requests) == calls_before == 1


@pytest.mark.parametrize(
    "case", ["unknown_tool", "wrong_tool", "missing", "duplicate", "outside", "command"]
)
def test_director_calls_are_exact_references_not_executable_payloads(case):
    _, _, directed, _ = planned()
    data = directed.model_dump()
    if case == "unknown_tool":
        data["calls"][0]["tool"] = "shell"
    elif case == "wrong_tool":
        data["calls"][0]["tool"] = "sound_effect"
    elif case == "missing":
        data["calls"].pop()
    elif case == "duplicate":
        data["calls"][1] = data["calls"][0]
    elif case == "outside":
        data["calls"][0]["decision"] = 255
    else:
        data["calls"][0]["command"] = "forbidden"
    with pytest.raises(ValidationError):
        DirectedEdit.model_validate(data)


def test_registry_revalidates_constructed_calls_before_any_execution():
    evidence, options, directed, _ = planned()
    forged = list(directed.calls)
    forged[-1] = ToolCall.model_construct(tool="shell", decision=len(forged) - 1)
    with pytest.raises(ValidationError):
        compile_edit(directed.plan, evidence, options, tool_calls=forged)


@pytest.mark.parametrize(
    "case", ["edl", "effects", "missing_decision", "duplicate_decision", "tool_audit", "evidence"]
)
def test_reviewer_detects_corrupted_compilation_instead_of_approving(case):
    evidence, options, directed, compiled = planned()
    compiled = replace(
        compiled, report=copy.deepcopy(compiled.report), edl=copy.deepcopy(compiled.edl)
    )
    plan = directed.plan
    if case == "edl":
        compiled.edl["output_duration_us"] += 1
    elif case == "effects":
        compiled = replace(compiled, effects=compiled.effects.model_copy(update={"items": []}))
    elif case == "missing_decision":
        compiled.report["applied_decisions"].pop()
    elif case == "duplicate_decision":
        compiled.report["applied_decisions"].append(compiled.report["applied_decisions"][0])
    elif case == "tool_audit":
        compiled.report["tools"]["calls"][0]["tool"] = "zoom"
    else:
        plan = plan.model_copy(update={"video_id": uuid4()})
    with pytest.raises(MediaError) as error:
        ReviewerAgent().review_compilation(plan, evidence, options, compiled)
    assert error.value.code == "AI_REVIEW_COMPILATION_REJECTED"


def test_manual_omission_is_respected_and_a_missing_caption_is_not_claimed_applied():
    evidence, options, directed, _ = planned()
    index = next(i for i, d in enumerate(directed.plan.timeline) if d.action.type == "zoom")
    compiled = compile_edit(directed.plan, evidence, options, disabled_decisions=[index])
    ReviewerAgent().review_compilation(directed.plan, evidence, options, compiled, disabled=[index])
    report = {"proposal": directed.plan.model_dump(mode="json"), "compilation": compiled.report}
    result = rendered(compiled)
    result["captions"]["cue_count"] = 0
    finalize_ai_report(report, result)
    assert all(
        call["status"] == "skipped"
        for call in compiled.report["tools"]["calls"]
        if call["tool"] in {"caption", "caption_emphasis"} or call["decision"] == index
    )


@pytest.mark.parametrize(
    "case", ["width", "fps", "duration", "edl", "audio", "highlight", "missing_metadata"]
)
def test_reviewer_rejects_inconsistent_render_metadata(case):
    _, _, _, compiled = planned()
    result = rendered(compiled)
    if case == "width":
        result["metadata"]["width"] = 640
    elif case == "fps":
        result["metadata"]["avg_frame_rate"] = "24/1"
    elif case == "duration":
        result["metadata"]["duration_us"] += 100_000
    elif case == "edl":
        result["edit_decision_list"]["intervals"] = []
    elif case == "audio":
        result["metadata"]["has_audio"] = False
    elif case == "highlight":
        result["captions"]["emphasis_applied"] = [{"start_us": 0, "end_us": 1, "text": "invented"}]
    else:
        result.pop("metadata")
    with pytest.raises(MediaError) as error:
        ReviewerAgent().review_render(compiled, result, expected_audio=True)
    assert error.value.code == "AI_REVIEW_RENDER_REJECTED"


def test_rejected_worker_render_never_publishes_a_revision_or_plan(
    client, auth, project_id, mp4_header, application, settings, tmp_path, monkeypatch
):
    job, claim, data, artifact, clip_id, video_id = seeded(
        client, auth, project_id, mp4_header, application
    )
    service = application.state.jobs
    assert service.complete(
        UUID(job["id"]),
        claim.token,
        [artifact],
        {"duration_us": 30_000_000},
        publish=lambda session, row: publish_editorial(session, row, data),
    )
    before = client.get(f"/v1/clips/{clip_id}", headers=auth).json()
    response = client.post(
        f"/v1/clips/{clip_id}/ai-edits",
        headers=auth | {"Idempotency-Key": "reject-render"},
        json={"expected_revision": 1},
    )
    assert response.status_code == 202
    identifier = UUID(response.json()["id"])
    claimed = service.claim(identifier)
    with application.state.session_factory() as session:
        from backend.models import ProcessingJob

        configuration = session.get(ProcessingJob, identifier).configuration
    workspace = tmp_path / "rejected-render"
    workspace.mkdir()

    def invalid_render(self, source, destination, **kwargs):
        return {
            "metadata": {"width": 640},
            "captions": {"cue_count": 0},
            "edit_decision_list": {},
            "output_duration_us": 15_000_000,
        }

    monkeypatch.setattr(ClipRenderer, "render_clip", invalid_render)
    from backend.schemas.understanding import VisualContext
    from workers.ai_editor.visual_context import VisualContextBuilder, VisualSamples

    monkeypatch.setattr(
        VisualContextBuilder, "build", lambda *a, **kw: VisualSamples(VisualContext())
    )
    with pytest.raises(MediaError) as error:
        prepare_editorial(
            workspace / "synthetic.mp4",
            workspace,
            {"source_metadata": {"duration_us": 30_000_000, "has_audio": True}},
            configuration,
            {},
            settings,
            application.state.session_factory,
            video_id=UUID(video_id),
            storage=application.state.storage,
            update=lambda *args: None,
            cancelled=lambda: False,
            deadline=time.monotonic() + 60,
            job_id=identifier,
        )
    assert error.value.code == "AI_REVIEW_RENDER_REJECTED"
    assert not (workspace / "ai-edit-plan.json").exists()
    assert client.get(f"/v1/clips/{clip_id}", headers=auth).json() == before
    # This is the controlled failure path used by the worker; no candidate data is logged.
    service.fail(identifier, claimed.token, error.value.code)
    failed = client.get(f"/v1/jobs/{identifier}", headers=auth).json()
    assert failed["status"] == "FAILED" and failed["artifacts"] == []
    assert "versão anterior foi preservada" in failed["error"]["message"]
