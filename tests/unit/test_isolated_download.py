"""Isolated link downloads (docs/SECURITY.md): the fetcher service runs yt-dlp without credentials and
the download worker accepts the file only with the announced size and SHA-256. The fetcher runs here as
a real HTTP server on loopback; only the yt-dlp step is replaced."""

import hashlib
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from workers.downloads.fetcher import Fetcher, FetcherSettings, handler_for
from workers.tasks.download import default_downloader, remote_download

TOKEN = "fixture-fetcher-token-0123456789abcdef"
URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
VIDEO = b"\x00\x00\x00\x18ftypmp42" + b"fictitious media " * 1000


class Runner:
    """Stands in for run_download: writes the file, reports progress, honours cancellation."""

    def __init__(self, code=None, block=False):
        self.code, self.block, self.payloads, self.cancelled = code, block, [], None

    def __call__(self, payload, timeout, progress, cancelled):
        self.payloads.append(payload)
        self.cancelled = cancelled
        progress(10)
        if self.block:
            while not cancelled.is_set():
                progress(20)  # writes fail once the worker closed the connection
                time.sleep(0.02)
            return "LEASE_LOST"
        if self.code:
            return self.code
        (Path(payload["workspace"]) / "download.mp4").write_bytes(VIDEO)
        progress(90)
        return None


@pytest.fixture
def fetcher(tmp_path):
    started = []

    def start(runner, **extra):
        settings = FetcherSettings(fetcher_token=TOKEN, fetcher_workdir=tmp_path / "fetch", **extra)
        service = Fetcher(settings, runner=runner)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(service))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append(server)
        return service, f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in started:
        server.shutdown()


def payload(tmp_path):
    workspace = tmp_path / "worker"
    workspace.mkdir(exist_ok=True)
    return {"url": URL, "workspace": str(workspace), "max_bytes": 1024 * 1024, "max_duration": 600, "socket_timeout": 15,
            "ffmpeg_path": "/should/not/be/used", "node_path": "/should/not/be/used"}


def test_the_file_arrives_with_its_announced_size_and_hash(fetcher, tmp_path):
    runner = Runner()
    service, base = fetcher(runner)
    seen = []
    code = remote_download(payload(tmp_path), 60, seen.append, threading.Event(), base_url=base, token=TOKEN)
    assert code is None and seen == [10, 90]
    assert (tmp_path / "worker" / "download.mp4").read_bytes() == VIDEO
    sent = runner.payloads[0]
    # The fetcher decides its own binaries and folder; the worker only sends validated values.
    assert sent["ffmpeg_path"] == "/usr/bin/ffmpeg" and sent["workspace"].startswith(str(tmp_path / "fetch"))
    for _ in range(100):  # the server deletes the file right after the last byte is sent
        if not any((tmp_path / "fetch").iterdir()):
            break
        time.sleep(0.02)
    assert not any((tmp_path / "fetch").iterdir())  # served once, then deleted


def test_wrong_token_busy_service_and_invalid_requests_are_refused(fetcher, tmp_path):
    service, base = fetcher(Runner())
    assert remote_download(payload(tmp_path), 60, lambda _: None, threading.Event(), base_url=base,
                           token="x" * 40) == "VIDEO_DOWNLOAD_FAILED"
    service.busy.acquire()
    try:
        assert remote_download(payload(tmp_path), 60, lambda _: None, threading.Event(), base_url=base,
                               token=TOKEN) == "VIDEO_DOWNLOAD_FAILED"
    finally:
        service.busy.release()
    for body in ({"url": "https://evil.example/video.mp4", "max_bytes": 1024, "max_duration": 1, "socket_timeout": 3,
                  "timeout": 10},
                 {"url": URL, "max_bytes": 1024, "max_duration": 1, "socket_timeout": 3, "timeout": 10, "ffmpeg_path": "/bin/sh"},
                 {"url": URL, "max_bytes": 10**12, "max_duration": 1, "socket_timeout": 3, "timeout": 10}):
        with pytest.raises(ValueError):
            service.request(body)


