"""Opt-in CPU OpenCLIP cold/warm benchmark on a public fixture and a synthetic drawing.

This measures compatibility, latency, sampled working set and cache reuse. It does
not establish general semantic accuracy, object detection, identities or editing quality.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4


def _digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def fixture_samples(image_path):
    """Read only the explicitly provided public image; strip metadata in memory."""
    from PIL import Image, ImageDraw

    with Image.open(image_path) as image:
        photo = image.convert("RGB")
        photo.thumbnail((320, 320))
        stream = io.BytesIO()
        photo.save(stream, format="JPEG", quality=75)
        face = stream.getvalue()
    landscape = Image.new("RGB", (320, 180), (95, 165, 220))
    drawing = ImageDraw.Draw(landscape)
    drawing.polygon(
        [(0, 110), (60, 45), (115, 105), (200, 65), (270, 100), (320, 75), (320, 180), (0, 180)],
        fill=(36, 115, 42),
    )
    for x in (35, 100, 235, 285):
        drawing.rectangle((x, 115, x + 6, 165), fill=(85, 55, 30))
        drawing.polygon([(x - 22, 130), (x + 3, 80), (x + 28, 130)], fill=(20, 85, 30))
    stream = io.BytesIO()
    landscape.save(stream, format="JPEG", quality=75)
    return face, stream.getvalue()


def run_benchmark(*, model_path, model_sha256, image_path, cache_root):
    from storage.local import LocalStorageProvider
    from workers.semantic.indexer import SemanticMediaIndexer

    model_path, image_path, cache_root = Path(model_path), Path(image_path), Path(cache_root)
    # Each benchmark receives a new directory; never reuse/overwrite an existing user's cache.
    cache_root.mkdir(parents=True, exist_ok=False)
    model_before, image_before = _digest(model_path), _digest(image_path)
    images = fixture_samples(image_path)
    storage = LocalStorageProvider(cache_root)
    settings = SimpleNamespace(
        openclip_enabled=True,
        openclip_model_path=model_path,
        openclip_model_sha256=model_sha256,
        visual_analysis_timeout_seconds=30,
        visual_cpu_threads=2,
        ffmpeg_path="unused-no-video-decoding",
        ffprobe_path="unused-no-video-decoding",
    )
    project_id = UUID("00000000-0000-4000-8000-000000000831")
    started = time.monotonic()
    cold = SemanticMediaIndexer.from_settings(settings, storage, project_id)
    cold_summary = cold.describe_samples(images, (0, 1_000_000))
    cold_elapsed = time.monotonic() - started
    cached = {path: _digest(path) for path in cache_root.rglob("*.json")}
    started = time.monotonic()
    warm = SemanticMediaIndexer.from_settings(settings, storage, project_id)
    warm_summary = warm.describe_samples(images, (0, 1_000_000))
    warm_elapsed = time.monotonic() - started
    dimensions = sorted({len(vector) for _timestamp, vector in cold._source_vectors})
    preservation = {
        "model_sha256_unchanged": model_before == _digest(model_path),
        "fixture_sha256_unchanged": image_before == _digest(image_path),
        "cache_sha256_unchanged": all(_digest(path) == value for path, value in cached.items()),
    }
    checks = {
        **preservation,
        "real_inference_available": cold_summary["available"] and warm_summary["available"],
        "model_sha256_expected": model_before == model_sha256,
        "embedding_dimension_512": dimensions == [512],
        "warm_provider_calls_zero": warm.metrics["provider_calls"] == 0,
        "summary_identical": cold_summary == warm_summary,
        "cache_entries_expected": len(cached) == 9,
    }
    return {
        "version": "semantic-media-benchmark-v1",
        "passed": all(checks.values()),
        "quality_assessed": False,
        "scope": "one_public_face_fixture_and_one_synthetic_landscape_drawing",
        "model": "ViT-B-32",
        "model_sha256": model_before,
        "fixture_sha256": image_before,
        "sample_sha256": [hashlib.sha256(content).hexdigest() for content in images],
        "cpu_threads": 2,
        "embedding_dimensions": dimensions,
        "cold": {
            "elapsed_seconds_including_weight_hash": round(cold_elapsed, 6),
            "metrics": dict(cold.metrics),
            "inference_process": cold.provider.last_run_metrics if cold.provider else None,
        },
        "warm": {
            "elapsed_seconds_including_weight_hash": round(warm_elapsed, 6),
            "metrics": dict(warm.metrics),
            "inference_process": warm.provider.last_run_metrics if warm.provider else None,
        },
        "samples": cold_summary["samples"],
        "warnings": sorted(set(cold_summary["warnings"] + warm_summary["warnings"])),
        "checks": checks,
        "limitations": [
            "Similarity scores are not calibrated probabilities or object detections.",
            "The drawing does not establish natural-image classification accuracy.",
            "Working set is sampled approximately every 100 ms, not an OS maximum.",
            "Warm cache avoids model inference but still hashes the immutable local weights.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-path", required=True, type=Path)
    parser.add_argument("--model-sha256", required=True)
    parser.add_argument("--image-path", required=True, type=Path)
    parser.add_argument("--cache-parent", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    arguments = parser.parse_args()
    if arguments.output.exists():
        parser.error("O arquivo de resultado já existe e foi preservado.")
    try:
        report = run_benchmark(
            model_path=arguments.model_path,
            model_sha256=arguments.model_sha256,
            image_path=arguments.image_path,
            cache_root=arguments.cache_parent / ("semantic-benchmark-" + uuid4().hex),
        )
    except Exception:
        report = {
            "version": "semantic-media-benchmark-v1",
            "passed": False,
            "quality_assessed": False,
            "warnings": ["OPENCLIP_BENCHMARK_FAILED"],
        }
    with arguments.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, allow_nan=False, indent=2)
    # Only the path-free measured report is printed; credentials and private media are not read.
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
