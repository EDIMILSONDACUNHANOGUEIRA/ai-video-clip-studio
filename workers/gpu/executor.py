"""Runs one typed GPU request through the existing verified child process with a CUDA device.

Only three child modules can run, chosen by the operation name. Model paths come from this
worker's own settings; the request only proves which model version it expects (SHA-256).
"""

from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from workers.gpu.schema import (
    MAX_RESULT_BYTES,
    EmbeddingOffload,
    RestorationOffload,
    SegmentationOffload,
)

ROOT = Path(__file__).resolve().parents[2]
INHERITED = {"PATH", "LANG", "LC_ALL", "LD_LIBRARY_PATH", "NVIDIA_VISIBLE_DEVICES", "NVIDIA_DRIVER_CAPABILITIES"}


class GpuError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _child(module: str, *, timeout: float, stdin: bytes = b"", args=(), cwd=None, extra=None) -> bytes:
    environment = {key: value for key, value in os.environ.items() if key in INHERITED}
    environment.update(PYTHONDONTWRITEBYTECODE="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                       TOKENIZERS_PARALLELISM="false", CUDA_VISIBLE_DEVICES="0", OMP_NUM_THREADS="2",
                       MKL_NUM_THREADS="2", OPENBLAS_NUM_THREADS="2", **(extra or {}))
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output:
        source.write(stdin)
        source.seek(0)
        process = subprocess.Popen([sys.executable, "-m", module, *args], stdin=source, stdout=output,
                                   stderr=subprocess.DEVNULL, cwd=cwd or ROOT, env=environment, shell=False,
                                   start_new_session=True)
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise GpuError("GPU_TIMEOUT") from None
        if process.returncode != 0:
            raise GpuError("GPU_CHILD_FAILED")
        output.seek(0)
        data = output.read(MAX_RESULT_BYTES + 1)
    if len(data) > MAX_RESULT_BYTES:
        raise GpuError("GPU_RESULT_LIMIT")
    return data


def readiness(settings) -> dict:
    """Per operation: whether this worker's verified model is ready, and which version it is."""
    from workers.advanced.restoration import RealESRGANOffline
    from workers.advanced.segmentation import SubjectSegmentationService

    segmentation = SubjectSegmentationService.from_settings(settings).readiness()
    restoration = RealESRGANOffline.from_settings(settings).readiness()
    embedding = False
    if settings.openclip_enabled and settings.openclip_model_path and settings.openclip_model_sha256:
        try:
            from workers.semantic.providers import OpenCLIPProvider

            OpenCLIPProvider(settings.openclip_model_path, settings.openclip_model_sha256)
            embedding = True
        except Exception:  # noqa: BLE001 - any verification failure means "not ready"
            embedding = False
    return {
        "segmentation": {"ready": bool(segmentation["available"]), "model_sha256": settings.sam2_model_sha256},
        "restoration": {"ready": restoration == "ready", "model_sha256": settings.realesrgan_model_sha256},
        "embedding": {"ready": embedding, "model_sha256": settings.openclip_model_sha256},
    }


def execute(request, settings, *, ready=None) -> str:
    """The child's output text, exactly what the CPU path would have produced."""
    state = (ready or readiness(settings))[request.operation]
    if not state["ready"]:
        raise GpuError("GPU_OPERATION_UNAVAILABLE")
    if state["model_sha256"] != request.model_sha256:
        raise GpuError("GPU_MODEL_MISMATCH")
    timeout = settings.gpu_operation_timeout_seconds
    if isinstance(request, SegmentationOffload):
        configuration = {"model_path": str(settings.sam2_model_path), "model_sha256": settings.sam2_model_sha256,
                         "source_root": str(settings.sam2_source_root),
                         "source_manifest_sha256": settings.sam2_source_manifest_sha256,
                         "cpu_threads": 2, "device": "cuda"}
        payload = {"configuration": configuration, "jpeg": request.jpeg,
                   "region": request.region.model_dump(), "time_us": request.time_us}
        output = _child("workers.advanced.segmentation_worker", timeout=timeout,
                        stdin=json.dumps(payload).encode(), extra={"SAM2_BUILD_CUDA": "0"})
        return output.decode("utf-8")
    if isinstance(request, EmbeddingOffload):
        document = {"model": request.model, "model_path": str(settings.openclip_model_path),
                    "model_sha256": settings.openclip_model_sha256, "cpu_threads": 2,
                    "images": list(request.images), "texts": list(request.texts), "device": "cuda"}
        return _child("workers.semantic.runtime", timeout=timeout, stdin=json.dumps(document).encode()).decode("utf-8")
    if isinstance(request, RestorationOffload):
        with tempfile.TemporaryDirectory(prefix="gpu-restore-") as directory:
            work = Path(directory)
            source = work / "source.png"
            source.write_bytes(base64.b64decode(request.source_png, validate=True))
            document = {"source": str(source), "source_sha256": request.source_sha256,
                        "model_path": str(settings.realesrgan_model_path), "model_sha256": settings.realesrgan_model_sha256,
                        "destination": str(work / "output.png"), "report": str(work / "report.json"), "device": "cuda"}
            (work / "request.json").write_text(json.dumps(document), encoding="utf-8")
            _child("workers.advanced.restoration", timeout=timeout, args=(str(work / "request.json"),))
            report = (work / "report.json").read_text(encoding="utf-8")
            image = (work / "output.png").read_bytes()
        if len(report) > 16384 or len(image) > 4 * 1024 * 1024:
            raise GpuError("GPU_RESULT_LIMIT")
        return json.dumps({"report": report, "output_png": base64.b64encode(image).decode("ascii")})
    raise GpuError("GPU_OPERATION_UNKNOWN")