def test_download_errors_pass_through_with_known_codes_only(fetcher, tmp_path):
    _, base = fetcher(Runner(code="DOWNLOAD_TOO_LARGE"))
    assert remote_download(payload(tmp_path), 60, lambda _: None, threading.Event(), base_url=base,
                           token=TOKEN) == "DOWNLOAD_TOO_LARGE"
    _, other = fetcher(Runner(code="SOMETHING_WITH_A_PATH /etc/passwd"))
    assert remote_download(payload(tmp_path), 60, lambda _: None, threading.Event(), base_url=other,
                           token=TOKEN) == "VIDEO_DOWNLOAD_FAILED"


def test_cancelling_closes_the_stream_and_stops_the_fetcher(fetcher, tmp_path):
    runner = Runner(block=True)
    service, base = fetcher(runner)
    cancelled = threading.Event()
    code = remote_download(payload(tmp_path), 60, lambda _percent: cancelled.set(), cancelled, base_url=base, token=TOKEN)
    assert code == "LEASE_LOST"
    for _ in range(100):
        if runner.cancelled is not None and runner.cancelled.is_set() and not service.busy.locked():
            break
        time.sleep(0.05)
    assert runner.cancelled.is_set() and not service.busy.locked()
    assert not any((tmp_path / "fetch").iterdir())


def test_a_file_that_differs_from_the_announcement_is_discarded(fetcher, tmp_path, monkeypatch):
    service, base = fetcher(Runner())
    original = service.fetch

    def lying(request, write, cancelled):
        def tampered(message):
            if message.get("type") == "result" and message.get("sha256"):
                message = {**message, "sha256": hashlib.sha256(b"other").hexdigest()}
            write(message)
        original(request, tampered, cancelled)

    monkeypatch.setattr(service, "fetch", lying)
    assert remote_download(payload(tmp_path), 60, lambda _: None, threading.Event(), base_url=base,
                           token=TOKEN) == "VIDEO_DOWNLOAD_FAILED"
    assert not (tmp_path / "worker" / "download.mp4").exists()


def test_files_are_served_once_and_unclaimed_ones_expire(tmp_path):
    clock = [0.0]
    service = Fetcher(FetcherSettings(fetcher_token=TOKEN, fetcher_workdir=tmp_path / "fetch", fetcher_file_ttl_seconds=30),
                      runner=Runner(), clock=lambda: clock[0])
    results = []
    request = service.request({"url": URL, "max_bytes": 1024 * 1024, "max_duration": 600, "socket_timeout": 15,
                               "timeout": 60})
    service.fetch(request, results.append, threading.Event())
    identifier = results[-1]["file"]
    assert service.take("../" + identifier) is None
    folder, size = service.take(identifier)
    assert size == len(VIDEO) and service.take(identifier) is None
    service.fetch(request, results.append, threading.Event())
    clock[0] = 31
    service.sweep()
    assert service.take(results[-1]["file"]) is None and len(list((tmp_path / "fetch").iterdir())) == 1  # the taken one
    assert folder.exists()


def test_the_fetcher_has_no_credentials_and_the_worker_switches_only_when_configured(settings):
    assert not {"database_url", "redis_url", "session_secret", "s3_secret_access_key", "local_api_token"} & set(
        FetcherSettings.model_fields)
    from workers.tasks.download import run_download

    assert default_downloader(settings) is run_download
    configured = settings.model_copy(update={"download_fetcher_url": "http://download_fetcher:8090"})
    from pydantic import SecretStr

    configured = configured.model_copy(update={"download_fetcher_token": SecretStr(TOKEN)})
    chosen = default_downloader(configured)
    assert chosen.func is remote_download and chosen.keywords["base_url"] == "http://download_fetcher:8090"
    from backend.core.settings import Settings

    for url, token in (("https://download_fetcher:8090", TOKEN), ("http://download_fetcher:8090", "short"),
                       ("http://download_fetcher:8090/path", TOKEN)):
        with pytest.raises(ValueError):
            Settings(**{**settings.model_dump(), "download_fetcher_url": url, "download_fetcher_token": token,
                        "_env_file": None})
