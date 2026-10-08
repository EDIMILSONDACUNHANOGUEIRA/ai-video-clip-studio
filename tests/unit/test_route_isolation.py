"""Isolation between accounts on every route (docs/SECURITY.md).

Account A owns a project with a stored video, a job, a transcript, a clip with revisions, a rendered
artifact, a music asset and a deletion preview. Account B is signed in and calls every API route that
takes a resource id in its path, with A's ids (plus the routes that take ids in the body). B must never
get a success or a redirect, and no answer may contain A's data. A itself reaches the same ids, which
shows the ids are real.
"""

import io
from uuid import UUID

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select
from test_account_data import project_with_media, site  # noqa: F401 - the cloud + S3 fixture
from test_account_flows import login, verified_account
from test_cloud_mode import ORIGIN

from backend.models import Clip, MediaArtifact, MusicAsset
from backend.services.deletion import DeletionService
from storage.keys import object_key

GLOBAL_OR_CAPABILITY = {"token", "model_id", "font_id", "name"}  # not per-account resources
BODIES = {
    ("POST", "/v1/projects/{project_id}/processing-jobs"): lambda ids: {"video_id": ids["video_id"]},
    ("POST", "/v1/projects/{project_id}/video-imports"): lambda ids: {
        "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "authorized": True},
    ("PUT", "/v1/projects/{project_id}/brand-kit"): lambda ids: {},
    ("POST", "/v1/deletions/{operation_id}/execute"): lambda ids: {"confirmed": True},
    ("POST", "/v1/deletions/{operation_id}/cancel-jobs"): lambda ids: {"confirmed": True},
}
# Uploads get a file that passes the format checks, so the ownership check is what refuses them.
PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (64).to_bytes(4, "big") + (64).to_bytes(4, "big")
       + b"\x08\x06\x00\x00\x00" + b"\x00" * 64)
WAV = b"RIFF" + (36).to_bytes(4, "little") + b"WAVEfmt " + b"\x00" * 64
MULTIPART = {
    "/v1/projects/{project_id}/videos": ({"authorized": "true"}, ("x.mp4", b"\x00\x00\x00\x18ftypmp42 fixture", "video/mp4")),
    "/v1/projects/{project_id}/music-assets": ({"authorized": "true"}, ("x.wav", WAV, "audio/wav")),
    "/v1/projects/{project_id}/brand-assets": ({"asset_type": "logo", "license": "owned", "author": "Eu",
                                                "origin": "própria", "authorized": "true"}, ("logo.png", PNG, "image/png")),
    "/v1/clips/{clip_id}/local-assets": ({"kind": "image", "topic": "technology", "authorized": "true"},
                                         ("x.png", PNG, "image/png")),
}


def owner_graph(app, owner):
    project, video, job, _ = project_with_media(app, owner, title="Segredo da conta A")
    storage, settings = app.state.storage, app.state.settings
    with app.state.session_factory.begin() as session:
        clip = session.scalar(select(Clip.id).where(Clip.project_id == project))
        render = storage.put(object_key(settings.key_layout, "artifacts/" + "a" * 32 + ".mp4", user_id=owner,
                                        project_id=project), io.BytesIO(b"\x00\x00\x00\x18ftypmp42 render"), 4096)
        artifact = MediaArtifact(project_id=project, job_id=job, kind="RENDER", storage_key=render.key,
                                 checksum=render.checksum, bytes=render.size, mime_type="video/mp4")
        session.add(artifact)
        song = storage.put(object_key(settings.key_layout, "music/" + "b" * 32 + ".mp3", user_id=owner, project_id=project),
                           io.BytesIO(b"ID3 fictitious music"), 4096)
        music = MusicAsset(project_id=project, storage_key=song.key, checksum=song.checksum, bytes=song.size,
                           mime_type="audio/mpeg", original_name="minha-musica.mp3", status="READY", duration_us=1_000_000)
        session.add(music)
        session.flush()
        ids = {"project_id": str(project), "video_id": str(video), "job_id": str(job), "clip_id": str(clip),
               "artifact_id": str(artifact.id), "asset_id": str(music.id), "revision": "1"}
    operation = DeletionService(app.state.session_factory, storage, app.state.jobs).preview(owner, project, "project")
    ids["operation_id"] = operation["id"]
    return ids


