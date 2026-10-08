"""Isolated link downloads (docs/SECURITY.md): ``python -m workers.downloads.fetcher``.

yt-dlp reads pages and media from the internet, the least trusted input of the system. With
``STUDIO_DOWNLOAD_FETCHER_URL`` set, the download worker no longer runs it itself: it asks this small
service, which runs in its own container with internet access and a work folder but without database,
broker or storage credentials, reachable only by the download worker over an internal network.

Protocol (one download at a time, bearer token on every request):

* ``POST /fetch`` with ``{url, max_bytes, max_duration, socket_timeout, timeout}``. The URL is checked
  again here (YouTube and Vimeo only). The answer is a stream of JSON lines: ``progress`` while the
  download runs, ``alive`` every few seconds, and one final ``result`` with an error code, or with the
  file id, size and SHA-256. Closing the connection cancels the download.
* ``GET /files/<id>`` streams the file once and deletes it. Unclaimed files expire.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import shutil
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.core.errors import DomainError
from backend.services.imports import canonical_video_url

ALLOWED_CODES = {"DOWNLOAD_TOO_LARGE", "DOWNLOAD_DURATION_LIMIT", "LIVE_NOT_SUPPORTED", "NETWORK_TARGET_DENIED",
                 "DOWNLOAD_REDIRECT_DENIED", "VIDEO_DOWNLOAD_FAILED", "DOWNLOAD_TIMEOUT"}
FILE_ID = re.compile(r"[0-9a-f]{32}")


class FetcherSettings(BaseSettings):
    """Only what downloading needs: no database, broker, storage or API credentials."""

    model_config = SettingsConfigDict(env_prefix="STUDIO_", env_file=None, extra="ignore", hide_input_in_errors=True)
    fetcher_token: SecretStr = Field(min_length=32, max_length=256)
    fetcher_port: int = Field(default=8090, ge=1024, le=65535)
    fetcher_workdir: Path = Path("/var/lib/studio/fetch")
    fetcher_file_ttl_seconds: int = Field(default=600, ge=30, le=3600)
    fetcher_max_bytes: int = Field(default=8 * 1024**3, ge=1024, le=16 * 1024**3)
    ffmpeg_path: str = "/usr/bin/ffmpeg"
    download_node_path: str = "/usr/local/bin/node"


def _bounded(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError
    return value


class Fetcher:
    def __init__(self, settings: FetcherSettings, runner=None, clock=time.monotonic):
        if runner is None:
            from workers.tasks.download import run_download as runner
        self.settings, self.runner, self.clock = settings, runner, clock
        self.busy = threading.Lock()
        self.files: dict[str, tuple[Path, int, float]] = {}
        self.files_lock = threading.Lock()
        settings.fetcher_workdir.mkdir(parents=True, exist_ok=True)

    def request(self, body: dict) -> dict:
        """The runner's payload, from validated values only; binaries come from this service."""
        if not isinstance(body, dict) or set(body) - {"url", "max_bytes", "max_duration", "socket_timeout", "timeout"}:
            raise ValueError
        try:
            url = canonical_video_url(body.get("url"))
        except DomainError:
            raise ValueError from None
        return {"url": url, "max_bytes": _bounded(body.get("max_bytes"), 1024, self.settings.fetcher_max_bytes),
                "max_duration": _bounded(body.get("max_duration"), 1, 14400),
                "socket_timeout": _bounded(body.get("socket_timeout"), 3, 60),
                "timeout": _bounded(body.get("timeout"), 10, 3600)}

    def fetch(self, request: dict, write, cancelled: threading.Event) -> None:
        workspace = Path(tempfile.mkdtemp(prefix="job-", dir=self.settings.fetcher_workdir))
        keep = False
        try:
            payload = {**{k: v for k, v in request.items() if k != "timeout"}, "workspace": str(workspace),
                       "ffmpeg_path": self.settings.ffmpeg_path, "node_path": self.settings.download_node_path}
            code = self.runner(payload, request["timeout"], lambda percent: write({"type": "progress", "percent": percent}),
                               cancelled)
            if cancelled.is_set():
                return
            if code:
                write({"type": "result", "code": code if code in ALLOWED_CODES else "VIDEO_DOWNLOAD_FAILED"})
                return
            target = workspace / "download.mp4"
            if not target.is_file() or target.is_symlink() or not 0 < target.stat().st_size <= request["max_bytes"]:
                write({"type": "result", "code": "VIDEO_DOWNLOAD_FAILED"})
                return
            digest = hashlib.sha256()
            with target.open("rb") as stream:
                while block := stream.read(1024 * 1024):
                    digest.update(block)
            identifier = uuid.uuid4().hex
            with self.files_lock:
                self.files[identifier] = (workspace, target.stat().st_size, self.clock())
            keep = True
            write({"type": "result", "code": None, "file": identifier, "bytes": target.stat().st_size,
                   "sha256": digest.hexdigest()})
        finally:
            if not keep:
                shutil.rmtree(workspace, ignore_errors=True)

    def take(self, identifier: str) -> tuple[Path, int] | None:
        """The file, once: the caller deletes it after streaming (``release``)."""
        self.sweep()
        if not FILE_ID.fullmatch(identifier or ""):
            return None
        with self.files_lock:
            entry = self.files.pop(identifier, None)
        return (entry[0], entry[1]) if entry else None

    def sweep(self) -> None:
        limit = self.clock() - self.settings.fetcher_file_ttl_seconds
        with self.files_lock:
            expired = [key for key, (_, _, created) in self.files.items() if created < limit]
            folders = [self.files.pop(key)[0] for key in expired]
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)


