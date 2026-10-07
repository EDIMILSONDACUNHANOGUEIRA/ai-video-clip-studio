"""Opt-in MediaPipe inference on the public astronaut fixture, offline only."""

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.schemas.understanding import VisualContext, VisualFrame
from workers.ai_editor.landmarks import VisualLandmarkService
from workers.ai_editor.subject_layout import SubjectAwareLayoutAgent
from workers.rendering.media import MediaAbort


def configuration():
    if os.getenv("STUDIO_TEST_VISUAL_OFFLINE") != "1":
        pytest.skip("Explicit isolated visual-model acceptance is disabled")
    names = (
        "STUDIO_MEDIAPIPE_FACE_MODEL_PATH", "STUDIO_MEDIAPIPE_FACE_MODEL_SHA256",
        "STUDIO_MEDIAPIPE_POSE_MODEL_PATH", "STUDIO_MEDIAPIPE_POSE_MODEL_SHA256",
    )
    values = [os.getenv(name) for name in names]
    assert all(values), "Both approved local models and hashes must be provided"
    return {
        "offline_verified": True,
        "face_model_path": values[0], "face_model_sha256": values[1],
        "pose_model_path": values[2], "pose_model_sha256": values[3],
    }


def fixture_jpeg():
    import cv2

    path = Path(os.getenv("STUDIO_TEST_FACE_IMAGE", "/test-face.png"))
    assert path.is_file(), "The explicitly selected public fixture is required"
    bgr = cv2.imread(str(path), cv2.IMREAD_COLOR)
    assert bgr is not None
    h, w = bgr.shape[:2]
    ratio = min(320 / w, 320 / h)
    resized = cv2.resize(bgr, (max(24, round(w * ratio)), max(24, round(h * ratio))))
    okay, encoded = cv2.imencode(".jpg", resized, [cv2.IMWRITE_JPEG_QUALITY, 75])
    assert okay
    return encoded.tobytes(), resized.shape[1], resized.shape[0]


def test_actual_offline_face_and_pose_models_produce_only_bounded_sampled_evidence():
    values = configuration()
    jpeg, width, height = fixture_jpeg()
    with VisualLandmarkService(**values) as service:
        samples = service.analyze_samples((jpeg, jpeg), (0, 1_000_000))
        metrics = service.last_process_metrics
    assert len(samples) == 2 and all(sample.provider == "mediapipe_tasks" for sample in samples)
    assert all(sample.face_available and sample.body_available for sample in samples)
    for sample in samples:
        assert sample.model_hashes == {
            "face": values["face_model_sha256"], "pose": values["pose_model_sha256"]
        }
        assert any(region.kind == "face" for region in sample.boxes)
        assert any(region.kind == "head" for region in sample.boxes)
        assert all(
            0 <= region.x < region.x + region.width <= 1.000001
            and 0 <= region.y < region.y + region.height <= 1.000001
            for region in sample.boxes
        )
        assert {region.kind for region in sample.boxes} <= {"face", "head", "body"}
        assert "identity" not in sample.model_dump_json()
    assert metrics and metrics["status"] == "completed"
    assert metrics["peak_child_rss_bytes"] is not None
    assert metrics["peak_child_rss_bytes"] <= metrics["rss_limit_bytes"]
    visual = VisualContext(frames=[
        VisualFrame(
            time_us=sample.time_us, reasons=["coverage"], brightness=0.5,
            sha256=hashlib.sha256(jpeg).hexdigest(), landmarks=sample,
        ) for sample in samples
    ])
    decision = SubjectAwareLayoutAgent().configure(
        "Minimal", visual, {"mode": "fit"}, width, height, 0, 2_000_000,
    )
    assert decision.reason in {
        "original_position_clear", "sampled_safe_position", "no_safe_position"
    }
    assert decision.observed_regions
    assert "SUBJECT_LAYOUT_SPARSE_EVIDENCE" in decision.warnings


def test_actual_analysis_cancel_stops_only_its_disposable_child(monkeypatch):
    values = configuration()
    jpeg, _, _ = fixture_jpeg()
    from workers.ai_editor import landmarks

    original = landmarks.subprocess.Popen
    children = []

    def start(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(landmarks.subprocess, "Popen", start)
    checks = []

    def cancel():
        checks.append(True)
        if len(checks) >= 3:
            raise MediaAbort("fixture_cancelled", "Fictitious cancellation")

    service = VisualLandmarkService(**values)
    with pytest.raises(MediaAbort, match="Fictitious cancellation"):
        service.analyze_samples((jpeg,) * 8, tuple(i * 1_000_000 for i in range(8)), check=cancel)
    assert len(children) == 1 and children[0].poll() is not None
    assert service.last_process_metrics["status"] == "interrupted"


def test_missing_models_have_explicit_fallback_without_native_inference():
    configuration()  # Keep this real acceptance in the explicit isolated run.
    jpeg, _, _ = fixture_jpeg()
    service = VisualLandmarkService.from_settings(SimpleNamespace(visual_offline_verified=True))
    sample, = service.analyze_samples((jpeg,), (0,))
    assert sample.provider == "unavailable" and not sample.face_available and not sample.body_available
    assert sample.warnings == ["MEDIAPIPE_MODELS_UNAVAILABLE"]
    assert service.last_process_metrics is None
