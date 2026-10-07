"""Real S3-compatible storage (MinIO or another endpoint given explicitly).

Opt-in: STUDIO_TEST_S3_ENDPOINT, STUDIO_TEST_S3_ACCESS_KEY, STUDIO_TEST_S3_SECRET_KEY. The full
pipeline part also needs the disposable PostgreSQL/Redis, FFmpeg and the local ASR fixtures used by
the MVP pipeline test. Every run uses a new bucket and removes it afterwards.
"""

import hashlib
import io
import os
import secrets
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

pytestmark = [pytest.mark.real_media]


def _s3_opt_in():
    endpoint = os.environ.get("STUDIO_TEST_S3_ENDPOINT")
    key, secret = os.environ.get("STUDIO_TEST_S3_ACCESS_KEY"), os.environ.get("STUDIO_TEST_S3_SECRET_KEY")
    if not endpoint or not key or not secret:
        pytest.skip("Real object storage requires an explicit disposable S3-compatible endpoint.")
    return endpoint, key, secret


@pytest.fixture
def bucket():
    endpoint, key, secret = _s3_opt_in()
    import boto3
    from botocore.config import Config

    client = boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=key, aws_secret_access_key=secret,
                          region_name="us-east-1",
                          config=Config(signature_version="s3v4", s3={"addressing_style": "path"}))
    name = f"studio-test-{uuid4().hex[:20]}"
    client.create_bucket(Bucket=name)
    try:
        yield client, name, endpoint, key, secret
    finally:
        for item in client.list_objects_v2(Bucket=name).get("Contents", []):
            client.delete_object(Bucket=name, Key=item["Key"])
        client.delete_bucket(Bucket=name)


def provider(bucket, tmp_path, prefix="run/"):
    from storage.s3 import S3StorageProvider

    _, name, endpoint, key, secret = bucket
    return S3StorageProvider(bucket=name, workspace_root=tmp_path / "work", prefix=prefix, endpoint_url=endpoint,
                             region="us-east-1", access_key_id=key, secret_access_key=secret, path_style=True)


def test_real_endpoint_enforces_signed_size_and_serves_ranges(bucket, tmp_path):
    store = provider(bucket, tmp_path)
    body = b"fictitious-object-storage-bytes" * 64
    upload = store.presign_upload("sources/direct.mp4", content_type="video/mp4", size=len(body), ttl=120, owner="u")
    with httpx.Client(timeout=30) as http:
        # The store itself refuses a body whose length differs from the signed Content-Length.
        rejected = http.put(upload.url, content=body + b"x", headers=upload.headers)
        assert rejected.status_code in {400, 403}
        assert store.size("sources/direct.mp4") is None
        accepted = http.put(upload.url, content=body, headers=upload.headers)
        assert accepted.status_code == 200, accepted.text
        download = store.presign_download("sources/direct.mp4", filename="direct.mp4", content_type="video/mp4", ttl=120, owner="u")
        part = http.get(download.url, headers={"Range": "bytes=0-9"})
        assert part.status_code == 206 and part.content == body[:10]
        assert "attachment" in http.get(download.url).headers["content-disposition"]
        expired = store.presign_download("sources/direct.mp4", filename="d.mp4", content_type="video/mp4", ttl=1, owner="u")
        time.sleep(2.5)
        assert http.get(expired.url).status_code == 403
    assert store.stat("sources/direct.mp4").checksum == hashlib.sha256(body).hexdigest()
    stored = store.put("artifacts/render.mp4", io.BytesIO(b"rendered"), 100)
    path = store.materialize("artifacts/render.mp4", tmp_path / "attempt")
    assert path.read_bytes() == b"rendered" and stored.checksum == hashlib.sha256(b"rendered").hexdigest()
    assert store.delete("artifacts/render.mp4") and store.size("artifacts/render.mp4") is None


