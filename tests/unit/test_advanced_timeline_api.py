"""Authenticated ownership and read-only import/export using fictitious DB rows."""
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from backend.api.advanced_timeline import register_advanced_timeline_routes
from backend.models import ClipRevision, Project, User, Video
from backend.services.editorial import publish_editorial
from workers.rendering.edl import edit_decision_list


@pytest.fixture
def advanced_api(application):
    if not any(route.path == "/v1/editor/color/preview" for route in application.routes):
        register_advanced_timeline_routes(application, application.state.session_factory)
    return application


def seed(client, auth, project_id, mp4_header, application):
    video = client.post(f"/v1/projects/{project_id}/videos", headers=auth,
                        files={"file": ("synthetic.mp4", mp4_header, "video/mp4")}, data={"authorized": "true"}).json()
    job = client.post(f"/v1/projects/{project_id}/processing-jobs", headers=auth | {"Idempotency-Key": "advanced-timeline-fictitious"}, json={"video_id": video["id"], "pipeline": "clips"}).json()
    claim = application.state.jobs.claim(UUID(job["id"]))
    clip_id, revision_id, artifact_id = uuid4(), uuid4(), uuid4()
    edl = edit_decision_list(1_000_001, 12_000_002, [{"start_us": 1_000_001, "end_us": 3_000_002}, {"start_us": 5_000_002, "end_us": 12_000_002}])
    document = {"start_us": 1_000_001, "end_us": 12_000_002, "caption_style": "Bold", "crop_mode": "center", "captions": None}
    data = {"analysis": {"candidates": [{"id": str(uuid4()), "start_us": 1_000_001, "end_us": 12_000_002, "score": 70, "coverage": 0.8, "selected": True, "clip_id": str(clip_id), "revision_id": str(revision_id), "artifact_id": str(artifact_id), "document": document}]}}
    artifact = {"id": str(artifact_id), "kind": "CLIP_1", "storage_key": f"test/{artifact_id}.mp4", "checksum": "a" * 64, "bytes": 100, "mime_type": "video/mp4", "metadata_json": {"edit_decision_list": edl, "output_fps_rational": [30000, 1001]}}
    assert application.state.jobs.complete(UUID(job["id"]), claim.token, [artifact], {"duration_us": 90_000_000}, publish=lambda s, j: publish_editorial(s, j, data))
    return clip_id, UUID(video["id"]), document


def test_runtime_and_color_requests_require_auth_and_reject_paths(client, auth, advanced_api):
    assert client.get("/v1/editor/color/runtime").status_code == 401
    assert client.get("/v1/editor/timeline/runtime", headers=auth).status_code == 200
    response = client.post("/v1/editor/color/preview", headers=auth, json={"profile": {"preset": "../private.cube"}, "pixels": [[0.0, 0.5, 1.0]]})
    assert response.status_code == 422
    assert "private.cube" not in response.text


def test_optional_binding_absence_returns_actionable_503(client, auth, advanced_api, monkeypatch):
    from workers.advanced.color import ColorUnavailable
    def missing():
        raise ColorUnavailable("OCIO_UNAVAILABLE")
    monkeypatch.setattr("workers.advanced.color._bindings", missing)
    response = client.post("/v1/editor/color/preview", headers=auth, json={"pixels": [[0.0, 0.5, 1.0]]})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "ADVANCED_DEPENDENCY_UNAVAILABLE"


def test_real_native_api_export_import_is_project_scoped_and_does_not_mutate(client, auth, project_id, mp4_header, advanced_api):
    pytest.importorskip("opentimelineio")
    clip_id, video_id, document = seed(client, auth, project_id, mp4_header, advanced_api)
    def snapshot():
        with advanced_api.state.session_factory() as session:
            rows = session.scalars(select(ClipRevision).where(ClipRevision.clip_id == clip_id)).all()
            source = session.get(Video, video_id)
            return json.dumps([(row.revision, row.document) for row in rows], sort_keys=True), (source.checksum, source.storage_key)
    before = snapshot()
    response = client.get(f"/v1/clips/{clip_id}/timeline.otio", headers=auth)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/vnd.opentimelineio+json")
    validated = client.post(f"/v1/clips/{clip_id}/timeline/validate", headers=auth, json={"otio_json": response.text})
    assert validated.status_code == 200, validated.text
    assert validated.json()["mutation"] is False
    assert validated.json()["timeline"]["output_duration_us"] == 9_000_001
    assert validated.json()["timeline"]["fps_denominator"] == 1001
    assert snapshot() == before
    foreign = uuid4()
    with advanced_api.state.session_factory.begin() as session:
        session.add(User(id=foreign, local_code="fictitious-foreign-owner"))
        session.flush()
        session.get(Project, UUID(project_id)).user_id = foreign
    assert client.get(f"/v1/clips/{clip_id}/timeline.otio", headers=auth).status_code == 404
    assert client.post(f"/v1/clips/{clip_id}/timeline/validate", headers=auth, json={"otio_json": response.text}).status_code == 404


def test_real_color_api_preview_and_cube_share_identical_lut(client, auth, advanced_api):
    pytest.importorskip("PyOpenColorIO")
    import hashlib
    body = {"profile": {"preset": "warm"}, "pixels": [[0.5, 0.5, 0.5]]}
    preview = client.post("/v1/editor/color/preview", headers=auth, json=body)
    assert preview.status_code == 200, preview.text
    cube = client.post("/v1/editor/color/cube", headers=auth, json={"profile": body["profile"]})
    assert cube.status_code == 200, cube.text
    assert hashlib.sha256(cube.content).hexdigest() == preview.json()["lut_sha256"]
