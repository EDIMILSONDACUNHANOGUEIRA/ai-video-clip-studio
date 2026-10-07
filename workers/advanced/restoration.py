"""Bounded real RealESRGAN x4 frame restoration, local CPU and opt-in only."""

import hashlib
import importlib.util
import io
import json
import math
import os
import socket
import struct
import sys
from pathlib import Path
from uuid import uuid4

import numpy as np

from backend.schemas.advanced_restoration import RestorationReport
from workers.advanced.audio.runtime import file_digest, run_bounded, verified
from workers.model_manager.usage import mark

MODEL_SHA256 = "4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1"
MAX_FRAME_BYTES = 512 * 1024
MAX_MODEL_BYTES = 70 * 1024**2
MAX_RSS_BYTES = 1536 * 1024**2
MAX_OUTPUT_BYTES = 4 * 1024**2


def local_path(value):
    """Normalize without resolving links, so verification can reject them."""
    return Path(os.path.abspath(value))


def unlinked_directory(path):
    if not path.is_dir() or any(part.is_symlink() or getattr(part, "is_junction", lambda: False)()
                                for part in (path, *path.parents)):
        raise ValueError("Expected unlinked local directory")


def header_dimensions(content, *, maximum_dimension=256):
    """Reject decompression bombs before allocating an image decoder buffer."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(content) < 33 or content[12:16] != b"IHDR" or struct.unpack(">I", content[8:12])[0] != 13 or content[24:26] != b"\x08\x02":
            raise ValueError("Expected RGB8 PNG header")
        w, h = struct.unpack(">II", content[16:24])
    elif content.startswith(b"\xff\xd8\xff"):
        position, dimensions = 2, None
        while position + 4 <= len(content):
            if content[position] != 255:
                raise ValueError("Invalid JPEG marker")
            while position < len(content) and content[position] == 255:
                position += 1
            if position >= len(content):
                break
            marker = content[position]
            position += 1
            if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
                continue
            if position + 2 > len(content):
                raise ValueError("Truncated JPEG segment")
            length = struct.unpack(">H", content[position:position + 2])[0]
            if length < 2 or position + length > len(content):
                raise ValueError("Invalid JPEG segment")
            if marker in {0xC0, 0xC2}:
                if length < 8 or content[position + 2] != 8 or content[position + 7] != 3:
                    raise ValueError("Expected RGB8 JPEG")
                h, w = struct.unpack(">HH", content[position + 3:position + 7])
                dimensions = w, h
                break
            if marker == 0xDA:
                break
            position += length
        if dimensions is None:
            raise ValueError("JPEG dimensions unavailable")
        w, h = dimensions
    else:
        raise ValueError("Expected PNG/JPEG frame")
    if not 16 <= w <= maximum_dimension or not 16 <= h <= maximum_dimension:
        raise ValueError("Frame dimensions exceed bounded x4 budget")
    return w, h


def decode_rgb(content, *, maximum_dimension=256):
    import cv2
    expected_width, expected_height = header_dimensions(content, maximum_dimension=maximum_dimension)
    image = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None or image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError("Expected bounded RGB8 frame without alpha")
    if image.shape[:2] != (expected_height, expected_width):
        raise ValueError("Decoded frame dimensions changed")
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def load_rgb(path):
    path = Path(path)
    verified_digest = file_digest(path, maximum=MAX_FRAME_BYTES)
    # Decode only verified local bytes. OpenCV never receives a URL or filename
    # selected by a model. JPEG/PNG signatures reject unsupported containers.
    with path.open("rb") as stream:
        content = stream.read(MAX_FRAME_BYTES + 1)
    if len(content) > MAX_FRAME_BYTES or hashlib.sha256(content).hexdigest() != verified_digest:
        raise ValueError("Frame changed during verification")
    return decode_rgb(content), verified_digest


def png_new(path, image):
    import cv2
    okay, payload = cv2.imencode(".png", cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
    if not okay or len(payload) > MAX_OUTPUT_BYTES:
        raise ValueError("Invalid restored frame size")
    with Path(path).open("xb") as stream:
        stream.write(payload.tobytes())


class RealESRGANOffline:
    def __init__(self, *, enabled=False, offline_verified=False, model_path=None,
                 model_sha256=None, timeout_seconds=120):
        if type(enabled) is not bool or type(offline_verified) is not bool:
            raise ValueError("Invalid restoration flags")
        if type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 120:
            raise ValueError("Invalid restoration timeout")
        self.enabled, self.offline_verified = enabled, offline_verified
        self.model_path, self.model_sha256 = model_path, model_sha256
        self.timeout_seconds, self.last_process_metrics = timeout_seconds, None
        self.offload = None  # GPU worker offload (workers.gpu.offload), set by from_settings

    @classmethod
    def from_settings(cls, settings):
        service = cls(enabled=getattr(settings, "realesrgan_enabled", False),
                      offline_verified=getattr(settings, "advanced_offline_verified", False),
                      model_path=getattr(settings, "realesrgan_model_path", None),
                      model_sha256=getattr(settings, "realesrgan_model_sha256", None),
                      timeout_seconds=getattr(settings, "restoration_timeout_seconds", 120))
        if getattr(settings, "gpu_offload_enabled", False):
            from workers.gpu.offload import GpuOffload

            service.offload = GpuOffload.from_settings(settings)
        return service

    def readiness(self):
        if not self.enabled:
            return "disabled"
        if not self.offline_verified:
            return "offline_guard_required"
        try:
            if self.model_sha256 != MODEL_SHA256:
                return "model_unverified"
            verified(self.model_path, self.model_sha256, MAX_MODEL_BYTES)
        except (OSError, ValueError, TypeError):
            return "model_unverified"
        if any(importlib.util.find_spec(module) is None for module in ("torch", "psutil", "cv2")):
            return "runtime_unavailable"
        return "ready"

    def enhance(self, source, destination, *, work_directory, check=lambda: None):
        check()
        self.last_process_metrics = None
        source, destination = local_path(source), local_path(destination)
        if source == destination or destination.exists() or destination.suffix.lower() != ".png" or not destination.parent.is_dir():
            raise ValueError("Restoration needs a new PNG output")
        unlinked_directory(destination.parent)
        image, digest = load_rgb(source)
        h, w = image.shape[:2]
        base = dict(source_sha256=digest, input_width=w, input_height=h)

        def fallback(reason):
            return None, RestorationReport(provider="disabled" if reason == "disabled" else "unavailable", reason=reason, **base)

        reason = self.readiness()
        if reason != "ready":
            return fallback(reason)
        directory = local_path(work_directory)
        unlinked_directory(directory)
        attempt = directory / ("restore-" + uuid4().hex)
        attempt.mkdir(mode=0o700)
        request_path, child_output, report_path = attempt / "request.json", attempt / "output.png", attempt / "report.json"
        engine = None
        if self.offload is not None:
            engine = self._on_gpu(source, digest, child_output, report_path)
            if engine.get("engine") == "gpu":
                reason, content, report = self._validated(source, digest, w, h, child_output, report_path)
                if reason == "completed":
                    check()
                    return self._write(destination, content, report, fallback)
                engine = self.offload.rejected(engine)
                child_output.unlink(missing_ok=True)
                report_path.unlink(missing_ok=True)
        payload = dict(source=str(source), source_sha256=digest, model_path=str(local_path(self.model_path)),
                       model_sha256=self.model_sha256, destination=str(child_output), report=str(report_path))
        with request_path.open("xb") as stream:
            stream.write(json.dumps(payload).encode())
        reason, self.last_process_metrics = run_bounded(
            [sys.executable, "-m", "workers.advanced.restoration", str(request_path)],
            directory=Path(__file__).resolve().parents[2], timeout_seconds=self.timeout_seconds,
            check=check, output_path=child_output, output_limit=MAX_OUTPUT_BYTES, rss_limit=MAX_RSS_BYTES)
        if engine is not None and isinstance(self.last_process_metrics, dict):
            self.last_process_metrics = {**self.last_process_metrics, "engine": engine}
        if reason != "completed":
            return fallback(reason)
        reason, content, report = self._validated(source, digest, w, h, child_output, report_path)
        if reason != "completed":
            return fallback(reason)
        # Cancellation/lease exceptions must propagate even if they subclass
        # ValueError. They are outside the response-validation error handler.
        check()
        return self._write(destination, content, report, fallback)

    @staticmethod
    def _write(destination, content, report, fallback):
        try:
            with destination.open("xb") as output:
                output.write(content)
        except OSError:
            return fallback("output_unavailable")
        mark("realesrgan-x4plus")
        return destination, report

    def _validated(self, source, digest, w, h, child_output, report_path):
        """(reason, content, report) for a child result from the CPU child or the GPU worker."""
        try:
            if report_path.stat().st_size > 16384:
                return "response_invalid", None, None
            report = RestorationReport.model_validate_json(report_path.read_bytes())
            if not report.applied or report.source_sha256 != digest or report.model_sha256 != self.model_sha256 or report.output_width != w * 4 or report.output_height != h * 4 or file_digest(child_output, maximum=MAX_OUTPUT_BYTES) != report.output_sha256:
                return "response_invalid", None, None
            with child_output.open("rb") as stream:
                content = stream.read(MAX_OUTPUT_BYTES + 1)
            if len(content) > MAX_OUTPUT_BYTES or not content.startswith(b"\x89PNG\r\n\x1a\n") or hashlib.sha256(content).hexdigest() != report.output_sha256:
                return "response_invalid", None, None
            actual = decode_rgb(content, maximum_dimension=1024)
            if actual.shape[:2] != (h * 4, w * 4):
                return "response_invalid", None, None
            if file_digest(source, maximum=MAX_FRAME_BYTES) != digest:
                return "source_changed", None, None
        except (OSError, ValueError):
            return "response_invalid", None, None
        return "completed", content, report

    def _on_gpu(self, source, digest, child_output, report_path):
        """Run the frame on the GPU worker; on success the child's files exist exactly as the CPU
        child would have written them. Returns the engine report either way."""
        import base64
        import time

        from workers.gpu.schema import RestorationOffload

        started = time.monotonic()
        try:
            content = source.read_bytes()
            if len(content) > MAX_FRAME_BYTES:
                return {"operation": "restoration", "requested": "gpu", "engine": "cpu", "fallback_reason": "GPU_REQUEST_TOO_LARGE"}
            request = RestorationOffload(source_png=base64.b64encode(content).decode("ascii"), source_sha256=digest,
                                         model_sha256=self.model_sha256)
        except (OSError, ValueError):
            return {"operation": "restoration", "requested": "gpu", "engine": "cpu", "fallback_reason": "GPU_REQUEST_INVALID"}
        output, engine = self.offload.run(request, timeout=self.timeout_seconds)
        if output is None:
            return engine
        try:
            result = json.loads(output)
            if set(result) != {"report", "output_png"} or not isinstance(result["report"], str):
                raise ValueError
            image = base64.b64decode(result["output_png"], validate=True)
            if len(result["report"]) > 16384 or len(image) > MAX_OUTPUT_BYTES:
                raise ValueError
            with report_path.open("xb") as stream:
                stream.write(result["report"].encode("utf-8"))
            with child_output.open("xb") as stream:
                stream.write(image)
        except (OSError, ValueError, TypeError):
            report_path.unlink(missing_ok=True)
            child_output.unlink(missing_ok=True)
            return self.offload.rejected(engine)
        self.last_process_metrics = {"elapsed_seconds": round(time.monotonic() - started, 6), "engine": engine}
        return engine


# Compatibility for the original benchmark and older call sites.
RealESRGANRestoration = RealESRGANOffline


def restore_frame(request):
    """Actual checkpoint load: SHA pinned before safe weights-only deserialization."""
    def blocked(*_args, **_kwargs):
        raise OSError("Offline frame inference")
    socket.socket.connect = blocked
    socket.socket.connect_ex = blocked
    socket.create_connection = blocked
    image, digest = load_rgb(Path(request["source"]))
    if digest != request["source_sha256"] or request["model_sha256"] != MODEL_SHA256:
        raise ValueError("Unverified frame/model")
    # "device" is set only by the GPU worker; absent means the original CPU path.
    device = request.get("device", "cpu")
    if device not in {"cpu", "cuda"}:
        raise ValueError("Unsupported device")
    model_path = verified(request["model_path"], MODEL_SHA256, MAX_MODEL_BYTES)
    import torch
    from torch.nn import functional as F

    from workers.advanced.restoration_rrdb import RRDBNet
    if device == "cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA unavailable")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    # The pinned checkpoint is immutable in the worker's readonly model mount.
    # Deserialization rejects arbitrary pickle objects with weights_only=True.
    with model_path.open("rb") as stream:
        model_bytes = stream.read(MAX_MODEL_BYTES + 1)
    if len(model_bytes) > MAX_MODEL_BYTES or hashlib.sha256(model_bytes).hexdigest() != MODEL_SHA256:
        raise ValueError("Model changed during verification")
    checkpoint = torch.load(io.BytesIO(model_bytes), map_location="cpu", weights_only=True)
    del model_bytes
    if type(checkpoint) is not dict or set(checkpoint) != {"params_ema"} or not isinstance(checkpoint["params_ema"], dict):
        raise ValueError("Unexpected checkpoint envelope")
    model = RRDBNet()
    expected = model.state_dict()
    state = checkpoint["params_ema"]
    if set(state) != set(expected) or any(not isinstance(state[k], torch.Tensor) or state[k].dtype != torch.float32 or state[k].shape != expected[k].shape or not torch.isfinite(state[k]).all() for k in expected):
        raise ValueError("Unexpected checkpoint state tensors")
    model.load_state_dict(state, strict=True)
    model.eval().to(device)
    tensor = torch.from_numpy(image.transpose(2, 0, 1).copy()).float().div_(255).unsqueeze(0)
    # Official x4 preprocessing adds ten reflect pixels on right/bottom only.
    tensor = F.pad(tensor, (0, 10, 0, 10), mode="reflect").to(device)
    with torch.inference_mode():
        result = model(tensor)[0, :, :image.shape[0] * 4, :image.shape[1] * 4].cpu()
    if not torch.isfinite(result).all():
        raise ValueError("Nonfinite restored frame")
    actual = result.clamp(0, 1).mul(255).round().byte().permute(1, 2, 0).numpy()
    png_new(request["destination"], actual)
    return RestorationReport(applied=True, provider="realesrgan_cuda" if device == "cuda" else "realesrgan_cpu", reason="applied",
        source_sha256=digest, output_sha256=file_digest(Path(request["destination"]), maximum=MAX_OUTPUT_BYTES),
        model_sha256=MODEL_SHA256, input_width=image.shape[1], input_height=image.shape[0],
        output_width=actual.shape[1], output_height=actual.shape[0],
        warnings=["generated_detail_not_ground_truth", "temporal_consistency_unverified",
                  "gpu_frame_offload" if device == "cuda" else "cpu_frame_budget_required"])


def main():
    try:
        path = Path(sys.argv[1])
        if path.stat().st_size > 8192:
            return 2
        request = json.loads(path.read_bytes())
        report = restore_frame(request)
        with Path(request["report"]).open("xb") as stream:
            stream.write(report.model_dump_json().encode())
    except Exception:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
