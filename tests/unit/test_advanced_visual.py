"""Bounded contracts, genuine ByteTrack math, and explicitly simulated process guards."""
import hashlib
import json
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from backend.schemas.advanced_visual import SegmentationReport, SubjectROI, TrackingReport
from backend.schemas.landmarks import LandmarkBatch
from workers.advanced import segmentation
from workers.advanced.segmentation import SubjectSegmentationService, verify_sam_bundle
from workers.advanced.tracking import SampledTrackingService

ROI = {"x": 0.2, "y": 0.1, "width": 0.3, "height": 0.4}
JPEG = b"\xff\xd8simulated IPC fixture"


def sample(time_us, *, x=0.2, score=0.9, empty=False):
    return {"time_us": time_us, "provider": "haar_fallback", "face_available": True,
            "boxes": [] if empty else [{"kind": "face", "x": x, "y": 0.1,
                                        "width": 0.3, "height": 0.4, "confidence": score}]}


def tracking():
    pytest.importorskip("scipy", reason="Actual ByteTrack association requires local SciPy")
    return SampledTrackingService(enabled=True, offline_verified=True)


def test_tracking_missing_optional_provider_returns_unavailable(monkeypatch):
    assert SampledTrackingService().analyze({"samples": []}).warnings == ["TRACKING_DISABLED"]
    assert SampledTrackingService(enabled=True).readiness()["reason"] == "TRACKING_OFFLINE_GUARD_REQUIRED"
    monkeypatch.setattr("workers.advanced.tracking.importlib.util.find_spec", lambda _: None)
    assert SampledTrackingService(enabled=True, offline_verified=True).readiness()["reason"] == "SCIPY_UNAVAILABLE"


def test_actual_bytetrack_two_stage_keeps_low_confidence_matched_observation():
    batch = LandmarkBatch.model_validate({"samples": [sample(0), sample(100000, x=0.205, score=0.3), sample(200000, x=0.21)]})
    report = tracking().analyze(batch)
    assert report.available and report.anonymous and not report.continuous_tracking
    assert [row.regions[0].track_id for row in report.samples] == [1, 1, 1]
    assert report.samples[1].regions[0].x == pytest.approx(0.205)
    assert report.samples[1].regions[0].score == 0.3
    assert "SAMPLED_TRACKS_NOT_IDENTITY_OR_CONTINUOUS_MOTION" in report.warnings


def test_actual_bytetrack_empty_samples_export_no_prediction_and_gap_resets():
    batch = {"samples": [sample(0), sample(100000, empty=True), sample(2000001)]}
    report = tracking().analyze(batch)
    assert report.samples[1].regions == []
    assert report.samples[0].regions[0].track_id != report.samples[2].regions[0].track_id
    assert "SPARSE_TIME_GAP_RESETS_ASSOCIATION" in report.warnings


def test_actual_missing_confidence_is_reported_as_missing():
    report = tracking().analyze({"samples": [sample(0, score=None)]})
    assert report.samples[0].regions[0].score is None
    assert "MISSING_SCORE_USES_FIXED_ASSOCIATION_THRESHOLD" in report.warnings


def test_actual_scipy_partial_assignment_does_not_discard_legal_match():
    tracking()
    from workers.advanced.bytetrack.matching import linear_assignment
    matches, unmatched_a, unmatched_b = linear_assignment(np.array([[0.1, 0.9], [0.9, 2.0]]), 0.5)
    assert matches.tolist() == [[0, 0]]
    assert unmatched_a == unmatched_b == (1,)


def test_tracking_bounds_and_cancellation():
    with pytest.raises(ValidationError):
        SampledTrackingService().analyze({"samples": [sample(i) for i in range(9)]})
    with pytest.raises(ValidationError):
        TrackingReport(available=False, samples=[{"time_us": 0}])
    def abort():
        raise RuntimeError("cancelled by test")
    with pytest.raises(RuntimeError, match="cancelled"):
        tracking().analyze({"samples": [sample(0)]}, check=abort)


@pytest.mark.parametrize("region", [{**ROI, "x": 0.9}, {**ROI, "width": 0.0}, {**ROI, "x": float("nan")}, {**ROI, "arbitrary": True}])
def test_roi_rejects_invalid_or_extra_coordinates(region):
    with pytest.raises(ValidationError):
        SubjectROI.model_validate(region)


def test_sam2_report_requires_complete_derivative_evidence():
    with pytest.raises(ValidationError):
        SegmentationReport(available=True, time_us=0, region=SubjectROI(**ROI))
    with pytest.raises(ValidationError):
        SegmentationReport(available=False, time_us=0, region=SubjectROI(**ROI), width=1)


