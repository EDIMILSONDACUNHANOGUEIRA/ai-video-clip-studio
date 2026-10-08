import io
import socket
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from yt_dlp.networking.exceptions import TransportError

from backend.core.errors import DomainError
from backend.models import JobStep, ProcessingJob, Video, utcnow
from backend.services.imports import canonical_video_url
from storage import LocalStorageProvider, StorageProvider
from workers.downloads.network import BoundedBody, public_target
from workers.queue import create_celery, task_for_pipeline
from workers.tasks.download import process_download_job


@pytest.mark.parametrize(
    "url",
    [
        "http://www.youtube.com/watch?v=abcdefghijk",
        "https://127.0.0.1/x",
        "https://localhost/x",
        "https://youtube.com.evil.example/watch?v=abcdefghijk",
        "https://user:secret@youtube.com/watch?v=abcdefghijk",
        "https://youtube.com:8443/watch?v=abcdefghijk",
        "file:///etc/passwd",
        "https://youtube.com/playlist?list=x",
        "https://youtube.com/watch?v=bad",
        "https://youtube.com/watch?v=abcdefghijk&v=12345678901",
        "https://vimeo.com/private/123",
    ],
)
def test_invalid_or_private_url_rejected(url):
    with pytest.raises(DomainError):
        canonical_video_url(url)


def test_tracking_parameters_not_persisted():
    assert (
        canonical_video_url("https://youtu.be/abcdefghijk?si=private-tracker&t=30")
        == "https://www.youtube.com/watch?v=abcdefghijk"
    )
    assert (
        canonical_video_url("https://player.vimeo.com/video/123456?tracking=x")
        == "https://vimeo.com/123456"
    )


def test_global_import_switch_rejects_new_jobs_without_side_effects(client,auth,project_id,application):
    application.state.settings.video_imports_enabled = False
    response=import_job(client,auth,project_id)
    assert response.status_code==409 and response.json()["error"]["code"]=="VIDEO_IMPORTS_DISABLED"
    with application.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Video))==0
        assert session.scalar(select(func.count()).select_from(ProcessingJob))==0


def test_global_import_switch_stops_already_queued_job(client,auth,project_id,application):
    response=import_job(client,auth,project_id)
    application.state.settings.video_imports_enabled = False
    def forbidden(*args):
        raise AssertionError("Downloader must not execute while disabled")
    process_download_job(UUID(response.json()["id"]),application.state.settings,
                         session_factory=application.state.session_factory,downloader=forbidden)
    with application.state.session_factory() as session:
        job=session.get(ProcessingJob,UUID(response.json()["id"]))
        assert job.status=="FAILED" and job.error_code=="VIDEO_IMPORTS_DISABLED"
        assert job.error_message == "A importação por link está desativada nesta instalação."


def import_job(client, auth, project_id, key="import-fixture", url="https://youtu.be/abcdefghijk"):
    return client.post(
        f"/v1/projects/{project_id}/video-imports",
        headers={**auth, "Idempotency-Key": key},
        json={"url": url, "authorized": True},
    )


def test_import_requires_auth_authorization_and_is_idempotent(
    client, auth, project_id, application
):
    path = f"/v1/projects/{project_id}/video-imports"
    assert client.post(path, json={"url": "https://youtu.be/abcdefghijk"}).status_code == 401
    assert (
        client.post(
            path,
            headers={**auth, "Idempotency-Key": "x"},
            json={"url": "https://youtu.be/abcdefghijk", "authorized": False},
        ).status_code
        == 422
    )
    first = import_job(client, auth, project_id)
    second = import_job(client, auth, project_id)
    assert first.status_code == second.status_code == 202
    assert first.json()["task_id"] == second.json()["task_id"] == first.json()["id"]
    assert first.json()["video"]["upload_complete"] is False
    assert "source_url" not in first.text
    assert (
        import_job(client, auth, project_id, url="https://youtu.be/12345678901").status_code == 409
    )
    with application.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Video)) == 1
        assert session.scalar(select(func.count()).select_from(ProcessingJob)) == 1


def test_import_ownership_and_quota(client, auth, project_id, settings):
    assert import_job(client, auth, str(uuid4())).status_code == 404
    settings.max_pending_jobs = 1
    assert import_job(client, auth, project_id).status_code == 202
    assert import_job(client, auth, project_id, key="second").status_code == 429
    assert len(client.get(f"/v1/projects/{project_id}/videos", headers=auth).json()) == 1


def test_worker_publishes_once_and_source_stays_quarantined(
    client, auth, project_id, application, settings, mp4_header
):
    response = import_job(client, auth, project_id).json()
    job_id = response["task_id"]
    blocked = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        headers={**auth, "Idempotency-Key": "too-early"},
        json={"video_id": response["video_id"], "pipeline": "clips"},
    )
    assert blocked.status_code == 409
    calls = []

    def downloader(payload, timeout, progress, cancelled):
        from pathlib import Path

        calls.append(payload)
        assert "secret" not in str(payload)
        (Path(payload["workspace"]) / "download.mp4").write_bytes(mp4_header)
        progress(80)

    for _ in range(2):
        process_download_job(
            job_id,
            settings,
            session_factory=application.state.session_factory,
            downloader=downloader,
        )
    assert len(calls) == 1
    state = client.get(f"/v1/jobs/{job_id}", headers=auth).json()
    assert state["status"] == "COMPLETED" and state["progress"] == 100
    video = client.get(f"/v1/projects/{project_id}/videos", headers=auth).json()[0]
    assert video["upload_complete"] is True and video["status"] == "QUARANTINED"
    with application.state.session_factory() as session:
        source = session.get(Video, UUID(video["id"]))
        assert application.state.storage.resolve(source.storage_key).read_bytes() == mp4_header


