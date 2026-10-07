"""GPU offload contracts: typed requests, routing, fallbacks and the providers' shared validation.

CUDA itself runs only in the worker-gpu image (isolated acceptance); here the GPU worker is
replaced by fakes, and every provider must accept GPU output only after its usual validation.
"""

import base64
import hashlib
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from pydantic import ValidationError

from workers.engines.router import EditingEngineRouter
from workers.gpu import executor as gpu_executor
from workers.gpu.client import GpuUnavailable, gpu_status, run_on_gpu
from workers.gpu.executor import GpuError, execute
from workers.gpu.offload import GpuOffload
from workers.gpu.schema import (
    HEARTBEAT_KEY,
    EmbeddingOffload,
    GpuJob,
    RestorationOffload,
    SegmentationOffload,
    result_key,
)
from workers.gpu.settings import GpuSettings
from workers.tasks.gpu import publish_heartbeat, run_gpu_job

SHA = "a" * 64
ROI = {"x": 0.1, "y": 0.1, "width": 0.5, "height": 0.5}
JPEG = base64.b64encode(b"\xff\xd8fixture-jpeg").decode()


class FakeRedis:
    def __init__(self, store=None, pushed=None):
        self.store, self.lists, self.ttl, self.pushed = store or {}, {}, {}, list(pushed or [])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None):
        self.store[key], self.ttl[key] = value, ex

    def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)

    def expire(self, key, seconds):
        self.ttl[key] = seconds

    def blpop(self, keys, timeout):
        assert isinstance(timeout, int) and timeout > 0
        return (keys[0], self.pushed.pop(0)) if self.pushed else None


def heartbeat(operations=None, observed=None):
    operations = operations or {name: {"ready": True, "model_sha256": SHA}
                                 for name in ("segmentation", "embedding", "restoration")}
    return json.dumps({"version": "gpu-heartbeat-v1", "device": {"name": "Fictitious GPU", "vram_total_bytes": 6 * 1024**3},
                       "operations": operations, "observed_at": (observed or datetime.now(UTC)).isoformat()})


@pytest.fixture
def gpu_settings(tmp_path):
    return GpuSettings(redis_url="redis://127.0.0.1:6379/15", sam2_model_path=tmp_path / "sam2.pt",
                       sam2_model_sha256=SHA, sam2_source_root=tmp_path / "sam2-src", sam2_source_manifest_sha256="b" * 64,
                       realesrgan_model_path=tmp_path / "esrgan.pth", realesrgan_model_sha256=SHA,
                       openclip_model_path=tmp_path / "clip.safetensors", openclip_model_sha256=SHA, _env_file=None)


# ----------------------------------------------------------------------------- contract

@pytest.mark.parametrize("payload", [
    {"operation": "segmentation", "jpeg": JPEG, "region": ROI, "time_us": 0, "model_sha256": SHA, "model_path": "/etc/passwd"},
    {"operation": "segmentation", "jpeg": "not base64!", "region": ROI, "time_us": 0, "model_sha256": SHA},
    {"operation": "segmentation", "jpeg": JPEG, "region": {**ROI, "x": 0.9}, "time_us": 0, "model_sha256": SHA},
    {"operation": "embedding", "model_sha256": SHA, "images": [JPEG] * 41},
    {"operation": "embedding", "model": "ViT-H-14", "model_sha256": SHA},
    {"operation": "restoration", "source_png": "A" * (700 * 1024), "source_sha256": SHA, "model_sha256": SHA},
    {"operation": "shell", "command": "rm -rf /"},
])
def test_requests_are_typed_and_bounded(payload):
    with pytest.raises(ValidationError):
        GpuJob.model_validate({"request_id": str(uuid4()), "request": payload})


def test_job_round_trip_keeps_the_operation_type():
    job = GpuJob(request_id=uuid4(), request=SegmentationOffload(jpeg=JPEG, region=ROI, time_us=5, model_sha256=SHA))
    again = GpuJob.model_validate(job.model_dump(mode="json"))
    assert isinstance(again.request, SegmentationOffload) and again == job


