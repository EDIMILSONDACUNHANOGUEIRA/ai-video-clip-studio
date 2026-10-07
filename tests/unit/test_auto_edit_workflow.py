"""Durable automatic editing admission; synthetic DB artifacts, no personal media."""

from copy import deepcopy
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from backend.core.errors import DomainError
from backend.models import (
    Clip,
    ClipCandidate,
    ClipRevision,
    JobEvent,
    OutboxEvent,
    ProcessingJob,
    Project,
    utcnow,
)
from backend.services.auto_edit import AutoEditCoordinator, auto_edit_view
from backend.services.deletion import DeletionService
from backend.services.editorial import publish_editorial


def seed_generation(
    client, auth, project_id, mp4_header, application, *, count=2, automatic=True, complete=True
):
    video = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        files={"file": ("synthetic.mp4", mp4_header, "video/mp4")},
        data={"authorized": "true"},
    ).json()
    body = {"video_id": video["id"], "pipeline": "clips", "max_clips": max(1, count)}
    if automatic:
        body["auto_edit_options"] = {"category": "educational"}
    response = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        headers=auth | {"Idempotency-Key": f"base-{video['id']}"},
        json=body,
    )
    assert response.status_code == 202
    parent = UUID(response.json()["id"])
    clip_ids, data, artifacts = [], {"analysis": {"candidates": []}}, []
    for index in range(count):
        clip_id, revision_id, artifact_id = uuid4(), uuid4(), uuid4()
        clip_ids.append(clip_id)
        document = {
            "start_us": index * 15_000_000,
            "end_us": (index + 1) * 15_000_000,
            "caption_style": "Bold",
            "font_size": 64,
            "caption_x": 0.5,
            "caption_y": 0.82,
            "max_words": 5,
            "crop_mode": "center",
            "zoom": 1,
            "crop_x": None,
            "crop_y": None,
            "volume": 1,
            "captions": None,
        }
        data["analysis"]["candidates"].append(
            {
                "id": str(uuid4()),
                "start_us": document["start_us"],
                "end_us": document["end_us"],
                "score": 70 + index,
                "coverage": 0.8,
                "selected": True,
                "clip_id": str(clip_id),
                "revision_id": str(revision_id),
                "artifact_id": str(artifact_id),
                "document": document,
            }
        )
        artifacts.append(
            {
                "id": str(artifact_id),
                "kind": f"CLIP_{index + 1}",
                "storage_key": f"test/{artifact_id}.mp4",
                "checksum": "a" * 64,
                "bytes": 100,
                "mime_type": "video/mp4",
            }
        )
    if not artifacts:
        artifacts = [
            {
                "kind": "ANALYSIS",
                "storage_key": f"test/{uuid4()}.json",
                "checksum": "b" * 64,
                "bytes": 100,
                "mime_type": "application/json",
            }
        ]
    if complete:
        claim = application.state.jobs.claim(parent)
        assert application.state.jobs.complete(
            parent,
            claim.token,
            artifacts,
            {"duration_us": max(15_000_000, count * 15_000_000)},
            publish=lambda s, j: publish_editorial(s, j, data),
        )
        application.state.jobs.acknowledge_cancel(parent, claim.token)
    return parent, clip_ids, video["id"], response.json()


def children(application, parent):
    with application.state.session_factory() as session:
        return [
            row
            for row in session.scalars(select(ProcessingJob).order_by(ProcessingJob.created_at))
            if row.configuration.get("auto_edit_parent_id") == str(parent)
        ]


def view(application, parent):
    with application.state.session_factory() as session:
        return auto_edit_view(session.get(ProcessingJob, parent))


