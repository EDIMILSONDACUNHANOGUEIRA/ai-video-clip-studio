"""Actual local SAM2 tiny CPU inference on the public fixture; requires explicit paths."""
import hashlib
import io
import json
import os
import time
from pathlib import Path

import numpy as np
import pytest

from backend.schemas.advanced_visual import SegmentationReport
from workers.advanced.segmentation import MODEL_SHA, SubjectSegmentationService


@pytest.fixture
def actual_sam2():
    model = os.environ.get("STUDIO_TEST_SAM2_MODEL_PATH")
    source = os.environ.get("STUDIO_TEST_SAM2_SOURCE_ROOT")
    digest = os.environ.get("STUDIO_TEST_SAM2_SOURCE_MANIFEST_SHA256")
    fixture = os.environ.get("STUDIO_TEST_SAM2_PUBLIC_FIXTURE")
    if not all((model, source, digest, fixture)):
        pytest.skip("Actual SAM2 CPU inference requires explicit local verified bundle and public fixture")
    from PIL import Image
    with Image.open(fixture) as image:
        image.thumbnail((512, 512))
        output = io.BytesIO()
        image.convert("RGB").save(output, format="JPEG", quality=85)
    service = SubjectSegmentationService(enabled=True, offline_verified=True,
        model_path=model, model_sha256=MODEL_SHA, source_root=source,
        source_manifest_sha256=digest, timeout_seconds=30, cpu_threads=2, max_memory_mb=2048)
    assert service.readiness()["available"], service.readiness()
    return service, output.getvalue(), Path(fixture)


def test_actual_sam2_cpu_one_explicit_roi_produces_nonempty_mask_and_overlay(actual_sam2):
    from PIL import Image
    service, jpeg, fixture = actual_sam2
    model_digest = hashlib.sha256(Path(service.model_path).read_bytes()).hexdigest()
    fixture_digest = hashlib.sha256(fixture.read_bytes()).hexdigest()
    manifest_path = Path(service.source_root).parent / "manifest.json"
    manifest_digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    roi = {"x": 0.30, "y": 0.04, "width": 0.35, "height": 0.42}
    started = time.monotonic()
    result = service.segment(jpeg, roi, time_us=500000)
    elapsed = time.monotonic() - started
    report = SegmentationReport.model_validate(result["report"])
    assert report.available, (report.warnings, service.last_process_metrics)
    assert report.model_sha256 == model_digest == MODEL_SHA
    assert report.source_sample_sha256 == hashlib.sha256(jpeg).hexdigest()
    with Image.open(io.BytesIO(result["mask_png"])) as image:
        pixels = np.asarray(image)
        assert image.size == (report.width, report.height)
    assert set(np.unique(pixels)) == {0, 255}
    assert np.mean(pixels > 0) == pytest.approx(report.mask_area_ratio)
    with Image.open(io.BytesIO(jpeg)) as image:
        original = np.asarray(image.convert("RGB"))
    with Image.open(io.BytesIO(result["overlay_png"])) as image:
        overlay = np.asarray(image)
    assert np.array_equal(original[pixels == 0], overlay[pixels == 0])
    assert np.any(original[pixels > 0] != overlay[pixels > 0])
    assert fixture_digest == hashlib.sha256(fixture.read_bytes()).hexdigest()
    assert model_digest == hashlib.sha256(Path(service.model_path).read_bytes()).hexdigest()
    assert manifest_digest == hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    assert service.last_process_metrics["outcome"] == "completed"
    assert service.last_process_metrics["elapsed_seconds"] <= 30.5
    assert service.last_process_metrics["peak_rss_bytes"] <= 2048 * 1024**2
    destination = os.environ.get("STUDIO_TEST_SAM2_RESULTS")
    if destination:
        target = Path(destination)
        with (target / "sam2-mask.png").open("xb") as stream:
            stream.write(result["mask_png"])
        with (target / "sam2-overlay.png").open("xb") as stream:
            stream.write(result["overlay_png"])
        evidence = {"report": report.model_dump(mode="json"), "process_metrics": service.last_process_metrics,
                    "end_to_end_seconds": elapsed, "public_fixture_sha256": fixture_digest,
                    "source_manifest_sha256": manifest_digest, "device": "cpu", "network": "none",
                    "original_unchanged": True, "model_unchanged": True, "source_manifest_unchanged": True}
        with (target / "sam2-cpu-evidence.json").open("x", encoding="utf-8") as stream:
            json.dump(evidence, stream, indent=2, allow_nan=False)


def test_actual_sam2_child_timeout_returns_unavailable_and_no_derivatives(actual_sam2):
    service, jpeg, _ = actual_sam2
    service.timeout_seconds = 0.05
    result = service.segment(jpeg, {"x": 0.3, "y": 0.04, "width": 0.35, "height": 0.42}, time_us=0)
    assert not result["report"]["available"]
    assert result["report"]["warnings"] == ["SAM2_TIMEOUT"]
    assert result["mask_png"] is result["overlay_png"] is None
    assert service.last_process_metrics["elapsed_seconds"] < 2
