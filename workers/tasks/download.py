import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from backend.core.database import make_engine, make_session_factory
from backend.models import ProcessingJob
from backend.services.jobs import JobService
from storage import create_storage
from workers.rendering.media import _terminate_group


def run_download(payload, timeout, progress, cancelled):
    """Hard deadline includes extraction, JavaScript challenges and FFmpeg merging."""
    flags = (
        {"start_new_session": True}
        if os.name != "nt"
        else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.upper()
        in {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "TMPDIR",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "LANG",
        }
    }
    environment["PYTHONUNBUFFERED"] = "1"
    # Runtime discovery gets an isolated home; no personal configuration is read.
    environment["HOME"] = payload["workspace"]
    if os.name == "nt":
        environment["USERPROFILE"] = payload["workspace"]
    process = subprocess.Popen(
        [sys.executable, "-m", "workers.downloads.runner"],
        cwd=Path(__file__).resolve().parents[2],
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        **flags,
    )
    messages = queue.Queue(maxsize=64)

    def read():
        while line := process.stdout.readline(4096):
            try:
                message = json.loads(line)
                messages.put_nowait(message)
            except (ValueError, queue.Full):
                pass

    reader = threading.Thread(target=read, daemon=True)
    deadline = time.monotonic() + timeout
    completed = False
    code = "VIDEO_DOWNLOAD_FAILED"
    try:
        process.stdin.write(json.dumps(payload) + "\n")
        process.stdin.close()
        reader.start()
        while True:
            if cancelled.is_set():
                return "LEASE_LOST"
            if time.monotonic() > deadline:
                return "DOWNLOAD_TIMEOUT"
            try:
                message = messages.get(timeout=0.2)
                if message.get("type") == "progress":
                    percent = message.get("percent")
                    if type(percent) is int and 0 <= percent < 100:
                        progress(percent)
                elif message.get("type") == "complete":
                    completed = True
                elif message.get("type") == "error":
                    allowed = {
                        "DOWNLOAD_TOO_LARGE",
                        "DOWNLOAD_DURATION_LIMIT",
                        "LIVE_NOT_SUPPORTED",
                        "NETWORK_TARGET_DENIED",
                        "DOWNLOAD_REDIRECT_DENIED",
                        "VIDEO_DOWNLOAD_FAILED",
                    }
                    code = message.get("code") if message.get("code") in allowed else code
            except queue.Empty:
                pass
            if process.poll() is not None and not reader.is_alive() and messages.empty():
                return None if process.returncode == 0 and completed else code
    finally:
        _terminate_group(process)
        reader.join(timeout=2) if reader.ident else None
        process.stdout.close()


REMOTE_CODES = {"DOWNLOAD_TOO_LARGE", "DOWNLOAD_DURATION_LIMIT", "LIVE_NOT_SUPPORTED", "NETWORK_TARGET_DENIED",
                "DOWNLOAD_REDIRECT_DENIED", "VIDEO_DOWNLOAD_FAILED", "DOWNLOAD_TIMEOUT"}


def remote_download(payload, timeout, progress, cancelled, *, base_url, token, connect=None):
    """The same contract as ``run_download``, served by the isolated fetcher (workers/downloads/
    fetcher.py): this worker keeps the database and storage work and never parses the untrusted pages
    itself. The file is accepted only with the size and SHA-256 the fetcher announced."""
    import hashlib
    import http.client
    from urllib.parse import urlsplit

    target = urlsplit(base_url)
    connect = connect or (lambda: http.client.HTTPConnection(target.hostname, target.port or 80, timeout=30))
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    body = json.dumps({"url": payload["url"], "max_bytes": payload["max_bytes"], "max_duration": payload["max_duration"],
                       "socket_timeout": payload["socket_timeout"], "timeout": int(timeout)})
    deadline = time.monotonic() + timeout + 30
    connection = connect()
    result = None
    try:
        connection.request("POST", "/fetch", body=body, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            return "VIDEO_DOWNLOAD_FAILED"  # busy, refused or misconfigured: retried later
        while result is None:
            if cancelled.is_set():
                return "LEASE_LOST"  # closing the connection stops the fetcher
            if time.monotonic() > deadline:
                return "DOWNLOAD_TIMEOUT"
            line = response.readline(4096)
            if not line:
                return "VIDEO_DOWNLOAD_FAILED"
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get("type") == "progress" and type(message.get("percent")) is int and 0 <= message["percent"] < 100:
                progress(message["percent"])
            elif message.get("type") == "result":
                result = message
    except OSError:
        return "VIDEO_DOWNLOAD_FAILED"
    finally:
        connection.close()
    if result.get("code") is not None:
        return result["code"] if result["code"] in REMOTE_CODES else "VIDEO_DOWNLOAD_FAILED"
    identifier, size, expected = result.get("file"), result.get("bytes"), result.get("sha256")
    if (not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier) or type(size) is not int
            or not 0 < size <= payload["max_bytes"] or not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected)):
        return "VIDEO_DOWNLOAD_FAILED"
    destination = Path(payload["workspace"]) / "download.mp4"
    connection = connect()
    try:
        connection.request("GET", f"/files/{identifier}", headers={"Authorization": f"Bearer {token}"})
        response = connection.getresponse()
        if response.status != 200:
            return "VIDEO_DOWNLOAD_FAILED"
        digest, received = hashlib.sha256(), 0
        with destination.open("xb") as stream:
            while block := response.read(1024 * 1024):
                if cancelled.is_set():
                    raise InterruptedError
                received += len(block)
                if received > size or time.monotonic() > deadline:
                    raise InterruptedError
                digest.update(block)
                stream.write(block)
        if received != size or digest.hexdigest() != expected:
            raise InterruptedError
    except (OSError, InterruptedError):
        destination.unlink(missing_ok=True)
        return "LEASE_LOST" if cancelled.is_set() else "VIDEO_DOWNLOAD_FAILED"
    finally:
        connection.close()
    return None