# ----------------------------------------------------------------------------- routing and client

def test_router_sends_an_operation_to_the_gpu_only_when_enabled_online_and_ready():
    ready = lambda _s: json.loads(heartbeat())  # noqa: E731
    on = SimpleNamespace(gpu_offload_enabled=True)
    assert EditingEngineRouter(on, status_readers={"gpu": ready}).route("restoration", "gpu").engine == "gpu"
    assert EditingEngineRouter(on, status_readers={"gpu": ready}).route("restoration").report() == {
        "operation": "restoration", "requested": "cpu", "engine": "cpu"}
    off = EditingEngineRouter(SimpleNamespace(gpu_offload_enabled=False), status_readers={"gpu": ready})
    assert off.route("segmentation", "gpu").reason == "GPU_DISABLED"
    offline = EditingEngineRouter(on, status_readers={"gpu": lambda _s: None})
    assert offline.route("embedding", "gpu").reason == "GPU_OFFLINE"
    not_ready = json.loads(heartbeat({name: {"ready": name != "embedding", "model_sha256": SHA}
                                      for name in ("segmentation", "embedding", "restoration")}))
    assert EditingEngineRouter(on, status_readers={"gpu": lambda _s: not_ready}).route("embedding", "gpu").reason == "GPU_OPERATION_UNAVAILABLE"
    assert EditingEngineRouter(on, status_readers={"gpu": ready}).route("lower_third", "gpu").reason == "ENGINE_UNSUPPORTED"


def test_gpu_status_requires_a_fresh_complete_heartbeat(gpu_settings):
    def read(store):
        return gpu_status(gpu_settings, redis_factory=lambda *a, **k: FakeRedis(store))

    assert read({HEARTBEAT_KEY: heartbeat()})["device"]["name"] == "Fictitious GPU"
    assert read({}) is None
    assert read({HEARTBEAT_KEY: heartbeat(observed=datetime.now(UTC) - timedelta(minutes=5))}) is None
    assert read({HEARTBEAT_KEY: heartbeat({"segmentation": {"ready": True}})}) is None
    assert read({HEARTBEAT_KEY: "{broken"}) is None


def test_client_sends_an_expiring_job_and_maps_failures_to_codes(gpu_settings):
    request = EmbeddingOffload(model_sha256=SHA, texts=["fictitious"])
    sent = []
    output = run_on_gpu(gpu_settings, request, timeout=9.7,
                        sender=lambda name, payload, **kw: sent.append((name, payload, kw)),
                        redis_factory=lambda *a, **k: FakeRedis(pushed=[json.dumps({"status": "ok", "output": "{}"})]))
    assert output == "{}" and sent[0][0] == "studio.gpu.run" and sent[0][2] == {"expires_seconds": 9}
    assert GpuJob.model_validate(sent[0][1]).request == request
    for pushed, code in (([], "GPU_TIMEOUT"), ([json.dumps({"status": "failed", "code": "GPU_TIMEOUT"})], "GPU_TIMEOUT"),
                         ([json.dumps({"status": "failed", "code": "../../etc"})], "GPU_FAILED"), (["{"], "GPU_RESULT_INVALID")):
        with pytest.raises(GpuUnavailable) as caught:
            run_on_gpu(gpu_settings, request, timeout=5, sender=lambda *a, **k: None,
                       redis_factory=lambda *a, p=pushed, **k: FakeRedis(pushed=p))
        assert caught.value.code == code
    with pytest.raises(GpuUnavailable) as late:
        run_on_gpu(gpu_settings, request, timeout=1, sender=lambda *a, **k: None)
    assert late.value.code == "GPU_NO_TIME"


