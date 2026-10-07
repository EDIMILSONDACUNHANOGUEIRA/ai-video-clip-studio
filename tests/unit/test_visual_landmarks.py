"""Fictitious geometry, verified model bytes and disposable process boundaries."""

import hashlib
import io
import json
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from backend.schemas.landmarks import LandmarkBatch, LandmarkRegion, LandmarkSample
from backend.schemas.understanding import FaceBox
from workers.ai_editor import landmarks
from workers.ai_editor.landmarks import VisualLandmarkService
from workers.rendering.media import MediaAbort


def face():
    return FaceBox(x=0.2, y=0.2, width=0.25, height=0.25)


def rgb():
    return np.zeros((100, 100, 3), dtype=np.uint8)


def models(tmp_path):
    result = {}
    for kind in ("face", "pose"):
        path = tmp_path / f"fictitious-{kind}.task"
        content = f"fictitious verified {kind} model".encode()
        path.write_bytes(content)
        result[f"{kind}_model_path"] = path
        result[f"{kind}_model_sha256"] = hashlib.sha256(content).hexdigest()
    return result


def fake_mediapipe(*, face_result=None, pose_result=None):
    opened = []
    detectors = []

    class Base:
        Delegate = SimpleNamespace(CPU="CPU")

        def __init__(self, **values):
            self.__dict__.update(values)

    class Detector:
        def __init__(self, result):
            self.result = result
            self.closed = False
            self.calls = 0

        def detect(self, image):
            self.calls += 1
            return self.result

        def close(self):
            self.closed = True

    def factory(kind, result):
        def create(options):
            opened.append((kind, options))
            detector = Detector(result)
            detectors.append(detector)
            return detector

        return SimpleNamespace(create_from_options=create)

    vision = SimpleNamespace(
        RunningMode=SimpleNamespace(IMAGE="IMAGE"),
        FaceDetectorOptions=SimpleNamespace,
        PoseLandmarkerOptions=SimpleNamespace,
        FaceDetector=factory("face", face_result or SimpleNamespace(detections=[])),
        PoseLandmarker=factory("pose", pose_result or SimpleNamespace(pose_landmarks=[])),
    )
    module = SimpleNamespace(
        tasks=SimpleNamespace(BaseOptions=Base, vision=vision),
        Image=SimpleNamespace,
        ImageFormat=SimpleNamespace(SRGB="SRGB"),
    )
    return module, opened, detectors


@pytest.mark.parametrize(
    "change",
    [
        {"x": -0.1}, {"width": 0.9}, {"height": 0}, {"confidence": float("nan")},
        {"kind": "identity"}, {"confidence": 1.1}, {"path": "private.mp4"},
    ],
)
def test_subject_regions_reject_unbounded_or_unimplemented_evidence(change):
    with pytest.raises(ValidationError):
        LandmarkRegion.model_validate(
            {"kind": "face", "x": 0.2, "y": 0.2, "width": 0.2, "height": 0.2, **change}
        )


@pytest.mark.parametrize(
    "data",
    [
        {"provider": "unavailable", "face_available": True},
        {"provider": "haar_fallback", "body_available": True},
        {"provider": "mediapipe_tasks", "face_available": True},
        {"provider": "mediapipe_tasks", "model_hashes": {"face": "a" * 64}},
        {"provider": "disabled", "boxes": [dict(kind="face", x=0.1, y=0.1, width=0.1, height=0.1)]},
    ],
)
def test_detectors_must_have_matching_provenance_and_availability(data):
    with pytest.raises(ValidationError):
        LandmarkSample.model_validate({"time_us": 1, **data})


def test_batch_rejects_reordered_or_duplicate_canonical_timestamps():
    one = LandmarkSample(time_us=1, provider="unavailable")
    two = LandmarkSample(time_us=2, provider="unavailable")
    for samples in ([one, one], [two, one]):
        with pytest.raises(ValidationError):
            LandmarkBatch(samples=samples)


@pytest.mark.parametrize("enabled,offline", [(False, True), (True, False)])
def test_disabled_or_unisolated_provider_never_reads_model_or_imports_native(
    monkeypatch, enabled, offline
):
    def forbidden(*args, **kwargs):
        pytest.fail("Native library/model access must be behind the offline guard")

    monkeypatch.setattr(landmarks.importlib, "import_module", forbidden)
    service = VisualLandmarkService(enabled=enabled, offline_verified=offline)
    monkeypatch.setattr(service, "_model", forbidden)
    result = service.analyze_rgb(rgb(), 7, fallback_faces=(face(),))
    assert result.provider == ("disabled" if not enabled else "haar_fallback")
    assert not result.body_available and not result.model_hashes
    assert bool(result.boxes) == enabled


