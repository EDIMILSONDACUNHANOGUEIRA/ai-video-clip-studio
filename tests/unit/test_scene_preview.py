"""Scene re-edit merging, preview/variant admission; fictitious evidence only."""

import json
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from test_editor_controls_api import DOCUMENT, seeded_clip
from test_smart_editing import emphatic_segments, evidence

from backend.models import Clip, ClipRevision, MediaArtifact, ProcessingJob
from backend.schemas.editing import EditingOptions
from workers.ai_editor import AIEditingDirector, DirectorAgent
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.scene_edit import merge_scene


def base_and_context():
    context = evidence(emphatic_segments(6, gap=9_000_000), loud=[(0, 60_000_000)])
    options = EditingOptions(category="educational")
    return context, options, AIEditingDirector().plan(context, options)


def inside(decision, start, end):
    return decision.start_us < end and decision.end_us > start


def test_more_dynamic_changes_only_the_selected_scene():
    context, options, base = base_and_context()
    scene = (18_000_000, 30_000_000)
    fresh = AIEditingDirector().plan(
        context, EditingOptions(category="educational", intensity="dynamic", smart_zoom=True)
    )
    plan, compile_options, report = merge_scene(
        base, fresh, context, start_us=scene[0], end_us=scene[1], intent="more_dynamic",
        options=options,
    )
    outside_before = [d for d in base.timeline if not inside(d, *scene)]
    outside_after = [d for d in plan.timeline if not inside(d, *scene)]
    assert outside_after == outside_before
    assert plan.profile == base.profile and report["outside_preserved"] == len(outside_before)
    assert all(d.action.scale <= base.profile.max_zoom_scale
               for d in plan.timeline if d.action.type == "zoom")
    compiled = compile_edit(plan, context, compile_options)
    assert compiled.edl["output_duration_us"] == context.end_us - context.start_us
    assert report["partial_render"] is False


def test_remove_effects_clears_scene_and_keeps_global_caption():
    context, options, base = base_and_context()
    scene = (0, 10_000_000)
    assert any(inside(d, *scene) and d.action.type == "zoom" for d in base.timeline)
    plan, compile_options, report = merge_scene(
        base, base, context, start_us=scene[0], end_us=scene[1], intent="remove_effects",
        options=options,
    )
    assert not any(inside(d, *scene) and d.action.type != "caption" for d in plan.timeline)
    assert any(d.action.type == "caption" for d in plan.timeline)
    assert report["removed_in_scene"] >= 1
    compile_edit(plan, context, compile_options)


def test_scene_edit_without_base_plan_only_adds_inside_scene():
    context, _, fresh = base_and_context()
    plan, _, report = merge_scene(
        None, fresh, context, start_us=18_000_000, end_us=30_000_000, intent="more_dynamic",
        options=EditingOptions(category="educational"),
    )
    assert all(d.action.type == "caption" or inside(d, 18_000_000, 30_000_000)
               for d in plan.timeline)
    assert report["base_plan"] is False


def test_prepare_ai_edit_scene_edit_replays_base_plan_outside_scene(monkeypatch, tmp_path):
    import workers.tasks.ai_editing as task

    context, options, base = base_and_context()
    plan_id, clip_id = uuid4(), str(UUID(int=31))
    plan_path = tmp_path / "base-plan.json"
    plan_path.write_text(json.dumps({"options": options.model_dump(mode="json"),
                                     "proposal": base.model_dump(mode="json")}))
    artifact = SimpleNamespace(id=plan_id, project_id=UUID(int=30), kind="AI_EDIT_PLAN",
                               metadata_json={"clip_id": clip_id}, storage_key="k", checksum="c")
    monkeypatch.setattr(task, "build_editing_context", lambda *a, **k: context)
    monkeypatch.setattr(task.DirectorAgent, "from_settings", lambda _: DirectorAgent())
    monkeypatch.setattr(task, "ProjectSoundLibrary", lambda *args: None)

    @contextmanager
    def sessions():
        yield SimpleNamespace(scalars=lambda _: [],
                              get=lambda _m, i: artifact if i == plan_id else None)

    document = {**DOCUMENT, "start_us": 0, "end_us": 60_000_000, "crop_mode": "fit",
                "__ai_edit": {"plan_artifact_id": str(plan_id), "category": "educational",
                              "intensity": "professional"}}
    target = {"clip_id": clip_id, "revision_id": str(UUID(int=32)), "document": document}
    compiled, report, _, new = task.prepare_ai_edit(
        target, {"segments": []}, None,
        configuration={"ai_edit_options": EditingOptions().model_dump(mode="json"),
                       "ai_edit_controls": {},
                       "scene_edit": {"start_us": 0, "end_us": 10_000_000,
                                      "intent": "remove_effects"}},
        settings=SimpleNamespace(ai_editor_enabled=True, analysis_timeout_seconds=120,
                                 sfx_library_root="x", cut_safe_margin_ms=120),
        sessions=sessions, duration=60_000_000, video_id=context.video_id,
        original_job_id=UUID(int=33), job_id=UUID(int=34), project_id=UUID(int=30),
        workspace=tmp_path, verified_path=lambda *_: plan_path, remaining=lambda s: s,
        cancelled=lambda: False, audio_origin_us=0,
    )
    scene = report["specialized_agents"]["scene_edit"]
    assert new and scene["intent"] == "remove_effects" and scene["removed_in_scene"] >= 1
    assert target["document"]["crop_mode"] == "fit"  # whole-clip settings untouched
    assert report["options"] == options.model_dump(mode="json")
    timeline = report["proposal"]["timeline"]
    assert not any(d["start_us"] < 10_000_000 and d["action"]["type"] == "zoom" for d in timeline)