@pytest.mark.parametrize("options", [{"enabled": "true"}, {"timeout_seconds": True}, {"timeout_seconds": "30"}, {"timeout_seconds": float("inf")}, {"cpu_threads": 8}, {"max_memory_mb": 4096}])
def test_sam2_invalid_runtime_configuration(options):
    with pytest.raises(ValueError, match="CONFIGURATION_INVALID"):
        SubjectSegmentationService(**options)


def fake_source(directory):
    source = directory / "source"
    (source / "sam2").mkdir(parents=True)
    path = source / "sam2" / "__init__.py"
    path.write_bytes(b"# fixture only, never imported\n")
    manifest = [{"commit": segmentation.SOURCE_COMMIT, "path": "source/sam2/__init__.py",
                 "bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}]
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return source, hashlib.sha256(manifest_path.read_bytes()).hexdigest()


def test_sam2_source_manifest_checksum_code_tamper_and_rogue_import_rejected(tmp_path):
    source, digest = fake_source(tmp_path)
    assert verify_sam_bundle(source, digest) == source
    with pytest.raises(ValueError, match="MANIFEST_UNVERIFIED"):
        verify_sam_bundle(source, "0" * 64)
    (source / "sam2" / "rogue.pyd").write_bytes(b"simulated untrusted extension")
    with pytest.raises(ValueError, match="FILES_MISMATCH"):
        verify_sam_bundle(source, digest)
    (source / "sam2" / "__init__.py").write_bytes(b"# changed\n")
    with pytest.raises(ValueError, match="FILE_UNVERIFIED"):
        verify_sam_bundle(source, digest)


def test_sam2_disabled_and_offline_guard_create_no_derivatives():
    value = SubjectSegmentationService().segment(JPEG, ROI, time_us=0)
    assert value["report"]["warnings"] == ["SAM2_DISABLED"]
    assert value["mask_png"] is value["overlay_png"] is None
    assert SubjectSegmentationService(enabled=True).readiness()["reason"] == "SAM2_OFFLINE_GUARD_REQUIRED"


@pytest.mark.parametrize("data,time_us", [(b"PNG", 0), (JPEG, -1), (JPEG, True), (b"\xff\xd8" + b"x" * 180000, 0)])
def test_sam2_sample_limits_before_model_loading(data, time_us):
    with pytest.raises(ValueError, match="SAMPLE_INVALID"):
        SubjectSegmentationService().segment(data, ROI, time_us=time_us)


def simulated_child(monkeypatch, *, rss=0, output=None):
    state = {"killed": False, "waited": False}
    class Process:
        pid = 123
        returncode = None
        def poll(self):
            return 0 if state["killed"] else None
        def kill(self):
            state["killed"] = True
        def wait(self, timeout):
            state["waited"] = True
    def spawn(*args, **kwargs):
        assert kwargs["shell"] is False
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        assert kwargs["env"]["CUDA_VISIBLE_DEVICES"] == ""
        if output:
            kwargs["stdout"].write(output)
        return Process()
    monkeypatch.setattr(segmentation.subprocess, "Popen", spawn)
    class MonitorError(Exception):
        pass
    monitor = SimpleNamespace(Process=lambda _: SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=rss)), Error=MonitorError, NoSuchProcess=MonitorError)
    monkeypatch.setitem(sys.modules, "psutil", monitor)
    service = SubjectSegmentationService(timeout_seconds=0.01, max_memory_mb=512)
    monkeypatch.setattr(service, "readiness", lambda: {"available": True})
    return service, state


@pytest.mark.parametrize("kind", ["timeout", "memory", "output"])
def test_simulated_child_guards_kill_and_reap(monkeypatch, kind):
    service, state = simulated_child(monkeypatch, rss=513 * 1024**2 if kind == "memory" else 0,
                                     output=b"x" * (segmentation.MAX_OUTPUT_BYTES + 1) if kind == "output" else None)
    if kind != "timeout":
        service.timeout_seconds = 1
    result = service.segment(JPEG, ROI, time_us=0)
    assert result["report"]["warnings"] == [f"SAM2_{kind.upper()}_LIMIT" if kind != "timeout" else "SAM2_TIMEOUT"]
    assert result["mask_png"] is result["overlay_png"] is None
    assert state == {"killed": True, "waited": True}


@pytest.mark.parametrize("exception", [ValueError, RuntimeError])
def test_simulated_child_cancellation_propagates_and_reaps(monkeypatch, exception):
    service, state = simulated_child(monkeypatch)
    calls = 0
    def abort():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise exception("test cancellation")
    with pytest.raises(exception, match="cancellation"):
        service.segment(JPEG, ROI, time_us=0, check=abort)
    assert state == {"killed": True, "waited": True}
    assert service.last_process_metrics["outcome"] == "SAM2_INTERRUPTED"
