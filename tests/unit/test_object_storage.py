"""StorageProvider v2: signed URLs, local provider, S3-compatible provider (moto) and the
direct upload/download API. No network: S3 calls go to moto's in-process mock."""

import hashlib
import io
import re

import pytest

from backend.core.errors import DomainError
from storage import LocalStorageProvider, UrlSigner, create_storage
from storage.signing import InvalidToken

SECRET = "fixture-only-secret-with-no-production-use"


class Clock:
    def __init__(self, now=1_000_000):
        self.now = now

    def __call__(self):
        return self.now


def test_signed_tokens_are_url_segments_bound_to_purpose_and_expiry():
    clock = Clock()
    signer = UrlSigner(SECRET, clock=clock)
    token, expires = signer.sign("upload", {"k": "sources/a.mp4", "n": 10}, 60)
    assert re.fullmatch(r"[A-Za-z0-9_-]+", token) and expires == clock.now + 60
    assert signer.verify(token, "upload")["k"] == "sources/a.mp4"
    with pytest.raises(InvalidToken):
        signer.verify(token, "download")
    tampered = token[:5] + ("A" if token[5] != "A" else "B") + token[6:]
    with pytest.raises(InvalidToken):
        signer.verify(tampered, "upload")
    with pytest.raises(InvalidToken):
        UrlSigner("another-secret-that-is-long-enough", clock=clock).verify(token, "upload")
    clock.now += 61
    with pytest.raises(InvalidToken):
        signer.verify(token, "upload")
    with pytest.raises(ValueError):
        UrlSigner("short")
    with pytest.raises(ValueError):
        signer.sign("delete", {}, 60)


def test_local_writer_never_leaves_partial_objects(tmp_path):
    store = LocalStorageProvider(tmp_path / "media")
    for chunks, code in (([b"x" * 6, b"x" * 6], "UPLOAD_TOO_LARGE"), ([b"abc"], "UPLOAD_SIZE_MISMATCH"), ([], "EMPTY_UPLOAD")):
        with pytest.raises(DomainError, match=code):
            store.write_chunks("sources/partial.mp4", chunks, 10, expected_size=10 if code != "EMPTY_UPLOAD" else None)
        assert not store.resolve("sources/partial.mp4").exists()
    stored = store.write_chunks("sources/ok.mp4", [b"ab", b"cd"], 10, expected_size=4)
    assert stored.checksum == hashlib.sha256(b"abcd").hexdigest()
    assert store.size("sources/ok.mp4") == 4 and store.size("sources/none.mp4") is None
    assert store.materialize("sources/ok.mp4", tmp_path / "ignored") == store.resolve("sources/ok.mp4")
    with store.stage("sources/ok.mp4") as path:
        assert path == store.resolve("sources/ok.mp4")
    assert not store.is_remote("sources/ok.mp4") and store.fingerprint("sources/ok.mp4") is None
    store.resolve("sources/dir").mkdir()
    assert store.delete("sources/dir") is False and store.delete("sources/ok.mp4") is True


def test_local_signed_urls_need_a_signer_and_point_to_the_api(tmp_path):
    with pytest.raises(DomainError, match="SIGNED_URL_UNAVAILABLE"):
        LocalStorageProvider(tmp_path / "a").presign_upload("sources/x.mp4", content_type="video/mp4", size=1, ttl=60, owner="u")
    store = LocalStorageProvider(tmp_path / "b", UrlSigner(SECRET))
    upload = store.presign_upload("sources/x.mp4", content_type="video/mp4", size=5, ttl=60, owner="u")
    assert upload.method == "PUT" and upload.url.startswith("/v1/storage/uploads/") and upload.headers == {"Content-Type": "video/mp4"}
    download = store.presign_download("sources/x.mp4", filename="clip.mp4", content_type="video/mp4", ttl=60, owner="u")
    assert download.method == "GET" and download.url.startswith("/v1/storage/downloads/")
    with pytest.raises(DomainError, match="INVALID_STORAGE_KEY"):
        store.presign_upload("../escape", content_type="video/mp4", size=5, ttl=60, owner="u")


# --------------------------------------------------------------------------- S3 (moto)