def default_downloader(settings):
    if not settings.download_fetcher_url:
        return run_download
    import functools

    return functools.partial(remote_download, base_url=settings.download_fetcher_url,
                             token=settings.download_fetcher_token.get_secret_value())


def process_download_job(job_id, settings, *, session_factory=None, downloader=None):
    downloader = downloader or default_downloader(settings)
    engine = None
    stopped, lost = threading.Event(), threading.Event()
    heartbeat_thread = None
    try:
        if session_factory is None:
            engine = make_engine(settings.database_url.get_secret_value())
            session_factory = make_session_factory(engine, settings=settings)
        jobs = JobService(session_factory, settings)
        claim = jobs.claim(job_id)
        if claim is None:
            return

        def heartbeat():
            while not stopped.wait(max(1, settings.job_lease_seconds / 3)):
                try:
                    if not jobs.heartbeat(claim.job_id, claim.token):
                        lost.set()
                        return
                except Exception:
                    lost.set()
                    return

        heartbeat_thread = threading.Thread(target=heartbeat, daemon=True)
        heartbeat_thread.start()
        with session_factory() as session:
            configuration = dict(session.get(ProcessingJob, claim.job_id).configuration)
        if configuration.get("pipeline") != "download":
            jobs.fail(claim.job_id, claim.token, "INVALID_IMPORT", retryable=False)
            return
        if not settings.video_imports_enabled:
            jobs.fail(claim.job_id, claim.token, "VIDEO_IMPORTS_DISABLED", retryable=False)
            return
        storage = create_storage(settings)
        workspace = storage.attempt_directory(
            str(claim.project_id), str(claim.job_id), str(claim.token)
        )

        def progress(percent):
            if not jobs.checkpoint(
                claim.job_id,
                claim.token,
                {"phase": "DOWNLOADING"},
                progress=percent,
                stage="DOWNLOADING",
                status="DOWNLOADING",
            ):
                lost.set()

        progress(5)
        payload = {
            "url": configuration["source_url"],
            "workspace": str(workspace),
            "max_bytes": settings.max_upload_bytes,
            "max_duration": settings.max_duration_seconds,
            "socket_timeout": settings.download_socket_timeout,
            "ffmpeg_path": settings.ffmpeg_path,
            "node_path": settings.download_node_path,
        }
        code = downloader(
            payload,
            min(settings.download_timeout_seconds, settings.execution_timeout - 15),
            progress,
            lost,
        )
        if lost.is_set() or code == "LEASE_LOST":
            return
        if code:
            jobs.fail(
                claim.job_id,
                claim.token,
                code,
                retryable=code in {"VIDEO_DOWNLOAD_FAILED", "DOWNLOAD_TIMEOUT"},
            )
            return
        progress(95)
        if lost.is_set():
            return
        key = jobs.record_storage_key(claim.job_id, claim.token, f"sources/{claim.video_id.hex}/{claim.token.hex}.mp4")
        if not key:
            return
        stored = storage.copy_from(
            key,
            workspace / "download.mp4",
            settings.max_upload_bytes,
        )
        jobs.complete_import(claim.job_id, claim.token, stored)
    except Exception:
        # No raw extractor, filesystem, database or subprocess error enters Celery logs.
        if "claim" in locals() and claim is not None:
            try:
                jobs.fail(claim.job_id, claim.token, "IMPORT_STORAGE_FAILED", retryable=True)
            except Exception:
                pass  # Durable lease reconciliation recovers this job.
    finally:
        stopped.set()
        if heartbeat_thread is not None:
            heartbeat_thread.join(timeout=2)
        if "claim" in locals() and claim is not None:
            try:
                jobs.acknowledge_cancel(claim.job_id, claim.token)
            except Exception:
                pass
        if engine is not None:
            engine.dispose()