def handler_for(fetcher: Fetcher):
    token = fetcher.settings.fetcher_token.get_secret_value().encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"  # the stream ends when the connection closes

        def log_message(self, *_args):
            pass  # never log URLs

        def _authorized(self) -> bool:
            supplied = self.headers.get("Authorization", "")
            prefix, _, value = supplied.partition(" ")
            if prefix.lower() == "bearer" and hmac.compare_digest(value.encode("utf-8"), token):
                return True
            self._json(401, {"code": "FETCHER_UNAUTHORIZED"})
            return False

        def _json(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):  # noqa: N802 - http.server naming
            if self.path != "/fetch":
                self._json(404, {"code": "NOT_FOUND"})
                return
            if not self._authorized():
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192:
                    raise ValueError
                request = fetcher.request(json.loads(self.rfile.read(length)))
            except (ValueError, TypeError):
                self._json(422, {"code": "FETCH_REQUEST_INVALID"})
                return
            if not fetcher.busy.acquire(blocking=False):
                self._json(503, {"code": "FETCHER_BUSY"})
                return
            cancelled, write_lock, done = threading.Event(), threading.Lock(), threading.Event()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()

                def write(message):
                    with write_lock:
                        try:
                            self.wfile.write(json.dumps(message).encode() + b"\n")
                            self.wfile.flush()
                        except OSError:
                            cancelled.set()  # the download worker went away: stop

                def alive():
                    while not done.wait(5):
                        write({"type": "alive"})

                threading.Thread(target=alive, daemon=True).start()
                fetcher.fetch(request, write, cancelled)
            finally:
                done.set()
                fetcher.busy.release()

        def do_GET(self):  # noqa: N802
            match = re.fullmatch(r"/files/([0-9a-f]{32})", self.path)
            if not match:
                self._json(404, {"code": "NOT_FOUND"})
                return
            if not self._authorized():
                return
            entry = fetcher.take(match.group(1))
            if entry is None:
                self._json(404, {"code": "NOT_FOUND"})
                return
            folder, size = entry
            try:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                with (folder / "download.mp4").open("rb") as stream:
                    while block := stream.read(1024 * 1024):
                        self.wfile.write(block)
            except OSError:
                pass
            finally:
                shutil.rmtree(folder, ignore_errors=True)

    return Handler


def main() -> None:
    settings = FetcherSettings()
    server = ThreadingHTTPServer(("0.0.0.0", settings.fetcher_port), handler_for(Fetcher(settings)))  # noqa: S104
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