def test_unverified_models_fall_back_without_loading_native_library(tmp_path, monkeypatch):
    configuration = models(tmp_path)
    configuration["face_model_sha256"] = "0" * 64
    configuration["pose_model_sha256"] = "0" * 64
    monkeypatch.setattr(
        landmarks.importlib, "import_module", lambda *_: pytest.fail("Unverified model imported")
    )
    result = VisualLandmarkService(offline_verified=True, **configuration).analyze_rgb(
        rgb(), 0, fallback_faces=(face(),)
    )
    assert result.provider == "haar_fallback"
    assert set(result.warnings) == {
        "MEDIAPIPE_FACE_MODEL_UNVERIFIED", "MEDIAPIPE_POSE_MODEL_UNVERIFIED"
    }


def test_verified_buffer_cpu_models_load_once_and_return_clipped_measured_boxes(
    tmp_path, monkeypatch
):
    configuration = models(tmp_path)
    detection = SimpleNamespace(
        categories=[SimpleNamespace(score=0.9)],
        bounding_box=SimpleNamespace(origin_x=-5, origin_y=30, width=30, height=25),
    )
    pose = [
        SimpleNamespace(x=0.3 + index / 100, y=0.2 + index / 100, visibility=0.8, presence=0.9)
        for index in range(33)
    ]
    module, opened, detectors = fake_mediapipe(
        face_result=SimpleNamespace(detections=[detection]),
        pose_result=SimpleNamespace(pose_landmarks=[pose]),
    )
    imports = []
    monkeypatch.setattr(
        landmarks.importlib, "import_module", lambda name: imports.append(name) or module
    )
    with VisualLandmarkService(offline_verified=True, **configuration) as service:
        first = service.analyze_rgb(rgb(), 123)
        service.analyze_rgb(rgb(), 456)
    assert imports == ["mediapipe"] and len(opened) == 2
    assert first.provider == "mediapipe_tasks" and first.face_available and first.body_available
    assert {region.kind for region in first.boxes} == {"face", "head", "body"}
    assert first.boxes[0].x == 0 and first.boxes[0].width == 0.25
    assert first.model_hashes == {
        "face": configuration["face_model_sha256"], "pose": configuration["pose_model_sha256"]
    }
    assert all(detector.closed and detector.calls == 2 for detector in detectors)
    for kind, options in opened:
        assert options.base_options.delegate == "CPU" and options.running_mode == "IMAGE"
        assert options.base_options.model_asset_buffer == configuration[f"{kind}_model_path"].read_bytes()
        if kind == "pose":
            assert options.num_poses == 2 and not options.output_segmentation_masks


def test_low_confidence_and_nonfinite_pose_points_do_not_invent_body(tmp_path, monkeypatch):
    pose = [SimpleNamespace(x=float("nan"), y=0.5, visibility=0.9, presence=0.9)] * 33
    module, _, _ = fake_mediapipe(pose_result=SimpleNamespace(pose_landmarks=[pose]))
    monkeypatch.setattr(landmarks.importlib, "import_module", lambda _: module)
    result = VisualLandmarkService(offline_verified=True, **models(tmp_path)).analyze_rgb(rgb(), 0)
    assert result.body_available and not result.boxes


@pytest.mark.parametrize("change", [{"timeout_seconds": 31}, {"cpu_threads": True}, {"offline_verified": 1}])
def test_invalid_service_configuration_is_rejected(change):
    with pytest.raises(ValueError):
        VisualLandmarkService(**change)


def test_settings_use_analysis_timeout_and_offline_guard_without_imports():
    settings = SimpleNamespace(visual_analysis_timeout_seconds=60, visual_offline_verified=True)
    service = VisualLandmarkService.from_settings(settings)
    assert service.timeout_seconds == 30 and service.offline_verified
    assert not service._initialized


class RecordedInput(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.recorded = b""

    def write(self, value):
        self.recorded += value
        return super().write(value)


class FakeProcess:
    def __init__(self, output, *, running=False):
        self.stdin = RecordedInput()
        self.stdout = io.BytesIO(output)
        self.pid = 43210
        self.returncode = None if running else 0
        self.terminated = self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated, self.returncode = True, -15

    def kill(self):
        self.killed, self.returncode = True, -9

    def wait(self, timeout):
        return self.returncode


def subprocess_fixture(monkeypatch, output, *, running=False, rss=10_000):
    process = FakeProcess(output, running=running)
    calls = []
    monitor = SimpleNamespace(
        Process=lambda pid: SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=rss)),
        NoSuchProcess=type("NoSuchProcess", (Exception,), {}),
        AccessDenied=type("AccessDenied", (Exception,), {}),
    )
    monkeypatch.setattr(landmarks.importlib, "import_module", lambda name: monitor)
    monkeypatch.setattr(
        landmarks.subprocess, "Popen", lambda *args, **kwargs: calls.append((args, kwargs)) or process
    )
    return process, calls