def call(client, method, path, template, ids):
    headers = {**ORIGIN, "Idempotency-Key": f"isolation-{method}-{len(path)}"}
    if template in MULTIPART:
        fields, upload = MULTIPART[template]
        return client.request(method, path, headers=headers, data=fields, files={"file": upload})
    body = BODIES.get((method, template), lambda _ids: {})(ids)
    return client.request(method, path, headers=headers, json=body if method != "GET" else None)


def test_no_route_lets_one_account_reach_another_accounts_resources(site):  # noqa: F811
    app, _, _, _ = site
    owner = verified_account(app, "dona@exemplo.com")
    ids = owner_graph(app, owner)
    verified_account(app, "intrusa@exemplo.com")
    intruder, rightful = login(app, "intrusa@exemplo.com"), login(app, "dona@exemplo.com")
    checked = []
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/v1/"):
            continue
        names = set(route.param_convertors)
        if not names or names & GLOBAL_OR_CAPABILITY or route.path.endswith("/events/stream"):
            continue
        assert names <= set(ids), f"new path parameter in {route.path}: extend this test"
        path = route.path.format(**ids)
        for method in sorted(route.methods - {"HEAD"}):
            answer = call(intruder, method, path, route.path, ids)
            assert answer.status_code in {400, 403, 404, 409, 422}, (method, route.path, answer.status_code, answer.text[:200])
            for secret in ("Segredo da conta A", "dona@exemplo.com", "minha-aula.mp4", "minha-musica.mp3", "olá pessoal",
                           f"users/{owner}"):
                assert secret not in answer.text, (method, route.path)
            checked.append((method, route.path, answer.status_code))
    assert len(checked) >= 45 and sum(code == 404 for *_, code in checked) >= 35
    # The same ids are real: the owner reaches them.
    for path in (f"/v1/projects/{ids['project_id']}", f"/v1/clips/{ids['clip_id']}", f"/v1/jobs/{ids['job_id']}",
                 f"/v1/projects/{ids['project_id']}/videos", f"/v1/projects/{ids['project_id']}/music-assets"):
        assert rightful.get(path).status_code == 200, path
    assert rightful.get(f"/v1/artifacts/{ids['artifact_id']}/content", follow_redirects=False).status_code == 307


def test_ids_inside_bodies_are_checked_against_the_owner_too(site):  # noqa: F811
    app, _, _, _ = site
    owner = verified_account(app, "dono@exemplo.com")
    ids = owner_graph(app, owner)
    verified_account(app, "outra@exemplo.com")
    intruder = login(app, "outra@exemplo.com")
    presign = intruder.post("/v1/uploads/presign", headers=ORIGIN, json={
        "project_id": ids["project_id"], "filename": "a.mp4", "content_type": "video/mp4", "size": 10, "authorized": True})
    assert presign.status_code == 404
    # Batch routes answer per item: each foreign id is refused on its own, with nothing counted.
    preview = intruder.post("/v1/deletions/batch-preview", json={"project_ids": [ids["project_id"]]}, headers=ORIGIN)
    [item] = preview.json()["items"]
    assert item["ok"] is False and preview.json()["bytes"] == preview.json()["files"] == 0
    execute = intruder.post("/v1/deletions/batch-execute", json={"operation_ids": [ids["operation_id"]], "confirmed": True},
                            headers=ORIGIN)
    assert execute.json()["deleted"] == 0 and execute.json()["items"][0]["ok"] is False
    for answer in (presign, preview, execute):
        assert "Segredo da conta A" not in answer.text and ids["video_id"] not in answer.text
        assert "minha-aula.mp4" not in answer.text and f"users/{owner}" not in answer.text
    own = intruder.get("/v1/storage/usage").json()
    assert own["projects"] == [] and UUID(ids["project_id"])
    with app.state.session_factory() as session:  # and A's project is still there
        assert session.get(Clip, UUID(ids["clip_id"])) is not None
