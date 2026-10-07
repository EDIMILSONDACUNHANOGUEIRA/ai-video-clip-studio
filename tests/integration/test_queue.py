"""Opt-in real PostgreSQL, Redis, Celery subprocess and synthetic FFmpeg flow.

Only explicitly named disposable databases are accepted. Hosts are loopback,
or postgres/redis with STUDIO_TEST_COMPOSE=1 in an isolated Compose project.
A unique schema and queue are retained; no flush/drop/truncate is performed.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from celery import Celery
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema

from backend.api.main import create_app
from backend.core.database import make_engine
from backend.core.settings import Settings
from backend.models import JobEvent, MediaArtifact, OutboxEvent, ProcessingJob, Video

pytestmark = pytest.mark.queue


def _loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def _opt_in():
    __tracebackhide__ = True
    raw_database = os.environ.get("STUDIO_TEST_DATABASE_URL")
    raw_redis = os.environ.get("STUDIO_TEST_REDIS_URL")
    if not raw_database or not raw_redis:
        pytest.skip("Real queue test requires explicit disposable PostgreSQL and Redis URLs.")
    try:
        database = make_url(raw_database)
        broker = urlsplit(raw_redis)
        compose = os.environ.get("STUDIO_TEST_COMPOSE") == "1"
        valid_database = (
            database.drivername == "postgresql+psycopg"
            and (_loopback(database.host) or (compose and database.host == "postgres"))
            and re.fullmatch(r"studio_test_[A-Za-z0-9_]+", database.database or "")
            and not database.query
        )
        valid_redis = (
            broker.scheme in {"redis", "rediss"}
            and (_loopback(broker.hostname) or (compose and broker.hostname == "redis"))
            and re.fullmatch(r"/(?:[1-9]|1[0-5])", broker.path)
            and not broker.query
            and not broker.fragment
        )
        # Accessing port also validates malformed numeric ports without echoing a URL.
        _ = broker.port
    except Exception:
        pytest.fail("Malformed private integration configuration.", pytrace=False)
    if not valid_database or not valid_redis:
        pytest.fail(
            "Use disposable studio_test_* PostgreSQL and Redis DB1-15 on approved test hosts.",
            pytrace=False,
        )
    ffmpeg = os.environ.get("STUDIO_FFMPEG_PATH") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("STUDIO_FFPROBE_PATH") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or not Path(ffmpeg).is_file() or not Path(ffprobe).is_file():
        pytest.skip("Real queue test requires FFmpeg and ffprobe executables.")
    return database.set(drivername="postgresql+psycopg"), raw_redis, ffmpeg, ffprobe


def _migrate_isolated_schema(database, schema: str, project_root: Path) -> str:
    __tracebackhide__ = True
    base_engine = make_engine(database.render_as_string(hide_password=False))
    try:
        with base_engine.begin() as connection:
            connection.execute(CreateSchema(schema))
    except Exception:
        pytest.fail(
            "Could not create a fresh schema in the disposable PostgreSQL database.", pytrace=False
        )
    finally:
        base_engine.dispose()
    isolated = database.update_query_dict({"options": f"-csearch_path={schema}"})
    private_url = isolated.render_as_string(hide_password=False)
    migration_engine = make_engine(private_url)
    try:
        config = Config(str(project_root / "alembic.ini"))
        with migration_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    except Exception:
        pytest.fail("Alembic migration failed in the isolated test schema.", pytrace=False)
    finally:
        migration_engine.dispose()
    return private_url


def _storage_environment(settings: Settings) -> dict[str, str]:
    """Object-storage settings for the worker; empty for the default local backend."""
    if settings.storage_backend != "s3":
        return {}
    secret, key = settings.s3_secret_access_key, settings.s3_access_key_id
    return {
        "STUDIO_STORAGE_BACKEND": "s3",
        "STUDIO_S3_BUCKET": settings.s3_bucket,
        "STUDIO_S3_ENDPOINT_URL": settings.s3_endpoint_url or "",
        "STUDIO_S3_REGION": settings.s3_region,
        "STUDIO_S3_PATH_STYLE": "true" if settings.s3_path_style else "false",
        "STUDIO_S3_PREFIX": settings.s3_prefix,
        **({"STUDIO_S3_ACCESS_KEY_ID": key.get_secret_value()} if key else {}),
        **({"STUDIO_S3_SECRET_ACCESS_KEY": secret.get_secret_value()} if secret else {}),
    }


def _worker_environment(settings: Settings, project_root: Path) -> dict[str, str]:
    __tracebackhide__ = True
    # Neither .env nor inherited STUDIO_* values override this test's isolation.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("STUDIO_")}
    environment.update(
        {
            "STUDIO_DATABASE_URL": settings.database_url.get_secret_value(),
            "STUDIO_REDIS_URL": settings.redis_url.get_secret_value(),
            "STUDIO_LOCAL_API_TOKEN": settings.local_api_token.get_secret_value(),
            "STUDIO_SESSION_SECRET": settings.session_secret.get_secret_value(),
            "STUDIO_LOCAL_USER_ID": str(settings.local_user_id),
            "STUDIO_STORAGE_ROOT": str(settings.storage_root),
            "STUDIO_ALLOWED_HOSTS": json.dumps(settings.allowed_hosts),
            "STUDIO_ALLOWED_ORIGINS": json.dumps(settings.allowed_origins),
            "STUDIO_FFMPEG_PATH": settings.ffmpeg_path,
            "STUDIO_FFPROBE_PATH": settings.ffprobe_path,
            "STUDIO_MAX_UPLOAD_BYTES": str(settings.max_upload_bytes),
            "STUDIO_MEDIA_TIMEOUT_SECONDS": str(settings.media_timeout_seconds),
            "STUDIO_JOB_LEASE_SECONDS": str(settings.job_lease_seconds),
            "STUDIO_BROKER_VISIBILITY_TIMEOUT": str(settings.broker_visibility_timeout),
            "STUDIO_ASR_MODEL_PATH": str(settings.asr_model_path),
            "STUDIO_ASR_TIMEOUT_SECONDS": str(settings.asr_timeout_seconds),
            "STUDIO_ASR_CPU_THREADS": str(settings.asr_cpu_threads),
            "STUDIO_ANALYSIS_TIMEOUT_SECONDS": str(settings.analysis_timeout_seconds),
            "STUDIO_RENDER_TIMEOUT_SECONDS": str(settings.render_timeout_seconds),
            "STUDIO_JOB_TIMEOUT_SECONDS": str(settings.job_timeout_seconds),
            "STUDIO_LLM_PROVIDER": "disabled",
            "STUDIO_DISPATCHER_ENABLED": "false",
            "STUDIO_TEST_MODE": "false",
            "PYTHONPATH": str(project_root),
            "PYTHONDONTWRITEBYTECODE": "1",
            **_storage_environment(settings),
            "PYTHONUNBUFFERED": "1",
        }
    )
    return environment


def _log_redactions(environment: dict[str, str]) -> list[str]:
    __tracebackhide__ = True
    redactions = [
        environment[name]
        for name in (
            "STUDIO_DATABASE_URL",
            "STUDIO_REDIS_URL",
            "STUDIO_LOCAL_API_TOKEN",
            "STUDIO_SESSION_SECRET",
        )
    ]
    database = make_url(environment["STUDIO_DATABASE_URL"])
    broker = urlsplit(environment["STUDIO_REDIS_URL"])
    for password in (database.password, broker.password):
        if password:
            redactions.extend((password, unquote(password)))
    return sorted(set(redactions), key=len, reverse=True)


@contextmanager
def _real_worker(celery, settings, project_root, tmp_path, queue, hostname):
    __tracebackhide__ = True
    environment = _worker_environment(settings, project_root)
    redactions = _log_redactions(environment)
    arguments = [
        sys.executable,
        "-m",
        "celery",
        "-A",
        "workers.celery_app:app",
        "worker",
        "--pool=solo",
        "--concurrency=1",
        "--prefetch-multiplier=1",
        f"--queues={queue}",
        f"--hostname={hostname}",
        "--loglevel=ERROR",
        "--without-gossip",
        "--without-mingle",
    ]
    process = subprocess.Popen(
        arguments,
        cwd=project_root,
        env=environment,
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        start_new_session=os.name != "nt",
    )

    def store_sanitized_output():
        descriptor = os.open(
            tmp_path / "celery-worker.sanitized.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            for line in process.stdout:
                for private in redactions:
                    line = line.replace(private, "[REDACTED]")
                stream.write(line)

    reader = threading.Thread(target=store_sanitized_output, daemon=True)
    reader.start()
    try:
        deadline = time.monotonic() + 30
        ready = False
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail(
                    "Isolated Celery worker exited before readiness; private log retained locally.",
                    pytrace=False,
                )
            try:
                replies = celery.control.ping(destination=[hostname], timeout=1)
                ready = any(reply.get(hostname, {}).get("ok") == "pong" for reply in replies)
            except Exception:
                ready = False
            if ready:
                break
            time.sleep(0.2)
        if not ready:
            pytest.fail(
                "Isolated Celery worker did not become ready within 30 seconds.", pytrace=False
            )
        yield process
    finally:
        if process.poll() is None:
            try:
                celery.control.broadcast("shutdown", destination=[hostname])
            except Exception:
                pass
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        reader.join(timeout=5)
        if process.stdout is not None:
            process.stdout.close()


def _synthetic_video(ffmpeg: str, destination: Path) -> bytes:
    command_line = [
        ffmpeg,
        "-hide_banner",
        "-v",
        "error",
        "-nostdin",
        "-n",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x180:rate=24:duration=1.2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=1.2",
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
    ]
    result = subprocess.run(command_line, shell=False, capture_output=True, timeout=30, check=False)
    if result.returncode:
        pytest.fail("Could not generate the synthetic FFmpeg fixture.", pytrace=False)
    return destination.read_bytes()


def _new_project_and_job(client, auth, content: bytes, key: str):
    project = client.post(
        "/v1/projects", headers=auth, json={"title": "Synthetic queue integration"}
    )
    assert project.status_code == 201
    project_id = project.json()["id"]
    upload = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        files={"file": ("synthetic.mp4", content, "video/mp4")},
        data={"authorized": "true"},
    )
    assert upload.status_code == 201
    assert upload.json()["status"] == "QUARANTINED"
    queued = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        headers=auth | {"Idempotency-Key": key},
        json={"video_id": upload.json()["id"]},
    )
    assert queued.status_code == 202
    assert queued.json()["status"] == "PENDING"
    return upload.json()["id"], queued.json()["id"]


def _wait_terminal(client, auth, job_id, process):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        assert process.poll() is None, "Isolated Celery worker stopped unexpectedly"
        response = client.get(f"/v1/jobs/{job_id}", headers=auth)
        assert response.status_code == 200
        snapshot = response.json()
        if snapshot["status"] in {"COMPLETED", "FAILED"}:
            return snapshot
        time.sleep(0.2)
    pytest.fail("Real media job did not reach a terminal state within 60 seconds.", pytrace=False)


def _wait_consumed(celery, hostname, minimum_count: int):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            stats = celery.control.inspect(destination=[hostname], timeout=1).stats() or {}
        except Exception:
            stats = {}
        total = stats.get(hostname, {}).get("total", {}).get("studio.ingest", 0)
        if total >= minimum_count:
            return
        time.sleep(0.2)
    pytest.fail("The isolated worker did not confirm consuming duplicate delivery.", pytrace=False)


def _source_checksum(application, video_id):
    with application.state.session_factory() as session:
        video = session.get(Video, UUID(video_id))
        source = application.state.storage.resolve(video.storage_key)
        return hashlib.sha256(source.read_bytes()).hexdigest(), video.checksum


def test_real_queue_http_ingest_duplicate_and_corrupt_isolation(tmp_path):
    __tracebackhide__ = True
    database, redis_url, ffmpeg, ffprobe = _opt_in()
    project_root = Path(__file__).resolve().parents[2]
    identifier = uuid4().hex
    private_url = _migrate_isolated_schema(database, f"studio_queue_{identifier}", project_root)
    settings = Settings(
        database_url=private_url,
        redis_url=redis_url,
        local_api_token=secrets.token_urlsafe(48),
        session_secret=secrets.token_urlsafe(48),
        local_user_id=uuid4(),
        storage_root=tmp_path / "media",
        allowed_hosts=["testserver"],
        allowed_origins=["http://testserver"],
        ffmpeg_path=ffmpeg,
        ffprobe_path=ffprobe,
        max_upload_bytes=10 * 1024**2,
        media_timeout_seconds=30,
        job_lease_seconds=60,
        broker_visibility_timeout=900,
        dispatcher_enabled=False,
        test_mode=False,
        _env_file=None,
    )
    queue, hostname = f"studio_test_{identifier}", f"studio-test-{identifier}@isolated"
    celery = Celery(f"studio-integration-{identifier}", broker=redis_url, set_as_current=False)
    celery.conf.update(
        task_serializer="json",
        accept_content=["json"],
        task_ignore_result=True,
        task_publish_retry=False,
        broker_connection_timeout=3,
        broker_transport_options={"visibility_timeout": 900},
    )

    def publish(job_id: str):
        celery.send_task("studio.ingest", args=[job_id], queue=queue)

    application = create_app(settings, publisher=publish)
    auth = {"Authorization": f"Bearer {settings.local_api_token.get_secret_value()}"}
    fixture = _synthetic_video(ffmpeg, tmp_path / "synthetic.mp4")
    original_hash = hashlib.sha256(fixture).hexdigest()
    try:
        with TestClient(application) as client:
            with _real_worker(celery, settings, project_root, tmp_path, queue, hostname) as process:
                assert client.get("/health/ready").status_code == 200
                video_id, job_id = _new_project_and_job(
                    client, auth, fixture, f"first-{identifier}"
                )
                assert application.state.dispatcher.tick() == 1
                completed = _wait_terminal(client, auth, job_id, process)
                assert completed["status"] == "COMPLETED"
                assert completed["progress"] == 100
                assert {artifact["kind"] for artifact in completed["artifacts"]} == {
                    "AUDIO",
                    "PROXY",
                }
                original_artifacts = {artifact["id"] for artifact in completed["artifacts"]}
                for artifact in completed["artifacts"]:
                    assert client.get(artifact["content_url"]).status_code == 401
                    ranged = client.get(
                        artifact["content_url"], headers=auth | {"Range": "bytes=0-31"}
                    )
                    assert ranged.status_code == 206
                    assert len(ranged.content) == 32
                    assert ranged.headers["content-range"].startswith("bytes 0-31/")
                assert _source_checksum(application, video_id) == (original_hash, original_hash)
                with application.state.session_factory() as session:
                    event = session.scalar(
                        select(OutboxEvent).where(OutboxEvent.job_id == UUID(job_id))
                    )
                    assert event.status == "PUBLISHED"
                publish(job_id)
                _wait_consumed(celery, hostname, 2)
                after_duplicate = client.get(f"/v1/jobs/{job_id}", headers=auth).json()
                assert {
                    artifact["id"] for artifact in after_duplicate["artifacts"]
                } == original_artifacts
                with application.state.session_factory() as session:
                    assert session.get(ProcessingJob, UUID(job_id)).attempts == 1
                    assert (
                        session.scalar(
                            select(func.count())
                            .select_from(MediaArtifact)
                            .where(MediaArtifact.job_id == UUID(job_id))
                        )
                        == 2
                    )
                    assert (
                        session.scalar(
                            select(func.count())
                            .select_from(JobEvent)
                            .where(JobEvent.job_id == UUID(job_id), JobEvent.kind == "COMPLETED")
                        )
                        == 1
                    )
                broken = b"\x00\x00\x00\x18ftypisom" + bytes(24)
                broken_video_id, broken_job_id = _new_project_and_job(
                    client, auth, broken, f"broken-{identifier}"
                )
                other_video_id, other_job_id = _new_project_and_job(
                    client, auth, fixture, f"other-{identifier}"
                )
                assert application.state.dispatcher.tick() == 2
                failed = _wait_terminal(client, auth, broken_job_id, process)
                independent = _wait_terminal(client, auth, other_job_id, process)
                assert failed["status"] == "FAILED"
                assert failed["error"]["code"] == "MEDIA_PROBE_FAILED"
                assert failed["artifacts"] == []
                assert independent["status"] == "COMPLETED" and independent["progress"] == 100
                assert len(independent["artifacts"]) == 2
                broken_hash = hashlib.sha256(broken).hexdigest()
                assert _source_checksum(application, broken_video_id) == (broken_hash, broken_hash)
                assert _source_checksum(application, other_video_id) == (
                    original_hash,
                    original_hash,
                )
                assert _source_checksum(application, video_id) == (original_hash, original_hash)
                assert (
                    hashlib.sha256((tmp_path / "synthetic.mp4").read_bytes()).hexdigest()
                    == original_hash
                )
    finally:
        application.state.engine.dispose()
        celery.close()