def complete_edit(application, child):
    jobs, sessions = application.state.jobs, application.state.session_factory
    claim = jobs.claim(child.id)
    artifact_id, revision_id = uuid4(), uuid4()
    with sessions() as session:
        original = session.get(ClipRevision, UUID(child.configuration["revision_id"]))
        original_document = deepcopy(original.document)
    artifact = {
        "id": str(artifact_id),
        "kind": "CLIP_1",
        "storage_key": f"test/{artifact_id}.mp4",
        "checksum": "c" * 64,
        "bytes": 100,
        "mime_type": "video/mp4",
    }
    data = {
        "rerender": {
            "ai_new_revision": True,
            "clip_id": child.configuration["clip_id"],
            "revision_id": str(revision_id),
            "artifact_id": str(artifact_id),
            "document": original_document,
        }
    }
    assert jobs.complete(
        child.id, claim.token, [artifact], {}, publish=lambda s, j: publish_editorial(s, j, data)
    )
    jobs.acknowledge_cancel(child.id, claim.token)


def test_opt_in_only_preserves_legacy_contract_and_waits_for_base_commit(
    client, auth, project_id, mp4_header, application
):
    parent, _, _, response = seed_generation(
        client, auth, project_id, mp4_header, application, complete=False
    )
    assert response["auto_edit"]["status"] == "waiting_generation"
    assert application.state.auto_edits.tick() == 0 and children(application, parent) == []
    legacy, _, _, old_response = seed_generation(
        client, auth, project_id, mp4_header, application, automatic=False
    )
    assert "auto_edit" not in old_response and view(application, legacy) is None
    assert application.state.auto_edits.tick() == 0


@pytest.mark.parametrize(
    "change",
    [
        {"pipeline": "analysis", "auto_edit_options": {}},
        {"auto_edit_options": {"zoom": "true"}},
        {"auto_edit_options": {"ffmpeg_filter": "arbitrary"}},
        {"auto_edit_options": {"asset_path": "private.wav"}},
    ],
)
def test_strict_opt_in_rejects_other_pipelines_and_unsafe_controls(
    client, auth, project_id, mp4_header, application, change
):
    _, _, video, _ = seed_generation(
        client, auth, project_id, mp4_header, application, automatic=False, complete=False
    )
    result = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        headers=auth | {"Idempotency-Key": str(uuid4())},
        json={"video_id": video, "pipeline": "clips", "auto_edit_options": {}, **change},
    )
    assert result.status_code == 422


def test_sequential_children_restore_after_restart_and_preserve_base_exports(
    client, auth, project_id, mp4_header, application
):
    parent, clip_ids, _, _ = seed_generation(
        client, auth, project_id, mp4_header, application, count=3
    )
    base = {
        identifier: client.get(f"/v1/clips/{identifier}/revisions/1", headers=auth).json()
        for identifier in clip_ids
    }
    assert application.state.auto_edits.tick() == 1
    first = children(application, parent)[0]
    restarted = AutoEditCoordinator(
        application.state.session_factory, application.state.jobs, application.state.settings
    )
    assert restarted.tick() == 0 and len(children(application, parent)) == 1
    claim = application.state.jobs.claim(first.id)
    assert application.state.jobs.fail(
        first.id, claim.token, "AI_REVIEW_RENDER_REJECTED", retryable=False
    )
    application.state.jobs.acknowledge_cancel(first.id, claim.token)
    assert restarted.tick() == 1
    second = children(application, parent)[-1]
    complete_edit(application, second)
    assert restarted.tick() == 1
    third = children(application, parent)[-1]
    complete_edit(application, third)
    assert restarted.tick() == 0
    summary = view(application, parent)
    assert summary["status"] == "partial" and summary["total"] == 3
    assert summary["completed"] == 2 and summary["failed"] == 1 and summary["active_job_id"] is None
    assert restarted.tick() == 0 and len(children(application, parent)) == 3
    assert client.get(f"/v1/jobs/{parent}", headers=auth).json()["status"] == "COMPLETED"
    for identifier, original in base.items():
        assert client.get(f"/v1/clips/{identifier}/revisions/1", headers=auth).json() == original
    with application.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ClipRevision)) == 5
        assert {row.score for row in session.scalars(select(ClipCandidate))} == {70, 71, 72}


