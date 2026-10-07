"""HTTP -> SQLite test database -> direct worker -> verified media artifacts.

These tests deliberately invoke process_job directly. They do not validate the
Celery/Redis transport or PostgreSQL concurrency; those have separate tests.
All input media is generated from a visual pattern and a tone.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.api.main import create_app
from backend.models import Base, MediaArtifact, Video
from workers.rendering.media import FFmpegRunner
from workers.tasks.processing import process_job


@pytest.fixture
def pipeline_application(settings, media_paths):
    ffmpeg, ffprobe = media_paths
    ffmpeg, ffprobe = shutil.which(ffmpeg) or ffmpeg, shutil.which(ffprobe) or ffprobe
    if not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():
        pytest.skip("FFmpeg/ffprobe ausentes: integração HTTP/worker de mídia real não executada.")
    configuration = settings.model_copy(
        update={"ffmpeg_path": ffmpeg, "ffprobe_path": ffprobe, "max_upload_bytes": 2 * 1024 * 1024}
    )
    application = create_app(configuration, publisher=lambda job_id: None)
    Base.metadata.create_all(application.state.engine)  # SQLite test-only schema.
    return application


@pytest.fixture
def pipeline_client(pipeline_application):
    with TestClient(pipeline_application) as client:
        yield client


def pattern_video(application, destination):
    subprocess.run(
        [
            application.state.settings.ffmpeg_path,
            "-hide_banner",
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24:duration=0.8",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=0.8",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(destination),
        ],
        shell=False,
        check=True,
        capture_output=True,
        timeout=30,
    )
    return destination.read_bytes()


def enqueue(application, client, content, key):
    headers = {
        "Authorization": f"Bearer {application.state.settings.local_api_token.get_secret_value()}"
    }
    project = client.post(
        "/v1/projects", json={"title": "Pipeline de fixture sintética"}, headers=headers
    )
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    upload = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=headers,
        files={"file": ("synthetic.mp4", content, "video/mp4")},
        data={"authorized": "true"},
    )
    assert upload.status_code == 201, upload.text
    assert upload.json()["status"] == "QUARANTINED"
    assert "storage_key" not in upload.json()
    video_id = upload.json()["id"]
    job = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        json={"video_id": video_id},
        headers=headers | {"Idempotency-Key": key},
    )
    assert job.status_code == 202, job.text
    assert job.json()["status"] == "PENDING"
    return headers, video_id, job.json()["id"]


@pytest.mark.real_media
def test_api_upload_direct_worker_artifacts_range_and_source_integrity(
    pipeline_application, pipeline_client, tmp_path
):
    application, client = pipeline_application, pipeline_client
    content = pattern_video(application, tmp_path / "fixture.mp4")
    expected_hash = hashlib.sha256(content).hexdigest()
    headers, video_id, job_id = enqueue(application, client, content, "pipeline-real-success")
    with application.state.session_factory() as session:
        video = session.get(Video, UUID(video_id))
        source = application.state.storage.resolve(video.storage_key)
        assert video.checksum == expected_hash
    process_job(
        job_id, application.state.settings, session_factory=application.state.session_factory
    )
    result = client.get(f"/v1/jobs/{job_id}", headers=headers)
    assert result.status_code == 200
    state = result.json()
    assert (state["status"], state["progress"], state["stage"]) == ("COMPLETED", 100, "DONE")
    assert state["scope"] == "media_preparation"
    assert {artifact["kind"] for artifact in state["artifacts"]} == {"AUDIO", "PROXY"}
    assert hashlib.sha256(source.read_bytes()).hexdigest() == expected_hash
    runner = FFmpegRunner(
        application.state.settings.ffmpeg_path, application.state.settings.ffprobe_path, 30
    )
    with application.state.session_factory() as session:
        video = session.get(Video, UUID(video_id))
        assert video.status == "READY" and 600_000 < video.duration_us < 1_000_000
        for artifact in state["artifacts"]:
            stored = session.get(MediaArtifact, UUID(artifact["id"]))
            media = application.state.storage.resolve(stored.storage_key)
            runner.decode(media)
            full = client.get(artifact["content_url"], headers=headers)
            assert full.status_code == 200
            assert hashlib.sha256(full.content).hexdigest() == stored.checksum
            partial = client.get(artifact["content_url"], headers=headers | {"Range": "bytes=0-63"})
            assert partial.status_code == 206
            assert partial.content == full.content[:64]
            assert partial.headers["content-range"] == f"bytes 0-63/{stored.bytes}"
            assert client.get(artifact["content_url"]).status_code == 401
    # A duplicate delivery must not create another attempt or published artifact.
    process_job(
        job_id, application.state.settings, session_factory=application.state.session_factory
    )
    with application.state.session_factory() as session:
        count = session.scalar(
            select(func.count())
            .select_from(MediaArtifact)
            .where(MediaArtifact.job_id == UUID(job_id))
        )
        assert count == 2
    assert hashlib.sha256(source.read_bytes()).hexdigest() == expected_hash


@pytest.mark.real_media
def test_signature_only_corrupt_video_becomes_failed_without_artifacts(
    pipeline_application, pipeline_client
):
    application, client = pipeline_application, pipeline_client
    content = b"\x00\x00\x00\x18ftypisom" + bytes(24)
    headers, video_id, job_id = enqueue(application, client, content, "pipeline-corrupt")
    process_job(
        job_id, application.state.settings, session_factory=application.state.session_factory
    )
    state = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
    assert state["status"] == "FAILED"
    assert state["error"]["code"] == "MEDIA_PROBE_FAILED"
    assert state["artifacts"] == []
    assert "synthetic.mp4" not in str(state) and str(
        application.state.settings.storage_root
    ) not in str(state)
    with application.state.session_factory() as session:
        video = session.get(Video, UUID(video_id))
        assert video.status == "FAILED"
        assert application.state.storage.resolve(video.storage_key).read_bytes() == content


@pytest.mark.real_media
def test_tampered_source_fails_integrity_before_media_preparation(
    pipeline_application, pipeline_client, tmp_path
):
    application, client = pipeline_application, pipeline_client
    content = pattern_video(application, tmp_path / "fixture.mp4")
    headers, video_id, job_id = enqueue(application, client, content, "pipeline-tampered")
    with application.state.session_factory() as session:
        source = application.state.storage.resolve(session.get(Video, UUID(video_id)).storage_key)
    source.write_bytes(b"deliberately altered synthetic fixture")
    process_job(
        job_id, application.state.settings, session_factory=application.state.session_factory
    )
    state = client.get(f"/v1/jobs/{job_id}", headers=headers).json()
    assert state["status"] == "FAILED" and state["error"]["code"] == "SOURCE_INTEGRITY"
    assert state["artifacts"] == []
    assert source.read_bytes() == b"deliberately altered synthetic fixture"


@pytest.mark.parametrize("method", ["session", "bearer"])
def test_non_ascii_invalid_credentials_are_rejected_without_server_error(application, method):
    invalid = "é" * 40
    with TestClient(application, raise_server_exceptions=False) as client:
        if method == "session":
            response = client.post("/v1/auth/session", json={"token": invalid})
        else:
            response = client.get(
                "/v1/projects", headers=[(b"authorization", f"Bearer {invalid}".encode())]
            )
    assert response.status_code == 401
    assert invalid not in response.text


def test_chunked_multipart_stream_limit_returns_413(client, auth, project_id, settings):
    boundary = "synthetic-fixture-boundary"
    body = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="authorized"\r\n\r\ntrue\r\n'
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="synthetic.mp4"\r\n'
            "Content-Type: video/mp4\r\n\r\n"
        ).encode()
        + b"x" * (settings.max_upload_bytes + 65536)
        + f"\r\n--{boundary}--\r\n".encode()
    )
    request = client.build_request(
        "POST",
        f"/v1/projects/{project_id}/videos",
        content=iter([body]),
        headers=auth | {"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert "content-length" not in request.headers
    response = client.send(request)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "UPLOAD_TOO_LARGE"
