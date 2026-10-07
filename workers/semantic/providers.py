"""Bounded child-process OpenCLIP inference; local safetensors are mandatory."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from workers.model_manager.usage import mark
from workers.rendering.media import _terminate_group

MAX_IMAGE_BYTES = 180_000
MAX_IMAGES = 40
MAX_TEXTS = 12
MAX_MEMORY_BYTES = 1536 * 1024 * 1024
MAX_RESULT_BYTES = 2 * 1024 * 1024
MODEL = "ViT-B-32"
PREPROCESS = "openclip-3.3.0-vit-b32-rgb-center224-v1"


class SemanticError(Exception):
    """A fixed public code, never a checkpoint path, media or model exception."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def normalize_vector(value):
    if (
        not isinstance(value, (list, tuple))
        or not 2 <= len(value) <= 2048
        or any(type(v) not in {int, float} or not math.isfinite(v) for v in value)
    ):
        raise SemanticError("OPENCLIP_EMBEDDING_INVALID")
    norm = math.sqrt(sum(v * v for v in value))
    if not math.isfinite(norm) or norm <= 1e-12:
        raise SemanticError("OPENCLIP_EMBEDDING_INVALID")
    return tuple(float(v / norm) for v in value)


def validate_image(content):
    if (
        not isinstance(content, bytes)
        or not 12 <= len(content) <= MAX_IMAGE_BYTES
        or not content.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"))
    ):
        raise SemanticError("OPENCLIP_IMAGE_INVALID")


def _rss_bytes(pid):
    """Read only this inference child's working set; no optional psutil dependency."""
    try:
        if os.name != "nt":
            with Path(f"/proc/{pid}/status").open(encoding="ascii") as stream:
                for line in stream:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1]) * 1024
            return 0
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(Counters),
            wintypes.DWORD,
        ]
        handle = kernel.OpenProcess(0x1000 | 0x0010, False, pid)
        if not handle:
            return 0
        try:
            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            return (
                counters.WorkingSetSize
                if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
                else 0
            )
        finally:
            kernel.CloseHandle(handle)
    except (OSError, ValueError, RuntimeError):
        return 0