def test_quota_wait_is_recoverable_and_never_admits_more_than_one_child(
    client, auth, project_id, mp4_header, application
):
    parent, _, video, _ = seed_generation(client, auth, project_id, mp4_header, application)
    settings = application.state.settings
    settings.max_pending_jobs = 1
    blocker = application.state.jobs.create(
        UUID(project_id), UUID(video), settings.local_user_id, "quota-blocker"
    )
    assert application.state.auto_edits.tick() == 0
    assert view(application, parent)["status"] == "queued"
    assert view(application, parent)["wait_code"] == "JOB_QUOTA_EXCEEDED"
    assert children(application, parent) == []
    application.state.jobs.request_cancel(blocker.id, settings.local_user_id)
    assert application.state.auto_edits.tick() == 1
    assert "wait_code" not in view(application, parent)
    assert application.state.auto_edits.tick() == 0
    with application.state.session_factory() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(ProcessingJob)
                .where(ProcessingJob.status.not_in(("COMPLETED", "FAILED")))
            )
            == 1
        )


def test_child_retry_keeps_same_id_and_does_not_advance_to_next_clip(
    client, auth, project_id, mp4_header, application
):
    parent, _, _, _ = seed_generation(client, auth, project_id, mp4_header, application)
    assert application.state.auto_edits.tick() == 1
    child = children(application, parent)[0]
    claim = application.state.jobs.claim(child.id)
    assert application.state.jobs.fail(child.id, claim.token, "TEMPORARY_FAILURE", retryable=True)
    application.state.jobs.acknowledge_cancel(child.id, claim.token)
    assert application.state.auto_edits.tick() == 0
    assert (
        len(children(application, parent)) == 1 and view(application, parent)["status"] == "editing"
    )
    with application.state.session_factory.begin() as session:
        row = session.get(ProcessingJob, child.id)
        row.available_at = utcnow() - timedelta(seconds=1)
    retry = application.state.jobs.claim(child.id)
    assert retry and retry.attempt == 2 and retry.job_id == child.id


def test_crash_after_child_commit_recovers_idempotently_without_duplicate(
    client, auth, project_id, mp4_header, application, monkeypatch
):
    parent, _, _, _ = seed_generation(client, auth, project_id, mp4_header, application)
    create = application.state.jobs.create

    def committed_then_interrupted(*args, **kwargs):
        create(*args, **kwargs)
        raise RuntimeError("synthetic interruption after commit")

    monkeypatch.setattr(application.state.jobs, "create", committed_then_interrupted)
    with pytest.raises(RuntimeError, match="synthetic interruption"):
        application.state.auto_edits.tick()
    assert len(children(application, parent)) == 1
    assert view(application, parent)["active_job_id"] is None
    monkeypatch.setattr(application.state.jobs, "create", create)
    restarted = AutoEditCoordinator(
        application.state.session_factory, application.state.jobs, application.state.settings
    )
    assert restarted.tick() == 0
    assert view(application, parent)["active_job_id"] == str(children(application, parent)[0].id)
    with application.state.session_factory() as session:
        assert (
            len(
                list(
                    session.scalars(
                        select(OutboxEvent).where(
                            OutboxEvent.job_id == children(application, parent)[0].id
                        )
                    )
                )
            )
            == 1
        )


@pytest.mark.parametrize("race", ["cancel", "deletion", "manual"])
def test_precondition_fences_races_before_child_admission(
    client, auth, project_id, mp4_header, application, race
):
    parent, clip_ids, _, _ = seed_generation(client, auth, project_id, mp4_header, application)
    coordinator = application.state.auto_edits
    specification = coordinator._prepare(parent)
    if race == "cancel":
        coordinator.cancel(parent, application.state.settings.local_user_id)
    elif race == "deletion":
        with application.state.session_factory.begin() as session:
            project = session.get(Project, UUID(project_id))
            project.config = {"deletion_pending": str(uuid4())}
    else:
        with application.state.session_factory.begin() as session:
            clip = session.get(Clip, UUID(specification["clip_id"]))
            clip.current_revision = 2
            revision = session.get(
                ClipRevision, UUID(specification["configuration"]["revision_id"])
            )
            session.add(
                ClipRevision(clip_id=clip.id, revision=2, document=deepcopy(revision.document))
            )
    with pytest.raises(DomainError):
        coordinator._admit(specification)
    assert children(application, parent) == []
    assert client.get(f"/v1/jobs/{parent}", headers=auth).json()["status"] == "COMPLETED"
    assert all(
        client.get(f"/v1/clips/{identifier}/revisions/1", headers=auth).status_code == 200
        for identifier in clip_ids
    )


