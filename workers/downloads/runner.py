"""Disposable subprocess. stdin carries the URL; stdout carries sanitized progress only."""

import json
import sys
import time
from pathlib import Path

from yt_dlp import YoutubeDL
from yt_dlp.globals import all_plugins_loaded, plugin_dirs
from yt_dlp.utils import DownloadError

from backend.services.imports import canonical_video_url
from workers.downloads.network import PublicHTTPSRH


class SilentLogger:
    def debug(self, *_):
        pass

    def warning(self, *_):
        pass

    def error(self, *_):
        pass


class SafeYoutubeDL(YoutubeDL):
    def build_request_director(self, handlers, preferences=None):
        # No fallback transport can bypass IP validation.
        return super().build_request_director([PublicHTTPSRH])


def emit(kind, **values):
    print(json.dumps({"type": kind, **values}), flush=True)


def download(payload, *, factory=SafeYoutubeDL):
    plugin_dirs.value = []
    all_plugins_loaded.value = True
    url = canonical_video_url(payload["url"])
    workspace = Path(payload["workspace"]).resolve(strict=True)
    max_bytes = int(payload["max_bytes"])
    PublicHTTPSRH.budget_bytes = 2 * max_bytes + 32 * 1024**2
    last_update = 0.0

    def match(info, *, incomplete=False):
        if info.get("is_live") or info.get("live_status") in {"is_live", "is_upcoming"}:
            raise DownloadError("LIVE_NOT_SUPPORTED")
        duration = info.get("duration")
        if duration is not None and duration > payload["max_duration"]:
            raise DownloadError("DOWNLOAD_DURATION_LIMIT")
        if (info.get("filesize") or 0) > max_bytes:
            raise DownloadError("DOWNLOAD_TOO_LARGE")
        return None

    def progress(event):
        nonlocal last_update
        downloaded = int(event.get("downloaded_bytes") or 0)
        if (
            downloaded > max_bytes
            or sum(p.stat().st_size for p in workspace.iterdir() if p.is_file())
            > 2 * max_bytes + 32 * 1024**2
        ):
            raise DownloadError("DOWNLOAD_TOO_LARGE")
        now = time.monotonic()
        if now - last_update >= 1 or event.get("status") == "finished":
            total = event.get("total_bytes") or event.get("total_bytes_estimate")
            percent = min(90, int(downloaded * 85 / total)) if total else 5
            emit("progress", percent=max(5, percent))
            last_update = now

    options = {
        "logger": SilentLogger(),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "playlistend": 1,
        "default_search": "error",
        "socket_timeout": payload["socket_timeout"],
        "retries": 2,
        "fragment_retries": 2,
        "concurrent_fragment_downloads": 1,
        "max_filesize": max_bytes,
        "match_filter": match,
        "progress_hooks": [progress],
        "cachedir": False,
        "outtmpl": str(workspace / "download.%(ext)s"),
        "restrictfilenames": True,
        "format": "bv[ext=mp4][height<=1080][protocol=https]+ba[ext=m4a][protocol=https]/b[ext=mp4][height<=1080][protocol=https]",
        "merge_output_format": "mp4",
        "ffmpeg_location": payload["ffmpeg_path"],
        "js_runtimes": {"node": {"path": payload["node_path"]}},
        "remote_components": [],
        "proxy": "",
        "overwrites": False,
        "enable_file_urls": False,
        "allowed_extractors": ["youtube", "vimeo"],
        "hls_prefer_native": True,
        "extractor_retries": 1,
    }
    with factory(options) as downloader:
        info = downloader.extract_info(url, download=True)
        if not info or info.get("_type") in {"playlist", "multi_video"}:
            raise DownloadError("VIDEO_UNAVAILABLE")
    target = workspace / "download.mp4"
    if not target.is_file() or target.is_symlink() or not 0 < target.stat().st_size <= max_bytes:
        raise DownloadError("DOWNLOAD_TOO_LARGE" if target.exists() else "VIDEO_UNAVAILABLE")
    return target


def main():
    try:
        payload = json.loads(sys.stdin.readline(8192))
        download(payload)
        emit("complete")
        return 0
    except DownloadError as exc:
        text = str(exc)
        known = (
            "DOWNLOAD_TOO_LARGE",
            "DOWNLOAD_DURATION_LIMIT",
            "LIVE_NOT_SUPPORTED",
            "NETWORK_TARGET_DENIED",
            "DOWNLOAD_REDIRECT_DENIED",
        )
        code = next((code for code in known if code in text), "VIDEO_DOWNLOAD_FAILED")
        emit("error", code=code)
        return 1
    except Exception:
        emit("error", code="VIDEO_DOWNLOAD_FAILED")
        return 1


if __name__ == "__main__":
    sys.exit(main())
