"""Opt-in actual CPU OpenCLIP weights; no model or fixture is downloaded here."""

import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.real_media


def test_actual_openclip_offline_weights_are_finite_hash_pinned_and_cache_reused(tmp_path):
    path = os.environ.get("STUDIO_TEST_OPENCLIP_MODEL_PATH")
    checksum = os.environ.get("STUDIO_TEST_OPENCLIP_MODEL_SHA256")
    image = os.environ.get("STUDIO_TEST_OPENCLIP_IMAGE_PATH")
    if not path or not checksum or not image:
        pytest.skip(
            "Pesos e fixture OpenCLIP locais não configurados; inferência real não executada."
        )
    assert Path(path).is_file() and Path(image).is_file()
    from scripts.benchmark_semantic_media import run_benchmark

    report = run_benchmark(
        model_path=path,
        model_sha256=checksum,
        image_path=image,
        cache_root=tmp_path / "cache",
    )
    assert report["passed"], report
    assert report["quality_assessed"] is False
    assert report["embedding_dimensions"] == [512]
    assert report["cold"]["metrics"]["provider_calls"] == 1
    assert report["warm"]["metrics"]["provider_calls"] == 0
    assert report["warm"]["metrics"]["cache_hits"] == 9
    assert all(
        -1 <= item["cosine"] <= 1 for sample in report["samples"] for item in sample["matches"]
    )
    process = report["cold"]["inference_process"]
    assert process["status"] == "passed" and process["cpu_threads"] == 2
    assert process["peak_rss_bytes"] > 0