def test_owned_cancel_stops_future_edits_and_waits_for_running_worker_ack(
    client, auth, project_id, mp4_header, application
):
    parent, clip_ids, _, _ = seed_generation(client, auth, project_id, mp4_header, application)
    assert application.state.auto_edits.tick() == 1
    child = children(application, parent)[0]
    claim = application.state.jobs.claim(child.id)
    endpoint = f"/v1/jobs/{parent}/auto-edit/cancel"
    assert client.post(endpoint).status_code == 401
    with pytest.raises(DomainError, match="NOT_FOUND"):
        application.state.auto_edits.cancel(parent, uuid4())
    result = client.post(endpoint, headers=auth)
    assert result.status_code == 200
    assert result.json()["auto_edit"]["status"] == "cancelled"
    assert result.json()["requested"] == 1 and result.json()["requires_worker_ack"] is True
    assert application.state.auto_edits.tick() == 0
    application.state.jobs.acknowledge_cancel(child.id, claim.token)
    cancelled = application.state.jobs.get(child.id, application.state.settings.local_user_id)
    assert cancelled.status == "FAILED" and cancelled.error_code == "CANCELLED_BY_USER"
    assert client.post(endpoint, headers=auth).json()["requested"] == 0
    assert len(children(application, parent)) == 1
    assert all(
        client.get(f"/v1/clips/{identifier}", headers=auth).json()["revision"] == 1
        for identifier in clip_ids
    )


def test_completed_base_is_active_for_deletion_until_flow_is_cancelled(
    client, auth, project_id, mp4_header, application
):
    parent, _, _, _ = seed_generation(client, auth, project_id, mp4_header, application)
    service = DeletionService(
        application.state.session_factory, application.state.storage, application.state.jobs
    )
    with application.state.session_factory() as session:
        graph = service._graph(session, UUID(project_id), UUID(project_id), "project")
        assert parent in {row.id for row in graph["active"]}
    application.state.jobs.request_cancel(parent, application.state.settings.local_user_id)
    assert view(application, parent)["status"] == "cancelled"
    assert application.state.auto_edits.tick() == 0
    with application.state.session_factory() as session:
        assert (
            service._graph(session, UUID(project_id), UUID(project_id), "project")["active"] == []
        )


def test_no_eligible_clips_and_generation_failure_terminalize_without_children(
    client, auth, project_id, mp4_header, application
):
    empty, _, _, _ = seed_generation(client, auth, project_id, mp4_header, application, count=0)
    assert application.state.auto_edits.tick() == 0
    assert (
        view(application, empty)["status"] == "completed" and view(application, empty)["total"] == 0
    )
    failed, _, _, _ = seed_generation(
        client, auth, project_id, mp4_header, application, complete=False
    )
    claim = application.state.jobs.claim(failed)
    assert application.state.jobs.fail(failed, claim.token, "SOURCE_INTEGRITY", retryable=False)
    application.state.jobs.acknowledge_cancel(failed, claim.token)
    assert application.state.auto_edits.tick() == 0
    assert view(application, failed)["status"] == "failed"
    assert children(application, empty) == [] and children(application, failed) == []


