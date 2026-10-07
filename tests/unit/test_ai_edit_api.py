"""Async admission, immutable publication and optimistic conflict fencing."""

from uuid import UUID, uuid4

import pytest
from test_editorial import seeded

from backend.core.errors import DomainError
from backend.services.editorial import publish_editorial


def ready(client, auth, project_id, mp4_header, application):
    job, claim, data, artifact, clip_id, _ = seeded(
        client, auth, project_id, mp4_header, application
    )
    assert application.state.jobs.complete(
        UUID(job["id"]),
        claim.token,
        [artifact],
        {"duration_us": 30_000_000},
        publish=lambda s, j: publish_editorial(s, j, data),
    )
    application.state.jobs.acknowledge_cancel(UUID(job["id"]), claim.token)
    return clip_id, client.get(f"/v1/clips/{clip_id}", headers=auth).json()


def test_admission_is_authenticated_idempotent_and_does_not_create_revision(
    client, auth, project_id, mp4_header, application
):
    clip_id, before = ready(client, auth, project_id, mp4_header, application)
    url, body = (
        f"/v1/clips/{clip_id}/ai-edits",
        {"expected_revision": 1, "options": {"category": "educational"}},
    )
    headers = auth | {"Idempotency-Key": "ai-fixture"}
    assert client.post(url, json=body).status_code == 401
    assert (
        client.post(f"/v1/clips/{uuid4()}/ai-edits", headers=headers, json=body).status_code == 404
    )
    queued = client.post(url, headers=headers, json=body)
    assert queued.status_code == 202 and queued.json()["status"] == "PENDING"
    assert client.post(url, headers=headers, json=body).json() == queued.json()
    assert client.get(f"/v1/clips/{clip_id}", headers=auth).json() == before
    assert (
        client.post(
            url, headers=headers, json={"expected_revision": 1, "options": {"zoom": False}}
        ).status_code
        == 409
    )
    application.state.settings.ai_editor_enabled = False
    assert (
        client.post(url, headers=auth | {"Idempotency-Key": "disabled"}, json=body).status_code
        == 409
    )


@pytest.mark.parametrize(
    "body",
    [
        {"expected_revision": 0},
        {"expected_revision": 1, "options": {"zoom": "true"}},
        {"expected_revision": 1, "options": {"ffmpeg_filter": "arbitrary"}},
        {"expected_revision": 1, "options": {"asset_path": "C:/private.wav"}},
    ],
)
def test_endpoint_refuses_raw_commands_paths_and_invalid_controls(
    client, auth, project_id, mp4_header, application, body
):
    clip_id, before = ready(client, auth, project_id, mp4_header, application)
    assert (
        client.post(
            f"/v1/clips/{clip_id}/ai-edits",
            headers=auth | {"Idempotency-Key": "invalid-ai"},
            json=body,
        ).status_code
        == 422
    )
    assert client.get(f"/v1/clips/{clip_id}", headers=auth).json() == before


@pytest.mark.parametrize("conflict", [False, True])
def test_atomic_publication_preserves_old_revision_and_replays_idempotency(
    client, auth, project_id, mp4_header, application, conflict
):
    clip_id, before = ready(client, auth, project_id, mp4_header, application)
    url, body, headers = (
        f"/v1/clips/{clip_id}/ai-edits",
        {"expected_revision": 1},
        auth | {"Idempotency-Key": "publish-ai"},
    )
    job_id = UUID(client.post(url, headers=headers, json=body).json()["id"])
    claim = application.state.jobs.claim(job_id)
    revision_id, artifact_id = uuid4(), uuid4()
    data = {
        "rerender": {
            "ai_new_revision": True,
            "clip_id": str(clip_id),
            "revision_id": str(revision_id),
            "artifact_id": str(artifact_id),
            "document": before["document"] | {"__ai_edit": {"category": "educational"}},
        }
    }
    artifact = {
        "id": str(artifact_id),
        "kind": "CLIP_1",
        "storage_key": f"test/{artifact_id}.mp4",
        "checksum": "b" * 64,
        "bytes": 100,
        "mime_type": "video/mp4",
    }
    if conflict:
        assert (
            client.patch(
                f"/v1/clips/{clip_id}",
                headers=auth,
                json=before["document"] | {"expected_revision": 1},
            ).status_code
            == 200
        )
        with pytest.raises(DomainError, match="REVISION_CONFLICT"):
            application.state.jobs.complete(
                job_id,
                claim.token,
                [artifact],
                {},
                publish=lambda s, j: publish_editorial(s, j, data),
            )
        current = client.get(f"/v1/clips/{clip_id}", headers=auth).json()
        assert current["revision"] == 2 and current["artifacts"] == [] and "ai_edit" not in current
    else:
        assert application.state.jobs.complete(
            job_id, claim.token, [artifact], {}, publish=lambda s, j: publish_editorial(s, j, data)
        )
        current = client.get(f"/v1/clips/{clip_id}", headers=auth).json()
        assert current["revision"] == 2 and len(current["artifacts"]) == 1
        assert (
            "__ai_edit" not in current["document"]
            and current["ai_edit"]["category"] == "educational"
        )
    assert client.get(f"/v1/clips/{clip_id}/revisions/1", headers=auth).json() == before
    assert UUID(client.post(url, headers=headers, json=body).json()["id"]) == job_id
    assert (
        client.post(url, headers=auth | {"Idempotency-Key": "stale"}, json=body).status_code == 409
    )