@pytest.fixture
def s3(tmp_path, monkeypatch):
    moto = pytest.importorskip("moto")
    import boto3

    for name, value in (("AWS_ACCESS_KEY_ID", "testing"), ("AWS_SECRET_ACCESS_KEY", "testing"),
                        ("AWS_DEFAULT_REGION", "us-east-1"), ("AWS_SESSION_TOKEN", "testing")):
        monkeypatch.setenv(name, value)
    with moto.mock_aws():
        from botocore.config import Config

        # Same signing as production (create_storage configures SigV4).
        client = boto3.client("s3", region_name="us-east-1", config=Config(signature_version="s3v4"))
        client.create_bucket(Bucket="studio-test")
        from storage.s3 import S3StorageProvider

        yield S3StorageProvider(bucket="studio-test", workspace_root=tmp_path / "work", prefix="env/", client=client), client


def test_s3_objects_are_write_once_with_sha256_metadata(s3):
    store, client = s3
    stored = store.put("sources/a.mp4", io.BytesIO(b"fixture bytes"), 100)
    assert stored.checksum == hashlib.sha256(b"fixture bytes").hexdigest()
    head = client.head_object(Bucket="studio-test", Key="env/sources/a.mp4")
    assert head["Metadata"]["sha256"] == stored.checksum
    with pytest.raises(DomainError, match="OBJECT_EXISTS"):
        store.put("sources/a.mp4", io.BytesIO(b"replacement"), 100)
    with pytest.raises(DomainError, match="UPLOAD_TOO_LARGE"):
        store.put("sources/b.mp4", io.BytesIO(b"x" * 11), 10)
    assert store.size("sources/b.mp4") is None
    with store.open("sources/a.mp4") as stream:
        assert stream.read() == b"fixture bytes"
    assert store.stat("sources/a.mp4") == stored and store.exists("sources/a.mp4")
    assert store.is_remote("sources/a.mp4") and set(store.fingerprint("sources/a.mp4")) == {"etag", "modified"}
    assert store.delete("sources/a.mp4") is True and store.delete("sources/a.mp4") is False
    with pytest.raises(FileNotFoundError):
        store.open("sources/a.mp4")


def test_s3_materialize_copies_into_the_attempt_and_checks_the_hash(s3, tmp_path):
    store, client = s3
    store.put("artifacts/x.mp4", io.BytesIO(b"rendered"), 100)
    attempt = tmp_path / "attempt"
    path = store.materialize("artifacts/x.mp4", attempt)
    assert path.read_bytes() == b"rendered" and path.is_relative_to(attempt)
    assert store.materialize("artifacts/x.mp4", attempt) == path  # cached for the attempt
    with store.stage("artifacts/x.mp4") as staged:
        assert staged.read_bytes() == b"rendered"
    assert not staged.exists()
    with pytest.raises(DomainError, match="STORAGE_WORKSPACE_REQUIRED"):
        store.materialize("artifacts/x.mp4")
    client.put_object(Bucket="studio-test", Key="env/artifacts/tampered.mp4", Body=b"other",
                      Metadata={"sha256": hashlib.sha256(b"original").hexdigest()})
    with pytest.raises(DomainError, match="STORAGE_INTEGRITY"):
        store.materialize("artifacts/tampered.mp4", attempt)
    assert not list((attempt / "objects").rglob("*.part"))


def test_s3_keeps_workspaces_and_caches_local_and_refuses_remote_paths(s3):
    store, _ = s3
    workspace = store.attempt_directory("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
                                        "33333333-3333-4333-8333-333333333333")
    assert workspace.is_dir() and workspace.is_relative_to(store.root)
    store.put("sc/cache.json", io.BytesIO(b"{}"), 10)
    assert store.resolve("sc/cache.json").read_bytes() == b"{}" and not store.is_remote("sc/cache.json")
    with pytest.raises(DomainError, match="STORAGE_PATH_UNAVAILABLE"):
        store.resolve("sources/a.mp4")
    for key in ("../escape", "a//b", "a\\b", "/abs"):
        with pytest.raises(DomainError, match="INVALID_STORAGE_KEY"):
            store.size(key)


def test_s3_signed_requests_bind_size_type_and_attachment(s3):
    store, _ = s3
    upload = store.presign_upload("sources/v.mp4", content_type="video/mp4", size=1234, ttl=300, owner="u")
    assert upload.method == "PUT" and upload.url.startswith("https://") and "env/sources/v.mp4" in upload.url
    signed_headers = re.search(r"X-Amz-SignedHeaders=([^&]+)", upload.url).group(1)
    assert "content-length" in signed_headers and "content-type" in signed_headers
    download = store.presign_download("sources/v.mp4", filename="clip-1.mp4", content_type="video/mp4", ttl=300, owner="u")
    assert "response-content-disposition=attachment" in download.url and "X-Amz-Expires=300" in download.url