def test_workflow_updates_emit_post_commit_resource_invalidation(
    client, auth, project_id, mp4_header, application
):
    from backend.services.realtime import attach_notifications

    parent, _, _, _ = seed_generation(client, auth, project_id, mp4_header, application)
    notifications = []
    attach_notifications(
        application.state.session_factory,
        lambda project, resources: notifications.append((project, resources)),
    )
    assert application.state.auto_edits.tick() == 1
    assert any(
        project == project_id and "jobs" in resources for project, resources in notifications
    )
    with application.state.session_factory() as session:
        assert session.scalar(
            select(JobEvent.id).where(
                JobEvent.job_id == parent, JobEvent.kind == "AUTO_EDIT_UPDATED"
            )
        )
    notifications.clear()
    application.state.auto_edits.cancel(parent, application.state.settings.local_user_id)
    assert any(
        project == project_id and "jobs" in resources for project, resources in notifications
    )


def test_manual_revision_before_first_tick_is_preserved_and_not_edited(
    client, auth, project_id, mp4_header, application
):
    parent, _, _, _ = seed_generation(client, auth, project_id, mp4_header, application, count=1)
    with application.state.session_factory.begin() as session:
        clip = session.scalar(select(Clip).where(Clip.job_id == parent))
        old = session.scalar(select(ClipRevision).where(ClipRevision.clip_id == clip.id))
        clip.current_revision = 2
        session.add(ClipRevision(clip_id=clip.id, revision=2, document=deepcopy(old.document)))
    assert application.state.auto_edits.tick() == 0
    assert view(application, parent)["status"] == "failed"
    assert view(application, parent)["items"][0]["error_code"] == "REVISION_CONFLICT"
    assert children(application, parent) == []


def test_cancellation_rolls_back_parent_and_child_requests_together(
    client, auth, project_id, mp4_header, application, monkeypatch
):
    parent, _, _, _ = seed_generation(client, auth, project_id, mp4_header, application)
    assert application.state.auto_edits.tick() == 1
    child = children(application, parent)[0]
    actual = application.state.jobs.request_cancel_locked

    def interrupted(session, job):
        actual(session, job)
        raise RuntimeError("synthetic interruption before cancellation commit")

    monkeypatch.setattr(application.state.jobs, "request_cancel_locked", interrupted)
    with pytest.raises(RuntimeError, match="synthetic interruption"):
        application.state.auto_edits.cancel(parent, application.state.settings.local_user_id)
    assert view(application, parent)["status"] == "editing"
    unchanged = application.state.jobs.get(child.id, application.state.settings.local_user_id)
    assert unchanged.status == "PENDING" and not unchanged.configuration.get("cancel_requested")
    monkeypatch.setattr(application.state.jobs, "request_cancel_locked", actual)
    result = application.state.auto_edits.cancel(parent, application.state.settings.local_user_id)
    assert result["auto_edit"]["status"] == "cancelled" and result["requested"] == 1
    assert (
        application.state.jobs.get(child.id, application.state.settings.local_user_id).error_code
        == "CANCELLED_BY_USER"
    )


def test_terminal_child_tokens_are_still_cancelled_and_require_worker_ack(
    client, auth, project_id, mp4_header, application
):
    parent, _, _, _ = seed_generation(client, auth, project_id, mp4_header, application)
    assert application.state.auto_edits.tick() == 1
    child = children(application, parent)[0]
    claim = application.state.jobs.claim(child.id)
    assert application.state.jobs.fail(
        child.id, claim.token, "AI_REVIEW_RENDER_REJECTED", retryable=False
    )
    result = application.state.auto_edits.cancel(parent, application.state.settings.local_user_id)
    assert result["requested"] == 1 and result["requires_worker_ack"] is True
    cancelled = application.state.jobs.get(child.id, application.state.settings.local_user_id)
    assert cancelled.configuration["cancel_requested"] is True
    assert cancelled.configuration["cancel_acknowledged"] is False
    application.state.jobs.acknowledge_cancel(child.id, claim.token)
    assert (
        application.state.auto_edits.cancel(parent, application.state.settings.local_user_id)[
            "requires_worker_ack"
        ]
        is False
    )