def test_real_pipeline_upload_job_render_download_through_object_storage(bucket, tmp_path):
    from celery import Celery
    from fastapi.testclient import TestClient
    from test_queue import _migrate_isolated_schema, _opt_in, _real_worker

    from backend.api.main import create_app
    from backend.core.settings import Settings
    from workers.rendering.media import FFmpegRunner, MediaProbe

    model, audio = os.environ.get("STUDIO_TEST_ASR_MODEL_DIR"), os.environ.get("STUDIO_TEST_ASR_AUDIO_PATH")
    if not model or not audio:
        pytest.skip("Explicit local model and fictitious speech fixture are required.")
    database, redis_url, ffmpeg, ffprobe = _opt_in()
    client_s3, name, endpoint, key, secret = bucket
    project_root = Path(__file__).resolve().parents[2]
    identifier = uuid4().hex
    private_url = _migrate_isolated_schema(database, f"studio_s3_{identifier}", project_root)
    fixture = tmp_path / "fictitious-speech.mp4"
    result = subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
                             "testsrc2=size=320x180:rate=30:duration=33", "-i", audio, "-map", "0:v:0", "-map", "1:a:0",
                             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", "-map_metadata", "-1",
                             "-movflags", "+faststart", str(fixture)], capture_output=True, timeout=45, shell=False)
    assert result.returncode == 0
    content = fixture.read_bytes()
    settings = Settings(
        database_url=private_url, redis_url=redis_url, local_api_token=secrets.token_urlsafe(48),
        session_secret=secrets.token_urlsafe(48), local_user_id=uuid4(),
        storage_root=Path(os.environ.get("STUDIO_RUNTIME_TEST_DIR", str(tmp_path))) / ("s" + identifier[:8]),
        allowed_hosts=["testserver"], allowed_origins=["http://testserver"], ffmpeg_path=ffmpeg, ffprobe_path=ffprobe,
        asr_model_path=Path(model), asr_cpu_threads=2, media_timeout_seconds=120, asr_timeout_seconds=180,
        render_timeout_seconds=180, job_lease_seconds=60, broker_visibility_timeout=7200, dispatcher_enabled=False,
        storage_backend="s3", s3_bucket=name, s3_endpoint_url=endpoint, s3_region="us-east-1",
        s3_access_key_id=key, s3_secret_access_key=secret, s3_path_style=True, s3_prefix="tenant/", _env_file=None,
    )
    queue, hostname = f"studio_s3_{identifier}", f"studio-s3-{identifier}@isolated"
    celery = Celery(f"studio-s3-{identifier}", broker=redis_url, set_as_current=False)
    celery.conf.update(task_serializer="json", accept_content=["json"], task_ignore_result=True,
                       task_publish_retry=False, broker_connection_timeout=3,
                       broker_transport_options={"visibility_timeout": 7200})
    application = create_app(settings, publisher=lambda job_id: celery.send_task("studio.ingest", args=[job_id], queue=queue))
    auth = {"Authorization": f"Bearer {settings.local_api_token.get_secret_value()}"}
    with TestClient(application) as client, _real_worker(celery, settings, project_root, tmp_path, queue, hostname) as process:
        project_id = client.post("/v1/projects", headers=auth, json={"title": "Fictitious S3 pipeline", "duration_preset": "15_30"}).json()["id"]
        presigned = client.post("/v1/uploads/presign", headers=auth, json={
            "project_id": project_id, "filename": "synthetic.mp4", "content_type": "video/mp4",
            "size": len(content), "authorized": True}).json()
        upload = presigned["upload"]
        assert upload["url"].startswith(endpoint)
        with httpx.Client(timeout=60) as http:
            assert http.put(upload["url"], content=content, headers=upload["headers"]).status_code == 200
        done = client.post(f"/v1/uploads/{presigned['video']['id']}/complete", headers=auth)
        assert done.status_code == 200 and done.json()["upload_complete"] is True
        queued = client.post(f"/v1/projects/{project_id}/processing-jobs", headers=auth | {"Idempotency-Key": f"s3-{identifier}"},
                             json={"video_id": presigned["video"]["id"], "pipeline": "clips", "language": "en", "max_clips": 1, "caption_style": "Bold"})
        assert queued.status_code == 202 and application.state.dispatcher.tick() == 1
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            assert process.poll() is None
            snapshot = client.get(f"/v1/jobs/{queued.json()['id']}", headers=auth).json()
            if snapshot["status"] in {"COMPLETED", "FAILED"}:
                break
            time.sleep(0.5)
        assert snapshot["status"] == "COMPLETED", snapshot.get("error")
        keys = [item["Key"] for item in client_s3.list_objects_v2(Bucket=name).get("Contents", [])]
        assert any(k.startswith("tenant/sources/") for k in keys) and sum(k.startswith("tenant/artifacts/") for k in keys) >= 5
        clip = client.get(f"/v1/projects/{project_id}/clips", headers=auth).json()[0]
        artifact = clip["artifacts"][0]
        redirect = client.get(artifact["content_url"], headers=auth, follow_redirects=False)
        assert redirect.status_code == 307 and redirect.headers["location"].startswith(endpoint)
        signed = client.get(f"/v1/artifacts/{artifact['id']}/download-url", headers=auth).json()
        with httpx.Client(timeout=60) as http:
            exported = http.get(signed["url"])
        assert exported.status_code == 200
        target = tmp_path / "exported.mp4"
        target.write_bytes(exported.content)
        runner = FFmpegRunner(ffmpeg, ffprobe, 30)
        metadata = MediaProbe(runner).inspect(target)
        assert (metadata["width"], metadata["height"]) == (1080, 1920) and metadata["audio_codec"] == "aac"
        runner.decode(target)
        # Only attempt workspaces stay on local disk: sources and exports live in the bucket.
        local_media = [p for p in settings.storage_root.rglob("*") if p.is_file() and p.suffix in {".mp4", ".wav", ".srt"} and "attempts" not in p.parts]
        assert local_media == []