def test_backend_selection_and_configuration_validation(tmp_path):
    from backend.core.settings import Settings

    base = dict(database_url="sqlite://", redis_url="redis://127.0.0.1:6379/15",
                local_api_token="fixture-only-token-with-no-production-use", session_secret=SECRET,
                storage_root=tmp_path / "media", test_mode=True, _env_file=None)
    assert create_storage(Settings(**base)).backend == "local"
    with pytest.raises(ValueError, match="STUDIO_S3_BUCKET"):
        Settings(**base, storage_backend="s3")
    with pytest.raises(ValueError, match="STUDIO_S3_PREFIX"):
        Settings(**base, storage_backend="s3", s3_bucket="b", s3_prefix="/abs")
    with pytest.raises(ValueError, match="STUDIO_S3_ENDPOINT_URL"):
        Settings(**base, storage_backend="s3", s3_bucket="b", s3_endpoint_url="ftp://x")


# --------------------------------------------------------------------------- API flow (local)

def presign(client, auth, project_id, *, size, filename="clip.mp4", content_type="video/mp4", authorized=True):
    return client.post("/v1/uploads/presign", headers=auth, json={
        "project_id": project_id, "filename": filename, "content_type": content_type,
        "size": size, "authorized": authorized})


def test_direct_upload_presign_put_complete(client, auth, project_id, mp4_header, application):
    body = mp4_header + b"payload"
    response = presign(client, auth, project_id, size=len(body))
    assert response.status_code == 201, response.text
    video, upload = response.json()["video"], response.json()["upload"]
    assert video["upload_complete"] is False and upload["method"] == "PUT"
    assert upload["url"].startswith("/v1/storage/uploads/")
    assert client.post(f"/v1/uploads/{video['id']}/complete", headers=auth).status_code == 409  # not received
    put = client.put(upload["url"], content=body, headers={**auth, **upload["headers"]})
    assert put.status_code == 200, put.text
    assert client.put(upload["url"], content=body, headers={**auth, **upload["headers"]}).status_code == 409
    done = client.post(f"/v1/uploads/{video['id']}/complete", headers=auth)
    assert done.status_code == 200, done.text
    assert done.json()["upload_complete"] is True and done.json()["bytes"] == len(body)
    from backend.models import Video

    with application.state.session_factory() as session:
        row = session.get(Video, __import__("uuid").UUID(video["id"]))
        assert row.checksum == hashlib.sha256(body).hexdigest() and row.status == "QUARANTINED"
        assert application.state.storage.resolve(row.storage_key).read_bytes() == body


def test_signed_upload_accepts_bodies_above_the_generic_request_limit(tmp_path, mp4_header):
    # Real videos are far larger than the 64 KiB cap applied to ordinary API requests.
    from fastapi.testclient import TestClient

    from backend.api.main import create_app
    from backend.core.settings import Settings
    from backend.models import Base

    settings = Settings(database_url=f"sqlite:///{tmp_path / 'big.db'}", redis_url="redis://127.0.0.1:6379/15",
                        local_api_token="fixture-only-token-with-no-production-use", session_secret=SECRET,
                        local_user_id=__import__("uuid").uuid4(), storage_root=tmp_path / "media",
                        allowed_hosts=["testserver"], allowed_origins=["http://testserver"], dispatcher_enabled=False,
                        test_mode=True, max_upload_bytes=1024 * 1024, _env_file=None)
    application = create_app(settings, publisher=lambda job_id: None)
    Base.metadata.create_all(application.state.engine)
    auth = {"Authorization": "Bearer fixture-only-token-with-no-production-use"}
    body = mp4_header + b"\x00" * (300 * 1024)
    with TestClient(application) as client:
        project_id = client.post("/v1/projects", json={"title": "Projeto fictício"}, headers=auth).json()["id"]
        upload = presign(client, auth, project_id, size=len(body)).json()
        put = client.put(upload["upload"]["url"], content=body, headers={**auth, **upload["upload"]["headers"]})
        assert put.status_code == 200, put.text
        done = client.post(f"/v1/uploads/{upload['video']['id']}/complete", headers=auth)
        assert done.status_code == 200 and done.json()["bytes"] == len(body)
        # Still bounded: a body above the configured upload limit is refused by the guard.
        oversized = client.put(upload["upload"]["url"], content=b"\x00" * (1024 * 1024 + 65537), headers=auth)
        assert oversized.status_code == 413