def test_cancel_auto_edit_before_generation_keeps_the_base_job_processable(
    client, auth, project_id, mp4_header, application
):
    parent, _, _, _ = seed_generation(
        client, auth, project_id, mp4_header, application, complete=False
    )
    result = application.state.auto_edits.cancel(parent, application.state.settings.local_user_id)
    assert result["auto_edit"]["status"] == "cancelled" and result["requested"] == 0
    base = application.state.jobs.get(parent, application.state.settings.local_user_id)
    assert base.status == "PENDING" and not base.configuration.get("cancel_requested")
    assert application.state.jobs.claim(parent) is not None


def test_deletion_cancel_catches_child_admitted_after_its_graph_snapshot(
    client, auth, project_id, mp4_header, application, monkeypatch
):
    parent, clip_ids, _, _ = seed_generation(client, auth, project_id, mp4_header, application)
    owner = application.state.settings.local_user_id
    deletion = DeletionService(
        application.state.session_factory, application.state.storage, application.state.jobs
    )
    preview = deletion.preview(owner, UUID(project_id), "project")
    actual = application.state.jobs.request_cancel
    admitted = False

    def cancel_after_late_admission(identifier, user):
        nonlocal admitted
        if identifier == parent and not admitted:
            admitted = True
            assert application.state.auto_edits.tick() == 1
        actual(identifier, user)

    monkeypatch.setattr(application.state.jobs, "request_cancel", cancel_after_late_admission)
    result = deletion.cancel_jobs(owner, UUID(preview["id"]))
    assert result["requested"] == 1 and admitted
    assert view(application, parent)["status"] == "cancelled"
    late = children(application, parent)
    assert len(late) == 1 and late[0].error_code == "CANCELLED_BY_USER"
    assert late[0].configuration["cancel_requested"] is True
    assert application.state.auto_edits.tick() == 0
    assert all(
        client.get(f"/v1/clips/{identifier}", headers=auth).json()["revision"] == 1
        for identifier in clip_ids
    )


def test_cancel_after_child_publication_only_acknowledges_remaining_tokens(
    client, auth, project_id, mp4_header, application
):
    parent, _, _, _ = seed_generation(client, auth, project_id, mp4_header, application, count=1)
    assert application.state.auto_edits.tick() == 1
    child = children(application, parent)[0]
    jobs, sessions = application.state.jobs, application.state.session_factory
    claim = jobs.claim(child.id)
    with sessions() as session:
        old = session.get(ClipRevision, UUID(child.configuration["revision_id"]))
        document = deepcopy(old.document)
    artifact_id, revision_id = uuid4(), uuid4()
    artifact = {
        "id": str(artifact_id),
        "kind": "CLIP_1",
        "storage_key": f"test/{artifact_id}.mp4",
        "checksum": "f" * 64,
        "bytes": 100,
        "mime_type": "video/mp4",
    }
    data = {
        "rerender": {
            "ai_new_revision": True,
            "clip_id": child.configuration["clip_id"],
            "revision_id": str(revision_id),
            "artifact_id": str(artifact_id),
            "document": document,
        }
    }
    assert jobs.complete(
        child.id, claim.token, [artifact], {}, publish=lambda s, j: publish_editorial(s, j, data)
    )
    # Simulate the real window between complete() commit and worker finally/ACK.
    result = application.state.auto_edits.cancel(parent, application.state.settings.local_user_id)
    assert result["requires_worker_ack"] is True
    jobs.acknowledge_cancel(child.id, claim.token)
    current = jobs.get(child.id, application.state.settings.local_user_id)
    assert current.status == "COMPLETED" and current.error_code is None
    assert current.configuration["cancel_acknowledged"] is True
    exported = client.get(f"/v1/clips/{child.configuration['clip_id']}", headers=auth).json()
    assert exported["revision"] == 2 and len(exported["artifacts"]) == 1
    assert exported["artifacts"][0]["id"] == str(artifact_id)
    assert (
        application.state.auto_edits.cancel(parent, application.state.settings.local_user_id)[
            "requires_worker_ack"
        ]
        is False
    )