def ai_revision(application, clip_id):
    with application.state.session_factory.begin() as session:
        clip = session.get(Clip, UUID(clip_id))
        clip.current_revision = 2
        session.add(ClipRevision(clip_id=clip.id, revision=2, document={
            **DOCUMENT, "__ai_edit": {"plan_artifact_id": str(uuid4()), "category": "podcast",
                                      "intensity": "professional"}}))


def test_scene_edit_api_admission(client, auth, application, project_id):
    clip_id = seeded_clip(application, project_id)
    url, headers = f"/v1/clips/{clip_id}/scene-edits", auth | {"Idempotency-Key": "scene-1"}
    body = {"expected_revision": 1, "start_us": 1_000_000, "end_us": 4_000_000,
            "intent": "remove_effects"}
    assert client.post(url, json=body, headers=headers).status_code == 409
    outside = {**body, "intent": "more_dynamic", "end_us": 16_000_000}
    assert client.post(url, json=outside, headers=headers).status_code == 422
    ai_revision(application, clip_id)
    accepted = client.post(url, json={**body, "expected_revision": 2}, headers=headers)
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["scope"] == "preview" and accepted.json()["partial_render"] is False
    with application.state.session_factory() as session:
        job = session.get(ProcessingJob, UUID(accepted.json()["id"]))
        assert job.configuration["scene_edit"]["intent"] == "remove_effects"
        assert job.configuration["preview"]["width"] == 540
    final = client.post(url, json={**body, "expected_revision": 1, "preview": False},
                        headers=auth | {"Idempotency-Key": "scene-2"})
    assert final.status_code == 409  # stale revision cannot publish


def test_preview_and_variant_admission_and_listing(client, auth, application, project_id):
    clip_id = seeded_clip(application, project_id)
    response = client.post(f"/v1/clips/{clip_id}/previews", json={"width": 360},
                           headers=auth | {"Idempotency-Key": "preview-1"})
    assert response.status_code == 202 and response.json()["scope"] == "preview"
    body = {"expected_revision": 1, "variants": [
        {"label": "Profissional", "options": {"intensity": "professional"}},
        {"label": "Dinâmica", "options": {"intensity": "dynamic", "smart_zoom": True}},
    ]}
    variants = client.post(f"/v1/clips/{clip_id}/variants", json=body,
                           headers=auth | {"Idempotency-Key": "variants-1"})
    assert variants.status_code == 202, variants.text
    jobs = variants.json()["jobs"]
    assert len({j["id"] for j in jobs}) == 2 and variants.json()["source_video_duplicated"] is False
    with application.state.session_factory.begin() as session:
        configs = [session.get(ProcessingJob, UUID(j["id"])).configuration for j in jobs]
        assert [c["preview"]["label"] for c in configs] == ["Profissional", "Dinâmica"]
        assert configs[1]["ai_edit_options"]["smart_zoom"] is True
        job = session.get(ProcessingJob, UUID(jobs[0]["id"]))
        revision = session.scalar(
            __import__("sqlalchemy").select(ClipRevision).where(ClipRevision.clip_id == UUID(clip_id))
        )
        session.add(MediaArtifact(
            job_id=job.id, project_id=job.project_id, kind="PREVIEW_1",
            storage_key=f"artifacts/{uuid4().hex}.mp4", checksum="a" * 64, bytes=10,
            mime_type="video/mp4", metadata_json={
                "clip_id": clip_id, "base_revision_id": str(revision.id), "label": "Profissional",
                "summary": {"zooms": 2}, "preview": {"width": 540, "height": 960}},
        ))
    listed = client.get(f"/v1/clips/{clip_id}/previews", headers=auth).json()["previews"]
    assert listed[0]["label"] == "Profissional" and listed[0]["base_revision"] == 1
    assert listed[0]["summary"] == {"zooms": 2}
    stale = {**body, "expected_revision": 2}
    assert client.post(f"/v1/clips/{clip_id}/variants", json=stale,
                       headers=auth | {"Idempotency-Key": "variants-2"}).status_code == 404


@pytest.mark.parametrize("width", [270, 1080])
def test_preview_width_is_bounded(client, auth, application, project_id, width):
    clip_id = seeded_clip(application, project_id)
    assert client.post(f"/v1/clips/{clip_id}/previews", json={"width": width},
                       headers=auth | {"Idempotency-Key": f"p-{width}"}).status_code == 422