def test_offload_checks_the_model_version_and_reports_every_fallback():
    settings = SimpleNamespace(gpu_offload_enabled=True)
    status = json.loads(heartbeat())
    request = RestorationOffload(source_png=JPEG, source_sha256=SHA, model_sha256=SHA)
    done = GpuOffload(settings, status_reader=lambda _s: status, runner=lambda *_a, **_k: "out")
    assert done.run(request, timeout=10) == ("out", {"operation": "restoration", "requested": "gpu", "engine": "gpu",
                                                      "device": "Fictitious GPU"})
    other = RestorationOffload(source_png=JPEG, source_sha256=SHA, model_sha256="c" * 64)
    assert done.run(other, timeout=10)[1]["fallback_reason"] == "GPU_MODEL_MISMATCH"

    def broken(*_a, **_k):
        raise GpuUnavailable("GPU_TIMEOUT")

    assert GpuOffload(settings, status_reader=lambda _s: status, runner=broken).run(request, timeout=10) == (
        None, {"operation": "restoration", "requested": "gpu", "engine": "cpu", "fallback_reason": "GPU_TIMEOUT"})
    assert GpuOffload(settings, status_reader=lambda _s: None).run(request, timeout=10)[1]["fallback_reason"] == "GPU_OFFLINE"
    assert GpuOffload.from_settings(SimpleNamespace(gpu_offload_enabled=False)) is None


# ----------------------------------------------------------------------------- GPU worker side

READY = {name: {"ready": True, "model_sha256": SHA} for name in ("segmentation", "embedding", "restoration")}


def test_executor_builds_child_input_from_its_own_settings(gpu_settings, monkeypatch):
    calls = []

    def fake_child(module, *, timeout, stdin=b"", args=(), cwd=None, extra=None):
        calls.append((module, json.loads(stdin) if stdin else None, args, extra))
        return b'{"ok": true}'

    monkeypatch.setattr(gpu_executor, "_child", fake_child)
    execute(SegmentationOffload(jpeg=JPEG, region=ROI, time_us=7, model_sha256=SHA), gpu_settings, ready=READY)
    module, payload, _, extra = calls[-1]
    assert module == "workers.advanced.segmentation_worker" and extra == {"SAM2_BUILD_CUDA": "0"}
    assert payload["configuration"] == {"model_path": str(gpu_settings.sam2_model_path), "model_sha256": SHA,
                                        "source_root": str(gpu_settings.sam2_source_root), "source_manifest_sha256": "b" * 64,
                                        "cpu_threads": 2, "device": "cuda"}
    execute(EmbeddingOffload(model_sha256=SHA, texts=["a"]), gpu_settings, ready=READY)
    module, document, _, _ = calls[-1]
    assert module == "workers.semantic.runtime" and document["model_path"] == str(gpu_settings.openclip_model_path)
    assert document["device"] == "cuda" and document["texts"] == ["a"]
    with pytest.raises(GpuError) as mismatch:
        execute(EmbeddingOffload(model_sha256="c" * 64), gpu_settings, ready=READY)
    assert mismatch.value.code == "GPU_MODEL_MISMATCH"
    with pytest.raises(GpuError) as unavailable:
        execute(EmbeddingOffload(model_sha256=SHA), gpu_settings, ready={**READY, "embedding": {"ready": False, "model_sha256": SHA}})
    assert unavailable.value.code == "GPU_OPERATION_UNAVAILABLE"


def test_executor_returns_the_restoration_child_files(gpu_settings, monkeypatch):
    def fake_child(module, *, timeout, stdin=b"", args=(), cwd=None, extra=None):
        request = json.loads(Path(args[0]).read_text(encoding="utf-8"))
        assert module == "workers.advanced.restoration" and request["device"] == "cuda"
        assert request["model_path"] == str(gpu_settings.realesrgan_model_path)
        Path(request["destination"]).write_bytes(b"\x89PNG restored")
        Path(request["report"]).write_text('{"applied": true}', encoding="utf-8")
        return b""

    monkeypatch.setattr(gpu_executor, "_child", fake_child)
    source = base64.b64encode(b"\x89PNG source").decode()
    result = json.loads(execute(RestorationOffload(source_png=source, source_sha256=SHA, model_sha256=SHA), gpu_settings, ready=READY))
    assert result == {"report": '{"applied": true}', "output_png": base64.b64encode(b"\x89PNG restored").decode()}


