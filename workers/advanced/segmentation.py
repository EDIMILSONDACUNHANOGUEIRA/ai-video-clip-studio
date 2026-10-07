"""One explicitly prompted SAM2 sample, in a bounded offline child process."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from backend.schemas.advanced_visual import SegmentationReport, SubjectROI
from workers.model_manager.usage import mark

MAX_JPEG_BYTES = 180_000
MAX_OUTPUT_BYTES = 4 * 1024**2
MODEL_SHA = "7402e0d864fa82708a20fbd15bc84245c2f26dff0eb43a4b5b93452deb34be69"
SOURCE_COMMIT = "2b90b9f5ceec907a1c18123530e92e794ad901a4"


def _hash_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024**2):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sam_bundle(source_root, manifest_sha256):
    root = Path(source_root)
    manifest_path = root.parent / "manifest.json"
    if not root.is_absolute() or root.is_symlink() or not root.is_dir() or manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.stat().st_size > 100_000:
        raise ValueError("SAM2_SOURCE_UNAVAILABLE")
    if _hash_file(manifest_path) != manifest_sha256:
        raise ValueError("SAM2_SOURCE_MANIFEST_UNVERIFIED")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, list) or not 1 <= len(manifest) <= 128:
        raise ValueError("SAM2_SOURCE_MANIFEST_INVALID")
    expected = {}
    for row in manifest:
        if not isinstance(row, dict) or not isinstance(row.get("path"), str):
            raise ValueError("SAM2_SOURCE_MANIFEST_INVALID")
        if row["path"].startswith("source/sam2/"):
            if row.get("commit") != SOURCE_COMMIT:
                raise ValueError("SAM2_SOURCE_REVISION_UNVERIFIED")
            relative = Path(row["path"]).relative_to("source")
            if ".." in relative.parts or relative.is_absolute() or "\\" in row["path"] or "\0" in row["path"]:
                raise ValueError("SAM2_SOURCE_PATH_INVALID")
            path = root / relative
            if relative.as_posix() in expected or type(row.get("bytes")) is not int or not 1 <= row["bytes"] <= 2_000_000 or not isinstance(row.get("sha256"), str):
                raise ValueError("SAM2_SOURCE_MANIFEST_INVALID")
            if any(part.is_symlink() or getattr(part, "is_junction", lambda: False)() for part in (path, *path.parents)) or not path.is_file() or path.stat().st_size != row["bytes"] or _hash_file(path) != row["sha256"]:
                raise ValueError("SAM2_SOURCE_FILE_UNVERIFIED")
            expected[relative.as_posix()] = row["sha256"]
    actual = {path.relative_to(root).as_posix() for path in (root / "sam2").rglob("*") if path.is_file()}
    if actual != set(expected) or not expected:
        raise ValueError("SAM2_SOURCE_FILES_MISMATCH")
    return root


class SubjectSegmentationService:
    def __init__(self, *, enabled=False, model_path=None, model_sha256=None, source_root=None, source_manifest_sha256=None, offline_verified=False, timeout_seconds=30, cpu_threads=2, max_memory_mb=2048):
        if type(enabled) is not bool or type(offline_verified) is not bool or type(cpu_threads) is not int or not 1 <= cpu_threads <= 4 or type(max_memory_mb) is not int or not 512 <= max_memory_mb <= 3072 or type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 60:
            raise ValueError("SAM2_CONFIGURATION_INVALID")
        self.enabled = enabled
        self.model_path = model_path
        self.model_sha256 = model_sha256
        self.source_root = source_root
        self.source_manifest_sha256 = source_manifest_sha256
        self.offline_verified = offline_verified
        self.timeout_seconds = timeout_seconds
        self.cpu_threads = cpu_threads
        self.max_memory_mb = max_memory_mb
        self.last_process_metrics = None
        self.offload = None  # GPU worker offload (workers.gpu.offload), set by from_settings

    @classmethod
    def from_settings(cls, settings):
        service = cls._from_settings(settings)
        if getattr(settings, "gpu_offload_enabled", False):
            from workers.gpu.offload import GpuOffload

            service.offload = GpuOffload.from_settings(settings)
        return service

    @classmethod
    def _from_settings(cls, settings):
        return cls(enabled=getattr(settings, "sam2_enabled", False), model_path=getattr(settings, "sam2_model_path", None), model_sha256=getattr(settings, "sam2_model_sha256", None), source_root=getattr(settings, "sam2_source_root", None), source_manifest_sha256=getattr(settings, "sam2_source_manifest_sha256", None), offline_verified=getattr(settings, "sam2_offline_guard", False), timeout_seconds=getattr(settings, "sam2_timeout_seconds", 30), cpu_threads=getattr(settings, "sam2_threads", 2), max_memory_mb=getattr(settings, "sam2_max_memory_mb", 2048))

    def readiness(self):
        reason = None
        if not self.enabled:
            reason = "SAM2_DISABLED"
        elif not self.offline_verified:
            reason = "SAM2_OFFLINE_GUARD_REQUIRED"
        elif not all(importlib.util.find_spec(name) for name in ("torch", "torchvision", "hydra", "omegaconf", "iopath", "psutil", "numpy", "PIL")):
            reason = "SAM2_DEPENDENCY_UNAVAILABLE"
        else:
            try:
                path = Path(self.model_path)
                if self.model_sha256 != MODEL_SHA or not path.is_absolute() or any(part.is_symlink() or getattr(part, "is_junction", lambda: False)() for part in (path, *path.parents)) or not path.is_file() or path.stat().st_size != 156_008_466 or _hash_file(path) != MODEL_SHA:
                    raise ValueError("SAM2_MODEL_UNVERIFIED")
                verify_sam_bundle(self.source_root, self.source_manifest_sha256)
            except (TypeError, OSError):
                reason = "SAM2_MODEL_OR_SOURCE_UNAVAILABLE"
            except ValueError as error:
                reason = str(error)
        return {"available": reason is None, "provider": "sam2.1_hiera_tiny", "device": "cpu", "single_sample": True, "reason": reason}

    def segment(self, jpeg: bytes, region, *, time_us: int, check=None):
        self.last_process_metrics = None
        roi = SubjectROI.model_validate(region.model_dump() if hasattr(region, "model_dump") else region)
        if not isinstance(jpeg, bytes) or not 1 <= len(jpeg) <= MAX_JPEG_BYTES or not jpeg.startswith(b"\xff\xd8") or type(time_us) is not int or not 0 <= time_us <= 14_400_000_000:
            raise ValueError("SAM2_SAMPLE_INVALID")
        def unavailable(reason):
            return {"report": SegmentationReport(available=False, time_us=time_us, region=roi, warnings=[reason]).model_dump(mode="json"), "mask_png": None, "overlay_png": None}
        status = self.readiness()
        if not status["available"]:
            return unavailable(status["reason"])
        engine = None
        if self.offload is not None:
            from workers.gpu.schema import SegmentationOffload

            started = time.monotonic()
            output, engine = self.offload.run(SegmentationOffload(jpeg=base64.b64encode(jpeg).decode("ascii"), region=roi, time_us=time_us, model_sha256=self.model_sha256), timeout=self.timeout_seconds)
            if output is not None:
                try:
                    result = self._accept(output.encode("utf-8"), jpeg, roi, time_us)
                    self.last_process_metrics = {"elapsed_seconds": round(time.monotonic() - started, 6), "outcome": "completed", "engine": engine}
                    mark("sam2-hiera-tiny")
                    return result
                except (ValueError, TypeError, KeyError, struct.error):
                    engine = self.offload.rejected(engine)
        import psutil

        configuration = {"model_path": str(self.model_path), "model_sha256": self.model_sha256, "source_root": str(self.source_root), "source_manifest_sha256": self.source_manifest_sha256, "cpu_threads": self.cpu_threads}
        payload = json.dumps({"configuration": configuration, "jpeg": base64.b64encode(jpeg).decode("ascii"), "region": roi.model_dump(), "time_us": time_us}, allow_nan=False).encode()
        environment = {key: value for key, value in os.environ.items() if key in {"PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TMP", "TEMP", "PYTHONPATH", "LD_LIBRARY_PATH", "LANG", "LC_ALL"}}
        for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            environment[key] = str(self.cpu_threads)
        environment.update(PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", CUDA_VISIBLE_DEVICES="", SAM2_BUILD_CUDA="0")
        process, started, peak, outcome, interrupted = None, time.monotonic(), 0, "SAM2_FAILED", False
        def poll_check():
            nonlocal interrupted, outcome
            if check:
                try:
                    check()
                except BaseException:
                    interrupted, outcome = True, "SAM2_INTERRUPTED"
                    raise
        try:
            poll_check()
            with tempfile.TemporaryFile() as input_file, tempfile.TemporaryFile() as output_file:
                input_file.write(payload)
                input_file.seek(0)
                process = subprocess.Popen([sys.executable, "-m", "workers.advanced.segmentation_worker"], stdin=input_file, stdout=output_file, stderr=subprocess.DEVNULL, env=environment, shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                child = psutil.Process(process.pid)
                while process.poll() is None:
                    poll_check()
                    if time.monotonic() - started > self.timeout_seconds:
                        outcome = "SAM2_TIMEOUT"
                        return unavailable(outcome)
                    if os.fstat(output_file.fileno()).st_size > MAX_OUTPUT_BYTES:
                        outcome = "SAM2_OUTPUT_LIMIT"
                        return unavailable(outcome)
                    try:
                        rss = child.memory_info().rss
                    except psutil.NoSuchProcess:
                        continue
                    peak = max(peak, rss)
                    if rss > self.max_memory_mb * 1024**2:
                        outcome = "SAM2_MEMORY_LIMIT"
                        return unavailable(outcome)
                    time.sleep(0.05)
                if process.returncode != 0:
                    return unavailable(outcome)
                output_file.seek(0)
                raw = output_file.read(MAX_OUTPUT_BYTES + 1)
                if len(raw) > MAX_OUTPUT_BYTES:
                    outcome = "SAM2_OUTPUT_LIMIT"
                    return unavailable(outcome)
                result = self._accept(raw, jpeg, roi, time_us)
                outcome = "completed"
                mark("sam2-hiera-tiny")
                return result
        except (ValueError, OSError, psutil.Error, TypeError, KeyError, struct.error):
            if interrupted:
                raise
            return unavailable(outcome)
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            self.last_process_metrics = {"elapsed_seconds": round(time.monotonic() - started, 6), "peak_rss_bytes": peak, "rss_scope": "sampled_child_process_only", "timeout_seconds": self.timeout_seconds, "max_memory_mb": self.max_memory_mb, "outcome": outcome, **({"engine": engine} if engine else {})}

    def _accept(self, raw, jpeg, roi, time_us):
        """Validate a child result (CPU child or GPU worker): bounds, hashes and PNG dimensions."""
        if len(raw) > MAX_OUTPUT_BYTES:
            raise ValueError("SAM2_OUTPUT_LIMIT")
        data = json.loads(raw)
        if set(data) != {"report", "mask_png", "overlay_png"}:
            raise ValueError("SAM2_RESULT_INVALID")
        report = SegmentationReport.model_validate(data["report"])
        mask = base64.b64decode(data["mask_png"], validate=True)
        overlay = base64.b64decode(data["overlay_png"], validate=True)
        if not report.available or report.time_us != time_us or report.region != roi or report.model_sha256 != self.model_sha256 or report.source_sample_sha256 != hashlib.sha256(jpeg).hexdigest() or report.mask_sha256 != hashlib.sha256(mask).hexdigest() or report.overlay_sha256 != hashlib.sha256(overlay).hexdigest() or not mask.startswith(b"\x89PNG\r\n\x1a\n") or not overlay.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("SAM2_RESULT_UNVERIFIED")
        for png in (mask, overlay):
            if len(png) < 24 or png[12:16] != b"IHDR" or struct.unpack(">II", png[16:24]) != (report.width, report.height):
                raise ValueError("SAM2_PNG_DIMENSIONS_UNVERIFIED")
        return {"report": report.model_dump(mode="json"), "mask_png": mask, "overlay_png": overlay}
