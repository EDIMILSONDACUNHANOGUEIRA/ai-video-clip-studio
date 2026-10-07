"""Real fictional decoding/cache/ranking with explicit fake embeddings, not model quality."""

import hashlib
import subprocess
from uuid import UUID

import cv2
import pytest
import test_clips_real as real_media

from backend.schemas.editing import EditingContext, OwnedVisualAsset
from storage.local import LocalStorageProvider
from workers.semantic.indexer import SemanticMediaIndexer

pytestmark = pytest.mark.real_media
runner = real_media.runner
PROJECT = UUID("00000000-0000-4000-8000-000000000821")


class PixelFixtureProvider:
    """Color fixture oracle; deliberately never presented as OpenCLIP inference."""

    model_sha256 = "f" * 64

    def __init__(self):
        self.calls = 0

    def encode(self, images, texts, *, timeout_seconds, check):
        import numpy as np

        self.calls += 1
        vectors = []
        for content in images:
            check()
            pixels = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
            assert pixels is not None and pixels.shape[0] <= 320 and pixels.shape[1] <= 320
            # JPEG BGR -> RGB means, safe finite nonzero vectors.
            b, g, r = pixels.mean(axis=(0, 1))
            vectors.append((float(r), float(g), float(b)))
        return tuple(vectors), tuple(
            (1, 0, 0) if "technology computer" in text else (0, 1, 0) for text in texts
        )


def _video(runner, destination, color):
    result = subprocess.run(
        [
            runner.ffmpeg_path,
            "-v",
            "error",
            "-nostdin",
            "-n",
            "-f",
            "lavfi",
            "-i",
            f"color={color}:size=320x180:rate=30:duration=2",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(destination),
        ],
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0


def test_real_owned_asset_preview_ranking_caches_vectors_and_preserves_all_sources(
    runner, tmp_path
):
    source, blue, red = tmp_path / "source.mp4", tmp_path / "blue.mp4", tmp_path / "red.mp4"
    _video(runner, source, "red")
    _video(runner, blue, "blue")
    _video(runner, red, "red")
    hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, blue, red)}
    storage = LocalStorageProvider(tmp_path / "cache-only")
    provider = PixelFixtureProvider()
    indexer = SemanticMediaIndexer(
        provider=provider, storage=storage, project_id=PROJECT, runner=runner
    )
    sampled = indexer._asset_image(source)
    assert sampled.startswith(b"\xff\xd8\xff")
    summary = indexer.describe_samples((sampled,), (0,))
    assert summary["available"] and summary["samples"][0]["matches"][0]["topic"] == "technology"
    context = EditingContext.model_validate(
        {
            "video_id": UUID("00000000-0000-4000-8000-000000000822"),
            "source_duration_us": 2_000_000,
            "start_us": 0,
            "end_us": 2_000_000,
            "segments": [
                {
                    "start_us": 0,
                    "end_us": 2_000_000,
                    "text": "Python software e computadores.",
                }
            ],
        }
    )
    candidates = tuple(
        (
            OwnedVisualAsset(
                artifact_id=f"00000000-0000-4000-8000-{i:012d}",
                sha256=hashes[path],
                kind="video",
                topic="technology",
                duration_us=2_000_000,
                eligible_segment_indices=[0],
            ),
            str(path),
        )
        for i, path in enumerate((blue, red), start=1)
    )
    verified = []

    def verify(key, expected):
        from pathlib import Path

        path = Path(key)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == expected
        verified.append(path)
        return path

    selected = indexer.rank_catalog(candidates, context, verify)
    assert selected[0] == candidates[1][0] and set(verified) == {blue, red}
    assert indexer.catalog_report()[0]["artifact_id"] == selected[0].artifact_id
    assert provider.calls == 2
    calls = provider.calls
    before_cache = {p: p.read_bytes() for p in storage.root.rglob("*.json")}
    # Reanalysis reuses immutable frame/text/asset embeddings; it may still decode a small preview.
    second = SemanticMediaIndexer(
        provider=provider, storage=storage, project_id=PROJECT, runner=runner
    )
    assert second.describe_samples((sampled,), (0,)) == summary
    assert second.rank_catalog(candidates, context, verify) == selected
    assert provider.calls == calls
    assert all(p.read_bytes() == previous for p, previous in before_cache.items())
    assert all(
        hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in hashes.items()
    )


def test_real_missing_optional_model_does_not_decode_or_modify_source(runner, tmp_path, settings):
    source = tmp_path / "source.mp4"
    _video(runner, source, "green")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    settings.ffmpeg_path, settings.ffprobe_path = runner.ffmpeg_path, runner.ffprobe_path
    settings.openclip_enabled = True
    settings.openclip_model_path = tmp_path / "never-downloaded.safetensors"
    settings.openclip_model_sha256 = "a" * 64
    indexer = SemanticMediaIndexer.from_settings(
        settings, LocalStorageProvider(tmp_path / "cache"), PROJECT
    )
    assert not indexer.describe_samples((), ())["available"]
    assert indexer.warnings == ["OPENCLIP_MODEL_UNAVAILABLE"]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