def test_task_publishes_the_outcome_and_heartbeat_requires_cuda(gpu_settings):
    redis = FakeRedis()
    job = GpuJob(request_id=uuid4(), request=EmbeddingOffload(model_sha256=SHA, texts=["a"]))
    outcome = run_gpu_job(job.model_dump(mode="json"), gpu_settings, redis_factory=lambda *a, **k: redis,
                          executor=lambda request, settings, ready: '{"images": [], "texts": [[1.0, 0.0]]}', ready=READY)
    assert outcome["status"] == "ok" and json.loads(redis.lists[result_key(job.request_id)][0]) == outcome

    def failing(request, settings, ready):
        raise GpuError("GPU_TIMEOUT")

    failed = run_gpu_job(job.model_dump(mode="json"), gpu_settings, redis_factory=lambda *a, **k: redis, executor=failing, ready=READY)
    assert failed == {"status": "failed", "code": "GPU_TIMEOUT"}
    assert publish_heartbeat(gpu_settings, {"available": False}, redis_factory=lambda *a, **k: redis, ready=READY) is False
    assert publish_heartbeat(gpu_settings, {"available": True, "name": "Fictitious GPU", "vram_total_bytes": 1, "path": "/x"},
                             redis_factory=lambda *a, **k: redis, ready=READY)
    document = json.loads(redis.store[HEARTBEAT_KEY])
    assert document["operations"] == READY and set(document["device"]) == {"name", "vram_total_bytes", "torch", "cuda"}


# ----------------------------------------------------------------------------- providers

class FakeOffload:
    def __init__(self, output):
        self.output, self.requests = output, []

    def run(self, request, *, timeout):
        self.requests.append(request)
        report = {"operation": request.operation, "requested": "gpu", "engine": "gpu"}
        return (self.output, report) if self.output is not None else (None, {**report, "engine": "cpu", "fallback_reason": "GPU_OFFLINE"})

    rejected = staticmethod(GpuOffload.rejected)


def png_bytes(width, height, value=255):
    from PIL import Image

    stream = io.BytesIO()
    Image.new("RGB", (width, height), (value, 0, 0)).save(stream, format="PNG")
    return stream.getvalue()


def test_segmentation_accepts_gpu_output_only_after_validation(monkeypatch):
    from backend.schemas.advanced_visual import SegmentationReport, SubjectROI
    from workers.advanced.segmentation import MODEL_SHA, SubjectSegmentationService

    service = SubjectSegmentationService(enabled=True, model_sha256=MODEL_SHA)
    monkeypatch.setattr(service, "readiness", lambda: {"available": True, "reason": None})
    jpeg = b"\xff\xd8" + b"fictitious" * 20
    mask, overlay = png_bytes(32, 24, 255), png_bytes(32, 24, 128)
    report = SegmentationReport(available=True, time_us=1000, region=SubjectROI(**ROI), width=32, height=24, mask_area_ratio=0.3,
                                predicted_iou=0.9, source_sample_sha256=hashlib.sha256(jpeg).hexdigest(), model_sha256=MODEL_SHA,
                                mask_sha256=hashlib.sha256(mask).hexdigest(), overlay_sha256=hashlib.sha256(overlay).hexdigest())
    valid = json.dumps({"report": report.model_dump(mode="json"), "mask_png": base64.b64encode(mask).decode(),
                        "overlay_png": base64.b64encode(overlay).decode()})
    service.offload = FakeOffload(valid)
    result = service.segment(jpeg, ROI, time_us=1000)
    assert result["mask_png"] == mask and service.last_process_metrics["engine"]["engine"] == "gpu"
    tampered = json.loads(valid)
    tampered["mask_png"] = base64.b64encode(png_bytes(32, 24, 1)).decode()  # hash no longer matches the report
    service.offload = FakeOffload(json.dumps(tampered))
    fallback = service.segment(jpeg, ROI, time_us=1000)  # the CPU child then runs (and fails here: no model)
    assert fallback["mask_png"] is None
    assert service.last_process_metrics["engine"]["fallback_reason"] == "GPU_RESULT_INVALID"


