from uuid import UUID, uuid4

import pytest
from test_ai_edit_api import ready

from backend.models import Clip, Video
from backend.services.deletion import DeletionService


def video_id_for(application, clip_id):
    with application.state.session_factory() as session:
        return session.get(Clip, UUID(str(clip_id))).video_id


def preview(client, auth, target, scope="projects"):
    response = client.post(f"/v1/{scope}/{target}/deletion-preview", headers=auth)
    assert response.status_code == 200, response.json()
    return response.json()


def execute(client, auth, plan):
    return client.post(
        f"/v1/deletions/{plan['id']}/execute", headers=auth, json={"confirmed": True}
    )


def test_project_deletion_removes_owned_graph_only_and_retries_idempotently(
    client, auth, project_id, mp4_header, application
):
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    other = client.post(
        "/v1/projects", headers=auth, json={"title": "Other fictitious project"}
    ).json()["id"]
    with application.state.session_factory() as session:
        video = session.get(Video, video_id_for(application, clip_id))
        original = application.state.storage.resolve(video.storage_key)
    plan = preview(client, auth, project_id)
    assert plan["counts"]["clips"] == 1 and plan["files"] >= 1
    assert "storage_key" not in str(plan) and "checksum" not in str(plan)
    denied = client.post(
        f"/v1/deletions/{plan['id']}/execute", headers=auth, json={"confirmed": False}
    )
    assert denied.status_code == 422 and original.exists()
    result = execute(client, auth, plan)
    assert result.status_code == 200, result.json()
    assert result.json()["status"] == "DONE" and not original.exists()
    assert execute(client, auth, plan).json()["status"] == "DONE"
    assert client.get(f"/v1/projects/{project_id}", headers=auth).status_code == 404
    assert client.get(f"/v1/projects/{other}", headers=auth).status_code == 200
    assert client.get(f"/v1/clips/{clip_id}", headers=auth).status_code == 404


def test_changed_file_or_graph_aborts_before_removal(
    client, auth, project_id, mp4_header, application
):
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    plan = preview(client, auth, project_id)
    with application.state.session_factory() as session:
        key = session.get(Video, video_id_for(application, clip_id)).storage_key
    path = application.state.storage.resolve(key)
    path.write_bytes(path.read_bytes() + b"changed")
    assert execute(client, auth, plan).status_code == 409
    assert (
        path.exists() and client.get(f"/v1/projects/{project_id}", headers=auth).status_code == 200
    )


def test_video_deletion_preserves_project_music_and_other_video(
    client, auth, project_id, mp4_header, application
):
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    other = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        data={"authorized": "true"},
        files={"file": ("fictitious.mp4", mp4_header, "video/mp4")},
    ).json()["id"]
    plan = preview(client, auth, video_id_for(application, clip_id), "videos")
    result = execute(client, auth, plan)
    assert result.status_code == 200, result.json()
    assert client.get(f"/v1/projects/{project_id}", headers=auth).status_code == 200
    assert [
        v["id"] for v in client.get(f"/v1/projects/{project_id}/videos", headers=auth).json()
    ] == [other]


def test_running_job_requires_worker_ack_before_delete(
    client, auth, project_id, mp4_header, application
):
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    row = application.state.jobs.create(
        UUID(project_id),
        video_id_for(application, clip_id),
        application.state.settings.local_user_id,
        "cancel-fixture",
    )
    claim = application.state.jobs.claim(row.id)
    assert claim
    plan = preview(client, auth, project_id)
    assert plan["active_jobs"] == 1 and execute(client, auth, plan).status_code == 409
    cancel = client.post(
        f"/v1/deletions/{plan['id']}/cancel-jobs", headers=auth, json={"confirmed": True}
    )
    assert cancel.status_code == 200
    assert not application.state.jobs.heartbeat(row.id, claim.token)
    assert not application.state.jobs.complete(row.id, claim.token, [], {})
    assert preview(client, auth, project_id)["active_jobs"] == 1
    application.state.jobs.acknowledge_cancel(row.id, claim.token)
    final = preview(client, auth, project_id)
    assert final["active_jobs"] == 0 and execute(client, auth, final).status_code == 200


def test_owner_and_path_controls_and_pending_upload(
    client, auth, project_id, mp4_header, application
):
    video = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        data={"authorized": "true"},
        files={"file": ("fictitious.mp4", mp4_header, "video/mp4")},
    ).json()
    with application.state.session_factory.begin() as session:
        session.get(Video, UUID(video["id"])).media_metadata = {"upload_complete": False}
    plan = preview(client, auth, project_id)
    assert plan["uploads_in_progress"] == 1 and execute(client, auth, plan).status_code == 409
    assert (
        client.post(
            f"/v1/deletions/{plan['id']}/execute",
            headers=auth,
            json={"confirmed": True, "path": "../private"},
        ).status_code
        == 422
    )
    assert (
        client.post(f"/v1/deletions/{plan['id']}/execute", json={"confirmed": True}).status_code
        == 401
    )
    assert client.post(f"/v1/projects/{uuid4()}/deletion-preview", headers=auth).status_code == 404