def test_expired_download_cannot_publish(
    client, auth, project_id, application, settings, mp4_header
):
    job_id = import_job(client, auth, project_id).json()["id"]
    jobs = application.state.jobs
    claim = jobs.claim(job_id)
    with application.state.session_factory.begin() as session:
        session.scalar(select(JobStep).where(JobStep.job_id == UUID(job_id))).lease_expires_at = (
            utcnow() - timedelta(seconds=1)
        )
    stored = application.state.storage.put("fixture/download.mp4", io.BytesIO(mp4_header), 4096)
    assert jobs.complete_import(job_id, claim.token, stored) is False
    assert jobs.reconcile_expired() == 1
    assert client.get(f"/v1/jobs/{job_id}", headers=auth).json()["status"] == "PENDING"
    assert (
        client.get(f"/v1/projects/{project_id}/videos", headers=auth).json()[0]["upload_complete"]
        is False
    )


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "192.168.0.1",
        "0.0.0.0",
        "::1",
        "fc00::1",
        "::ffff:127.0.0.1",
    ],
)
def test_every_network_target_rejects_private_addresses(monkeypatch, ip):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
        ],
    )
    with pytest.raises(TransportError, match="NETWORK_TARGET_DENIED"):
        public_target("https://public.example/media.mp4")


def test_transport_pins_public_resolution_and_rejects_mixed_dns(monkeypatch):
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: addresses)
    assert public_target("https://public.example/media")[2] == addresses[0]
    addresses.append((socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)))
    with pytest.raises(TransportError):
        public_target("https://public.example/media")


def test_body_enforces_actual_bytes():
    connection = type("Connection", (), {"close": lambda self: None})()
    body = BoundedBody(io.BytesIO(b"abcdefgh"), connection, [4])
    with pytest.raises(TransportError, match="DOWNLOAD_TOO_LARGE"):
        body.read(8)


def test_storage_contract_is_immutable_and_hash_checked(tmp_path):
    with pytest.raises(TypeError):
        StorageProvider()
    store = LocalStorageProvider(tmp_path)
    item = store.put("fixture/video.mp4", io.BytesIO(b"fixture"), 100)
    assert isinstance(store, StorageProvider) and store.stat(item.key) == item
    with store.open(item.key) as source:
        assert source.read() == b"fixture"


def test_queue_routes(settings):
    app = create_celery(settings)
    assert app.amqp.router.route({}, "studio.rendering")["queue"].name == "cpu"
    assert app.amqp.router.route({}, "studio.scoring")["queue"].name == "cpu-light"
    assert app.amqp.router.route({}, "studio.llm.summarize")["queue"].name == "cpu-light"
    assert app.amqp.router.route({}, "studio.reframing.face")["queue"].name == "cpu"
    assert app.amqp.router.route({}, "studio.download_video")["queue"].name == "io"
    assert task_for_pipeline("download") == "studio.download_video"
    assert task_for_pipeline("analysis") == "studio.scoring"


def test_subprocess_environment_has_isolated_home_and_no_credentials(monkeypatch, tmp_path):
    import threading

    from workers.tasks.download import run_download

    captured = {}

    class Process:
        def __init__(self, *args, **kwargs):
            captured.update(kwargs)
            self.stdin = io.StringIO()
            self.stdout = io.StringIO('{"type":"complete"}\n')
            self.returncode = 0

        def poll(self):
            return 0

    monkeypatch.setenv("STUDIO_LOCAL_API_TOKEN", "fictitious-secret-do-not-inherit")
    monkeypatch.setenv("CLOUD_API_KEY", "fictitious-cloud-secret")
    monkeypatch.setattr("workers.tasks.download.subprocess.Popen", Process)
    assert run_download({"workspace": str(tmp_path)}, 10, lambda _: None, threading.Event()) is None
    assert captured["env"]["HOME"] == str(tmp_path)
    assert "STUDIO_LOCAL_API_TOKEN" not in captured["env"]
    assert "CLOUD_API_KEY" not in captured["env"]


def test_subprocess_deadline_terminates_process_group(monkeypatch, tmp_path):
    import threading

    from workers.tasks.download import run_download

    killed = []

    class Process:
        stdin = io.StringIO()
        stdout = io.StringIO("")

        def poll(self):
            return None

    monkeypatch.setattr("workers.tasks.download.subprocess.Popen", lambda *a, **k: Process())
    monkeypatch.setattr(
        "workers.tasks.download._terminate_group", lambda process: killed.append(process)
    )
    clock = iter([0, 100])
    monkeypatch.setattr("workers.tasks.download.time.monotonic", lambda: next(clock))
    assert (
        run_download({"workspace": str(tmp_path)}, 10, lambda _: None, threading.Event())
        == "DOWNLOAD_TIMEOUT"
    )
    assert len(killed) == 1


def test_redirect_to_internal_address_is_blocked_before_connecting(monkeypatch):
    from yt_dlp.networking.common import Request

    from workers.downloads.network import PublicHTTPSRH

    connected = []

    def resolve(host, *args, **kwargs):
        ip = "8.8.8.8" if host == "public.example" else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]

    class Connection:
        def __init__(self, host, address, timeout):
            connected.append(host)

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return self

        status = 302

        def getheader(self, name, default=None):
            return "https://127.0.0.1/admin"

        def close(self):
            pass

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr("workers.downloads.network.PinnedHTTPSConnection", Connection)
    handler = PublicHTTPSRH(logger=object())
    with pytest.raises(TransportError, match="NETWORK_TARGET_DENIED"):
        handler.send(Request("https://public.example/video"))
    assert connected == ["public.example"]