def test_openclip_accepts_gpu_vectors_only_after_validation(tmp_path):
    from workers.semantic.providers import OpenCLIPProvider, SemanticError

    model = tmp_path / "fictitious.safetensors"
    model.write_bytes(b"\0" * 2048)
    provider = OpenCLIPProvider(str(model), hashlib.sha256(model.read_bytes()).hexdigest())
    provider.offload = FakeOffload(json.dumps({"images": [], "texts": [[3.0, 4.0]]}))
    images, texts = provider.encode(texts=["fictitious"], timeout_seconds=5)
    assert images == () and np.allclose(texts[0], (0.6, 0.8)) and provider.last_run_metrics["engine"]["engine"] == "gpu"
    assert isinstance(provider.offload.requests[0], EmbeddingOffload)
    provider.offload = FakeOffload(json.dumps({"images": [], "texts": [[1.0, 0.0], [0.0, 1.0]]}))  # wrong count
    with pytest.raises(SemanticError):  # the CPU child then runs (and fails here: fictitious weights)
        provider.encode(texts=["fictitious"], timeout_seconds=5)
    assert provider.last_run_metrics["engine"]["fallback_reason"] == "GPU_RESULT_INVALID"


def test_restoration_accepts_gpu_frames_only_after_validation(tmp_path, monkeypatch):
    from backend.schemas.advanced_restoration import RestorationReport
    from workers.advanced import restoration
    from workers.advanced.restoration import RealESRGANOffline, png_new

    service = RealESRGANOffline(enabled=True, offline_verified=True, model_path=str(tmp_path / "m.pth"),
                                model_sha256=restoration.MODEL_SHA256)
    monkeypatch.setattr(service, "readiness", lambda: "ready")
    source = tmp_path / "frame.png"
    png_new(source, np.full((16, 16, 3), 90, dtype=np.uint8))
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    restored = tmp_path / "restored.png"
    png_new(restored, np.full((64, 64, 3), 120, dtype=np.uint8))
    image = restored.read_bytes()
    report = RestorationReport(applied=True, provider="realesrgan_cuda", reason="applied", source_sha256=digest,
                               output_sha256=hashlib.sha256(image).hexdigest(), model_sha256=restoration.MODEL_SHA256,
                               input_width=16, input_height=16, output_width=64, output_height=64)
    service.offload = FakeOffload(json.dumps({"report": report.model_dump_json(), "output_png": base64.b64encode(image).decode()}))
    work = tmp_path / "work"
    work.mkdir()
    destination, accepted = service.enhance(source, tmp_path / "out.png", work_directory=work)
    assert destination.read_bytes() == image and accepted.provider == "realesrgan_cuda"
    assert service.last_process_metrics["engine"]["engine"] == "gpu"
    wrong = report.model_copy(update={"output_sha256": "d" * 64})  # not the hash of the returned frame
    service.offload = FakeOffload(json.dumps({"report": wrong.model_dump_json(), "output_png": base64.b64encode(image).decode()}))
    destination, fallback = service.enhance(source, tmp_path / "out2.png", work_directory=work)
    assert destination is None and fallback.applied is False  # CPU child ran next and failed here (no model)
    assert service.last_process_metrics["engine"]["fallback_reason"] == "GPU_RESULT_INVALID"