def batch_service(**kwargs):
    return VisualLandmarkService(
        offline_verified=True, face_model_path="/fictitious/model.task",
        face_model_sha256="a" * 64, **kwargs
    )


def test_batch_child_has_bounded_protocol_and_does_not_inherit_credentials(monkeypatch):
    output = LandmarkBatch(samples=[LandmarkSample(time_us=7, provider="unavailable")])
    process, calls = subprocess_fixture(monkeypatch, output.model_dump_json().encode())
    monkeypatch.setenv("STUDIO_LOCAL_API_TOKEN", "fictitious-secret-not-for-child")
    result = batch_service().analyze_samples((b"\xff\xd8fake\xff\xd9",), (7,))
    assert result[0].time_us == 7 and len(calls) == 1
    arguments, values = calls[0]
    assert arguments[0][-2:] == ["-m", "workers.ai_editor.landmark_worker"]
    assert values["shell"] is False and values["stderr"] == landmarks.subprocess.DEVNULL
    assert "STUDIO_LOCAL_API_TOKEN" not in values["env"]
    assert values["env"]["OMP_NUM_THREADS"] == "2"
    request = json.loads(process.stdin.recorded)
    assert request["times"] == [7] and set(request) == {
        "configuration", "images", "times", "fallback_faces"
    }


@pytest.mark.parametrize("failure", ["timestamp", "model", "json", "output_limit"])
def test_batch_rejects_mutated_or_unbounded_child_evidence(monkeypatch, failure):
    if failure == "timestamp":
        output = LandmarkBatch(samples=[LandmarkSample(time_us=8, provider="unavailable")]).model_dump_json().encode()
    elif failure == "model":
        output = LandmarkBatch(samples=[LandmarkSample(
            time_us=7, provider="mediapipe_tasks", face_available=True,
            model_hashes={"face": "b" * 64},
        )]).model_dump_json().encode()
    elif failure == "json":
        output = b"private native error must not be exposed"
    else:
        output = b"x" * (landmarks.MAX_OUTPUT_BYTES + 1)
    process, _ = subprocess_fixture(monkeypatch, output)
    result = batch_service().analyze_samples((b"\xff\xd8fake\xff\xd9",), (7,), fallback_faces=((face(),),))
    assert result[0].provider == "haar_fallback"
    assert result[0].warnings == [
        "MEDIAPIPE_OUTPUT_LIMIT" if failure == "output_limit" else "MEDIAPIPE_RESPONSE_INVALID"
    ]
    assert "private" not in result[0].model_dump_json()
    assert not process.terminated


@pytest.mark.parametrize("failure", ["timeout", "memory", "cancel"])
def test_stalled_child_is_terminated_and_cancellation_propagates(monkeypatch, failure):
    process, _ = subprocess_fixture(
        monkeypatch, b"", running=True,
        rss=landmarks.MAX_RSS_BYTES + 1 if failure == "memory" else 10_000,
    )
    calls = []

    def check():
        calls.append(True)
        if failure == "cancel" and len(calls) > 1:
            raise MediaAbort("fictitious_cancel", "Fixture cancelled")

    if failure == "cancel":
        with pytest.raises(MediaAbort, match="Fixture cancelled"):
            batch_service().analyze_samples((b"\xff\xd8fake\xff\xd9",), (7,), check=check)
    else:
        result = batch_service(timeout_seconds=0.01).analyze_samples(
            (b"\xff\xd8fake\xff\xd9",), (7,), check=check
        )
        assert result[0].warnings == [
            "MEDIAPIPE_ANALYSIS_TIMEOUT" if failure == "timeout" else "MEDIAPIPE_MEMORY_LIMIT"
        ]
    assert process.terminated and not process.killed


@pytest.mark.parametrize(
    "images,times",
    [((), (7,)), ((b"not-jpeg",), (7,)), ((b"\xff\xd8x\xff\xd9",), (True,)),
     ((b"\xff\xd8x\xff\xd9",) * 9, tuple(range(9))),
     ((b"\xff\xd8x\xff\xd9",) * 2, (7, 7))],
)
def test_invalid_batches_never_start_subprocess(monkeypatch, images, times):
    monkeypatch.setattr(
        landmarks.subprocess, "Popen", lambda *_, **__: pytest.fail("Unsafe batch started")
    )
    with pytest.raises(ValueError):
        batch_service().analyze_samples(images, times)