@pytest.mark.parametrize(("change", "status", "code"), [
    ({"authorized": False}, 422, "AUTHORIZATION_REQUIRED"),
    ({"size": 4097}, 413, "UPLOAD_TOO_LARGE"),
    ({"filename": "clip.exe"}, 415, "UNSUPPORTED_VIDEO"),
    ({"content_type": "video/webm"}, 415, "INVALID_MIME"),
])
def test_presign_rejects_before_reserving_anything(client, auth, project_id, change, status, code):
    response = presign(client, auth, project_id, **({"size": 10} | change))
    assert response.status_code == status and response.json()["error"]["code"] == code
    assert client.get(f"/v1/projects/{project_id}/videos", headers=auth).json() == []


def test_signed_upload_rejects_size_mismatch_tampering_and_other_users(client, auth, project_id, mp4_header, application):
    body = mp4_header + b"payload"
    upload = presign(client, auth, project_id, size=len(body)).json()["upload"]
    assert client.put(upload["url"], content=body + b"x", headers=auth).status_code == 400
    tampered = upload["url"][:-3] + ("AAA" if not upload["url"].endswith("AAA") else "BBB")
    assert client.put(tampered, content=body, headers=auth).json()["error"]["code"] == "SIGNED_URL_INVALID"
    signer = application.state.storage.signer
    foreign, _ = signer.sign("upload", {"k": "sources/" + "a" * 32 + ".mp4", "n": len(body), "t": "video/mp4", "u": "someone-else"}, 60)
    assert client.put(f"/v1/storage/uploads/{foreign}", content=body, headers=auth).status_code == 403
    assert not list((application.state.storage.root / "sources").glob("*"))


def test_complete_rejects_a_non_video_body_and_removes_the_object(client, auth, project_id, application):
    body = b"definitely not a video container"
    response = presign(client, auth, project_id, size=len(body)).json()
    assert client.put(response["upload"]["url"], content=body, headers=auth).status_code == 200
    done = client.post(f"/v1/uploads/{response['video']['id']}/complete", headers=auth)
    assert done.status_code == 415 and done.json()["error"]["code"] == "INVALID_CONTAINER"
    videos = client.get(f"/v1/projects/{project_id}/videos", headers=auth).json()
    assert videos[0]["status"] == "FAILED" and not list((application.state.storage.root / "sources").glob("*"))


def test_capabilities_and_signed_download_with_range(client, auth, project_id, mp4_header, application):
    from test_ai_edit_api import ready

    caps = client.get("/v1/storage/capabilities", headers=auth).json()
    assert caps["backend"] == "local" and caps["direct_upload"] and caps["max_upload_bytes"] == 4096
    clip_id, _ = ready(client, auth, project_id, mp4_header, application)
    artifact = client.get(f"/v1/clips/{clip_id}", headers=auth).json()["artifacts"][0]
    from uuid import UUID

    from backend.models import MediaArtifact

    with application.state.session_factory() as session:
        key = session.get(MediaArtifact, UUID(artifact["id"])).storage_key
    application.state.storage.put(key, io.BytesIO(b"fixture-render-bytes"), 100)
    signed = client.get(f"/v1/artifacts/{artifact['id']}/download-url", headers=auth).json()
    assert signed["url"].startswith("/v1/storage/downloads/") and signed["expires_at"] > 0
    full = client.get(signed["url"], headers=auth)
    assert full.status_code == 200 and "attachment" in full.headers["content-disposition"]
    part = client.get(signed["url"], headers={**auth, "Range": "bytes=0-3"})
    assert part.status_code == 206 and part.content == full.content[:4]
    other = application.state.storage.signer.sign("download", {"k": "x", "f": "x", "t": "video/mp4", "u": "intruder"}, 60)[0]
    assert client.get(f"/v1/storage/downloads/{other}", headers=auth).status_code == 403
    assert client.get(signed["url"]).status_code == 401  # the session is still required locally
