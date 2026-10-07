"""Bounded child processes and verified files; no downloads during inference."""

import hashlib
import importlib
import math
import os
import re
import subprocess
import time
from pathlib import Path

MAX_RSS = 768 * 1024**2
SHA = re.compile(r"^[a-f0-9]{64}$")


def file_digest(path, *, maximum=64 * 1024**2):
    path = Path(path)
    if not path.is_absolute() or not path.is_file() or path.is_symlink():
        raise ValueError("Invalid verified local file")
    for part in (path, *path.parents):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise ValueError("Linked model files are not allowed")
    size = path.stat().st_size
    if not 0 < size <= maximum:
        raise ValueError("Local file exceeds limit")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024**2):
            digest.update(chunk)
    return digest.hexdigest()


def verified(path, digest, maximum):
    if not isinstance(digest, str) or not SHA.fullmatch(digest):
        raise ValueError("Missing trusted checksum")
    if file_digest(path, maximum=maximum) != digest:
        raise ValueError("Local artifact checksum mismatch")
    return Path(path)


def child_environment():
    env = {k: v for k, v in os.environ.items() if k in {
        "PATH", "SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL",
        "PYTHONPATH", "LD_LIBRARY_PATH",
    }}
    env.update({
        "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
        "RAYON_NUM_THREADS": "1", "HF_HUB_OFFLINE": "1", "HF_DATASETS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1", "PYANNOTE_METRICS_ENABLED": "0",
        "OTEL_SDK_DISABLED": "true", "PYTHONDONTWRITEBYTECODE": "1",
    })
    return env


def run_bounded(command, *, directory, timeout_seconds=60, check=lambda: None,
                output_path=None, output_limit=32 * 1024**2, stdin=None,
                stdout=None, rss_limit=MAX_RSS):
    """Return fixed status and measurements. Caller control signals propagate."""
    if type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 120:
        raise ValueError("Invalid audio process timeout")
    try:
        monitor = importlib.import_module("psutil")
    except ImportError:
        return "memory_monitor_unavailable", {}
    started, peak, process, reason = time.monotonic(), 0, None, "interrupted"
    try:
        check()
        process = subprocess.Popen(command, cwd=directory, env=child_environment(),
                                   stdin=stdin or subprocess.DEVNULL,
                                   stdout=stdout or subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, shell=False,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        child = monitor.Process(process.pid)
        while True:
            check()
            if time.monotonic() - started >= timeout_seconds:
                reason = "timeout"
                break
            if output_path is not None and Path(output_path).exists() and Path(output_path).stat().st_size > output_limit:
                reason = "output_limit"
                break
            if process.poll() is not None:
                reason = "completed" if process.returncode == 0 else "inference_failed"
                break
            try:
                rss = child.memory_info().rss
            except monitor.NoSuchProcess:
                continue
            except (OSError, monitor.AccessDenied):
                reason = "memory_monitor_unavailable"
                break
            peak = max(peak, rss)
            if rss > rss_limit:
                reason = "memory_limit"
                break
            time.sleep(0.025)
    except (OSError, subprocess.SubprocessError):
        reason = "inference_failed"
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
    return reason, {"elapsed_seconds": time.monotonic() - started,
                    "peak_child_rss_bytes": peak, "rss_limit_bytes": rss_limit,
                    "rss_scope": "sampled_child_process_only", "timeout_seconds": timeout_seconds}