class OpenCLIPProvider:
    model = MODEL
    preprocess = PREPROCESS

    def __init__(self, model_path, model_sha256, *, cpu_threads=2, check=lambda: None, offload=None):
        if (
            type(cpu_threads) is not int
            or not 1 <= cpu_threads <= 2
            or not isinstance(model_sha256, str)
            or not re.fullmatch(r"[a-f0-9]{64}", model_sha256)
        ):
            raise SemanticError("OPENCLIP_CONFIGURATION_INVALID")
        check()
        try:
            path = Path(model_path)
            if not path.is_absolute() or path.is_symlink() or path.is_junction():
                raise ValueError
            path = path.resolve(strict=True)
            if (
                not path.is_file()
                or path.suffix != ".safetensors"
                or not 1024 <= path.stat().st_size <= MAX_MEMORY_BYTES
            ):
                raise ValueError
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    check()
                    digest.update(chunk)
            if digest.hexdigest() != model_sha256:
                raise SemanticError("OPENCLIP_MODEL_CHECKSUM_INVALID")
        except (OSError, ValueError, TypeError, RuntimeError):
            raise SemanticError("OPENCLIP_MODEL_UNAVAILABLE") from None
        self.path = path
        self.model_sha256 = model_sha256
        self.cpu_threads = cpu_threads
        self.last_run_metrics = None
        self.offload = offload  # GPU worker offload (workers.gpu.offload); None = CPU only

    def encode(self, images=(), texts=(), *, timeout_seconds=30, check=lambda: None):
        if (
            not isinstance(images, (tuple, list))
            or not isinstance(texts, (tuple, list))
            or len(images) > MAX_IMAGES
            or len(texts) > MAX_TEXTS
            or any(not isinstance(t, str) or not 1 <= len(t) <= 200 for t in texts)
            or type(timeout_seconds) not in {int, float}
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 30
        ):
            raise SemanticError("OPENCLIP_REQUEST_INVALID")
        for content in images:
            validate_image(content)
        check()
        engine = None
        if self.offload is not None:
            from workers.gpu.schema import EmbeddingOffload

            started = time.monotonic()
            output, engine = self.offload.run(EmbeddingOffload(
                model_sha256=self.model_sha256, images=[base64.b64encode(c).decode("ascii") for c in images],
                texts=list(texts)), timeout=timeout_seconds)
            if output is not None:
                try:
                    encoded = self._parse(output.encode("utf-8"), len(images), len(texts))
                    self.last_run_metrics = {"elapsed_seconds": round(time.monotonic() - started, 6), "status": "passed", "engine": engine}
                    mark("openclip-vit-b-32")
                    return encoded
                except SemanticError:
                    engine = self.offload.rejected(engine)
            check()
        document = {
            "model": self.model,
            "model_path": str(self.path),
            "model_sha256": self.model_sha256,
            "cpu_threads": self.cpu_threads,
            "images": [base64.b64encode(c).decode("ascii") for c in images],
            "texts": list(texts),
        }
        payload = json.dumps(document, allow_nan=False).encode("utf-8")
        environment = {
            **os.environ,
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "TOKENIZERS_PARALLELISM": "false",
            "OMP_NUM_THREADS": str(self.cpu_threads),
            "MKL_NUM_THREADS": str(self.cpu_threads),
            "OPENBLAS_NUM_THREADS": str(self.cpu_threads),
            "CUDA_VISIBLE_DEVICES": "",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        options = (
            {"start_new_session": True}
            if os.name != "nt"
            else {
                "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            }
        )
        started = time.monotonic()
        try:
            # A timed communicate(input=...) retry can leave a partially written
            # POSIX pipe. File-backed stdin is bounded, private and reaches EOF;
            # the child retains its descriptor after our ephemeral handle closes.
            with tempfile.TemporaryFile() as request:
                request.write(payload)
                request.seek(0)
                process = subprocess.Popen(
                    [sys.executable, "-m", "workers.semantic.runtime"],
                    stdin=request,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    shell=False,
                    env=environment,
                    **options,
                )
        except OSError:
            raise SemanticError("OPENCLIP_RUNTIME_UNAVAILABLE") from None
        deadline = started + timeout_seconds
        succeeded, peak_rss = False, 0
        try:
            while True:
                check()
                resident = _rss_bytes(process.pid)
                peak_rss = max(peak_rss, resident)
                if resident > MAX_MEMORY_BYTES:
                    raise SemanticError("OPENCLIP_MEMORY_LIMIT")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SemanticError("OPENCLIP_TIMEOUT")
                try:
                    output, _ = process.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            check()
            if len(output) > MAX_RESULT_BYTES:
                raise SemanticError("OPENCLIP_RESPONSE_INVALID")
            if process.returncode:
                raise SemanticError("OPENCLIP_RUNTIME_UNAVAILABLE")
            encoded = self._parse(output, len(images), len(texts))
            succeeded = True
            mark("openclip-vit-b-32")
            return encoded
        finally:
            if process.poll() is None:
                _terminate_group(process)
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                _terminate_group(process)
                process.wait(timeout=5)
            self.last_run_metrics = {
                "elapsed_seconds": round(time.monotonic() - started, 6),
                "peak_rss_bytes": peak_rss,
                "rss_method": "working_set_sampled_100ms",
                "cpu_threads": self.cpu_threads,
                "status": "passed" if succeeded else "failed",
                **({"engine": engine} if engine else {}),
            }

    @staticmethod
    def _parse(output, image_count, text_count):
        """Validate embeddings from the CPU child or the GPU worker: counts, finiteness, one dimension."""
        if len(output) > MAX_RESULT_BYTES:
            raise SemanticError("OPENCLIP_RESPONSE_INVALID")
        try:
            result = json.loads(output)
            if set(result) != {"images", "texts"}:
                raise ValueError
            encoded_images = tuple(normalize_vector(v) for v in result["images"])
            encoded_texts = tuple(normalize_vector(v) for v in result["texts"])
            if len(encoded_images) != image_count or len(encoded_texts) != text_count:
                raise ValueError
            if len({len(v) for v in (*encoded_images, *encoded_texts)}) > 1:
                raise ValueError
            return encoded_images, encoded_texts
        except (ValueError, TypeError, KeyError, AttributeError):
            raise SemanticError("OPENCLIP_RUNTIME_UNAVAILABLE") from None