def test_shared_storage_object_is_preserved(client, auth, project_id, mp4_header, application):
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    other = client.post("/v1/projects", headers=auth, json={"title": "Shared fixture"}).json()["id"]
    second = client.post(
        f"/v1/projects/{other}/videos",
        headers=auth,
        data={"authorized": "true"},
        files={"file": ("fictitious.mp4", mp4_header, "video/mp4")},
    ).json()["id"]
    with application.state.session_factory.begin() as session:
        source = session.get(Video, video_id_for(application, clip_id))
        original = application.state.storage.resolve(source.storage_key)
        from backend.models import MediaArtifact

        other_artifact = (
            session.query(MediaArtifact)
            .filter(MediaArtifact.project_id == UUID(project_id))
            .first()
        )
        second_source = session.get(Video, UUID(second))
        original = application.state.storage.resolve(second_source.storage_key)
        other_artifact.storage_key = second_source.storage_key
    plan = preview(client, auth, project_id)
    assert plan["shared_files_preserved"] == 1
    assert execute(client, auth, plan).status_code == 200
    assert original.exists()


def test_interrupted_delete_resumes_confirmed_manifest(
    client, auth, project_id, mp4_header, application, monkeypatch
):
    from pathlib import Path

    from backend.models import DeletionOperation

    ready(client, auth, project_id, mp4_header, application)
    from backend.models import JobStep

    with application.state.session_factory() as session:
        step = session.query(JobStep).first()
        for name in ("a.tmp", "b.tmp"):
            path = application.state.storage.resolve(step.workspace_keys[0]) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fictitious retry")
    plan = preview(client, auth, project_id)
    service = DeletionService(
        application.state.session_factory, application.state.storage, application.state.jobs
    )
    original, calls = Path.unlink, []

    def fail_after_first(path, *args, **kwargs):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("fictitious interruption")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_after_first)
    with pytest.raises(OSError):
        service.execute(application.state.settings.local_user_id, UUID(plan["id"]))
    with application.state.session_factory() as session:
        assert session.get(DeletionOperation, UUID(plan["id"])).status == "RUNNING"
    assert preview(client, auth, project_id)["id"] == plan["id"]
    monkeypatch.setattr(Path, "unlink", original)
    assert execute(client, auth, plan).json()["status"] == "DONE"


def test_only_owned_attempt_temporaries_are_deleted(
    client, auth, project_id, mp4_header, application
):
    ready(client, auth, project_id, mp4_header, application)
    from backend.models import JobStep

    with application.state.session_factory() as session:
        step = session.query(JobStep).first()
        owned = application.state.storage.resolve(step.workspace_keys[0]) / "fictitious.tmp"
    unowned = application.state.storage.resolve(f"attempts/{uuid4().hex}/workspace/fictitious.tmp")
    for path in (owned, unowned):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"owned fixture")
    plan = preview(client, auth, project_id)
    assert plan["categories"]["temporary"] == len(b"owned fixture")
    assert execute(client, auth, plan).status_code == 200
    assert not owned.exists() and unowned.exists()


def test_old_attempt_must_stop_even_after_replacement_completed(
    client, auth, project_id, mp4_header, application
):
    from datetime import timedelta

    from backend.models import JobStep, utcnow

    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    service = application.state.jobs
    row = service.create(
        UUID(project_id),
        video_id_for(application, clip_id),
        application.state.settings.local_user_id,
        "stale-fixture",
    )
    old = service.claim(row.id)
    with application.state.session_factory.begin() as session:
        step = session.query(JobStep).filter(JobStep.job_id == row.id).one()
        step.lease_expires_at = utcnow() - timedelta(seconds=1)
    service.reconcile_expired()
    from backend.models import ProcessingJob

    with application.state.session_factory.begin() as session:
        session.get(ProcessingJob, row.id).available_at = utcnow() - timedelta(seconds=1)
    replacement = service.claim(row.id)
    import hashlib

    content = b"fictitious completed output"
    key = f"artifacts/{uuid4().hex}.json"
    path = application.state.storage.resolve(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    assert replacement and service.complete(
        row.id,
        replacement.token,
        [
            {
                "kind": "FIXTURE",
                "storage_key": key,
                "checksum": hashlib.sha256(content).hexdigest(),
                "bytes": len(content),
                "mime_type": "application/json",
            }
        ],
        {},
        update_video=False,
    )
    service.acknowledge_cancel(row.id, replacement.token)
    assert preview(client, auth, project_id)["active_jobs"] == 1
    service.request_cancel(row.id, application.state.settings.local_user_id)
    assert preview(client, auth, project_id)["active_jobs"] == 1
    service.acknowledge_cancel(row.id, old.token)
    final = preview(client, auth, project_id)
    assert final["active_jobs"] == 0 and execute(client, auth, final).status_code == 200
