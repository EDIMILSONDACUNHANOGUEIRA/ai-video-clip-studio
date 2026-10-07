"""The API with STUDIO_STORAGE_BACKEND=s3 against moto (in-process, no network)."""

import hashlib
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from test_deletion import execute, preview

from backend.models import Base, Video


@pytest.fixture
def s3_app(tmp_path, monkeypatch):
    moto = pytest.importorskip("moto")
    import boto3

    for name, value in (("AWS_ACCESS_KEY_ID", "testing"), ("AWS_SECRET_ACCESS_KEY", "testing"),
                        ("AWS_SESSION_TOKEN", "testing"), ("AWS_DEFAULT_REGION", "us-east-1")):
        monkeypatch.setenv(name, value)
    from backend.api.main import create_app
    from backend.core.settings import Settings

    with moto.mock_aws():
        bucket = boto3.client("s3", region_name="us-east-1")
        bucket.create_bucket(Bucket="studio-test")
        settings = Settings(
            database_url=f"sqlite:///{tmp_path / 'test.db'}", redis_url="redis://127.0.0.1:6379/15",
            local_api_token="fixture-only-token-with-no-production-use",
            session_secret="fixture-only-secret-with-no-production-use", local_user_id=uuid4(),
            storage_root=tmp_path / "work", allowed_hosts=["testserver"], allowed_origins=["http://testserver"],
            dispatcher_enabled=False, test_mode=True, max_upload_bytes=4096, _env_file=None,
            storage_backend="s3", s3_bucket="studio-test", s3_region="us-east-1", s3_prefix="tenant/",
        )
        app = create_app(settings, publisher=lambda job_id: None)
        Base.metadata.create_all(app.state.engine)
        with TestClient(app) as client:
            auth = {"Authorization": f"Bearer {settings.local_api_token.get_secret_value()}"}
            project = client.post("/v1/projects", json={"title": "Projeto fictício S3"}, headers=auth).json()["id"]
            yield app, client, auth, project, bucket


def keys(bucket):
    return sorted(item["Key"] for item in bucket.list_objects_v2(Bucket="studio-test").get("Contents", []))


def test_legacy_upload_route_writes_to_the_bucket(s3_app, mp4_header):
    app, client, auth, project, bucket = s3_app
    body = mp4_header + b"payload"
    response = client.post(f"/v1/projects/{project}/videos", headers=auth,
                           files={"file": ("clip.mp4", body, "video/mp4")}, data={"authorized": "true"})
    assert response.status_code == 201, response.text
    with app.state.session_factory() as session:
        video = session.get(Video, UUID(response.json()["id"]))
        assert video.checksum == hashlib.sha256(body).hexdigest()
        assert keys(bucket) == ["tenant/" + video.storage_key]
    assert not list(app.state.storage.root.rglob("*.mp4"))  # nothing kept on the API disk
    assert client.get("/v1/storage/capabilities", headers=auth).json()["backend"] == "s3"


def test_direct_upload_goes_to_the_bucket_and_complete_hashes_it(s3_app, mp4_header):
    app, client, auth, project, bucket = s3_app
    body = mp4_header + b"direct"
    presigned = client.post("/v1/uploads/presign", headers=auth, json={
        "project_id": project, "filename": "clip.mp4", "content_type": "video/mp4", "size": len(body),
        "authorized": True}).json()
    upload = presigned["upload"]
    assert upload["url"].startswith("https://") and "tenant/sources/" in upload["url"]
    # The browser PUTs straight to the bucket; here the same object lands through boto3.
    key = "tenant/" + upload["url"].split("tenant/", 1)[1].split("?", 1)[0]
    bucket.put_object(Bucket="studio-test", Key=key, Body=body, ContentType="video/mp4")
    done = client.post(f"/v1/uploads/{presigned['video']['id']}/complete", headers=auth)
    assert done.status_code == 200, done.text
    with app.state.session_factory() as session:
        assert session.get(Video, UUID(presigned["video"]["id"])).checksum == hashlib.sha256(body).hexdigest()
    # The local signed-upload route does not exist for object storage.
    assert client.put("/v1/storage/uploads/" + "A" * 80, content=body, headers=auth).status_code == 409


def test_project_deletion_removes_remote_objects_and_detects_changes(s3_app, mp4_header):
    app, client, auth, project, bucket = s3_app
    for name in ("a.mp4", "b.mp4"):
        client.post(f"/v1/projects/{project}/videos", headers=auth,
                    files={"file": (name, mp4_header + name.encode(), "video/mp4")}, data={"authorized": "true"})
    assert len(keys(bucket)) == 2
    plan = preview(client, auth, project)
    assert plan["files"] == 2 and plan["bytes"] == 2 * (len(mp4_header) + 5)
    changed = keys(bucket)[0]
    bucket.put_object(Bucket="studio-test", Key=changed, Body=b"replaced after the preview")
    # The execute re-snapshot (ETag) refuses first; the per-object check is the second guard.
    assert execute(client, auth, plan).json()["error"]["code"] in {"DELETION_PREVIEW_CHANGED", "DELETION_FILE_CHANGED"}
    assert len(keys(bucket)) == 2  # nothing removed when one object changed
    fresh = preview(client, auth, project)
    result = execute(client, auth, fresh)
    assert result.status_code == 200 and result.json()["status"] == "DONE", result.text
    assert keys(bucket) == []


def test_artifact_content_redirects_to_a_short_signed_url(s3_app, mp4_header):
    from test_ai_edit_api import ready

    from backend.models import MediaArtifact

    app, client, auth, project, bucket = s3_app
    clip_id, _ = ready(client, auth, project, mp4_header, app)
    artifact = client.get(f"/v1/clips/{clip_id}", headers=auth).json()["artifacts"][0]
    with app.state.session_factory() as session:
        key = session.get(MediaArtifact, UUID(artifact["id"])).storage_key
    bucket.put_object(Bucket="studio-test", Key="tenant/" + key, Body=b"render")
    response = client.get(f"/v1/artifacts/{artifact['id']}/content", headers=auth, follow_redirects=False)
    assert response.status_code == 307
    location = response.headers["location"]
    assert location.startswith("https://") and "X-Amz-Signature=" in location and "tenant/" in location
    signed = client.get(f"/v1/artifacts/{artifact['id']}/download-url", headers=auth).json()
    assert "response-content-disposition=attachment" in signed["url"]
    assert client.get(f"/v1/artifacts/{artifact['id']}/content", follow_redirects=False).status_code == 401
