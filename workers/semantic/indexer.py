"""Project-scoped immutable embeddings and conservative visual catalog ranking."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
import time
from pathlib import Path
from uuid import UUID

from backend.core.errors import DomainError
from backend.schemas.assets import PUBLIC_TOPICS
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError
from workers.semantic.providers import (
    MODEL,
    PREPROCESS,
    OpenCLIPProvider,
    SemanticError,
    normalize_vector,
    validate_image,
)

TOPICS = (
    "technology",
    "data_center",
    "artificial_intelligence",
    "education",
    "nature",
    "business",
    "gaming",
)
PROMPTS = tuple("A photo of " + PUBLIC_TOPICS[topic] for topic in TOPICS)
CACHE_VERSION = "semantic-embedding-cache-v1"
MAX_CACHE_BYTES = 96 * 1024


def cosine(left, right):
    a, b = normalize_vector(left), normalize_vector(right)
    if len(a) != len(b):
        raise SemanticError("OPENCLIP_EMBEDDING_INVALID")
    return max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b, strict=True))))


class EmbeddingCache:
    """Cache paths never contain user filenames, transcript text or model paths."""

    def __init__(self, storage, project_id, model_sha256, *, preprocess=PREPROCESS):
        self.storage = storage
        self.project_id = str(UUID(str(project_id)))
        if not isinstance(model_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", model_sha256):
            raise SemanticError("OPENCLIP_CONFIGURATION_INVALID")
        self.model_sha256 = model_sha256
        self.preprocess = preprocess

    def identity(self, kind, content_hash):
        if kind not in {"image", "text"} or not re.fullmatch(r"[a-f0-9]{64}", content_hash):
            raise SemanticError("OPENCLIP_CACHE_INVALID")
        return {
            "version": CACHE_VERSION,
            "project_id": self.project_id,
            "model": MODEL,
            "model_sha256": self.model_sha256,
            "preprocess": self.preprocess,
            "kind": kind,
            "content_sha256": content_hash,
        }

    def key(self, kind, content_hash):
        identity = self.identity(kind, content_hash)
        digest = hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("ascii")
        ).digest()
        # The full UUID remains in the hashed/revalidated envelope. Compact encoding
        # retains all 256 bits and leaves headroom under Windows' legacy path limit.
        encoded = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return f"sc/{encoded}.json"

    @staticmethod
    def _vector_hash(vector):
        return hashlib.sha256(
            json.dumps(list(vector), separators=(",", ":"), allow_nan=False).encode("ascii")
        ).hexdigest()

    def get(self, kind, content_hash):
        key = self.key(kind, content_hash)
        try:
            path = self.storage.resolve(key)
            if not path.exists():
                return None
            if not 1 <= path.stat().st_size <= MAX_CACHE_BYTES:
                raise SemanticError("OPENCLIP_CACHE_INVALID")
            with self.storage.open(key) as stream:
                raw = stream.read(MAX_CACHE_BYTES + 1)
            if len(raw) > MAX_CACHE_BYTES:
                raise SemanticError("OPENCLIP_CACHE_INVALID")
            document = json.loads(raw)
            expected = self.identity(kind, content_hash)
            if not isinstance(document, dict) or set(document) != {
                *expected,
                "vector",
                "vector_sha256",
            }:
                raise SemanticError("OPENCLIP_CACHE_INVALID")
            if any(document[k] != v for k, v in expected.items()):
                raise SemanticError("OPENCLIP_CACHE_INVALID")
            vector = normalize_vector(document["vector"])
            if self._vector_hash(document["vector"]) != document["vector_sha256"]:
                raise SemanticError("OPENCLIP_CACHE_INVALID")
            return vector
        except SemanticError:
            raise
        except (OSError, ValueError, TypeError, DomainError):
            raise SemanticError("OPENCLIP_CACHE_UNAVAILABLE") from None

    def put(self, kind, content_hash, vector):
        vector = normalize_vector(vector)
        document = {
            **self.identity(kind, content_hash),
            "vector": list(vector),
            "vector_sha256": self._vector_hash(vector),
        }
        content = json.dumps(document, separators=(",", ":"), allow_nan=False).encode("ascii")
        key = self.key(kind, content_hash)
        try:
            self.storage.put(key, io.BytesIO(content), MAX_CACHE_BYTES)
        except DomainError as exc:
            if exc.code != "OBJECT_EXISTS":
                raise SemanticError("OPENCLIP_CACHE_UNAVAILABLE") from None
            # A racing worker may have completed the same immutable content-addressed entry.
            stored = self.get(kind, content_hash)
            if (
                stored is None
                or len(stored) != len(vector)
                or any(abs(a - b) > 1e-6 for a, b in zip(stored, vector, strict=True))
            ):
                raise SemanticError("OPENCLIP_CACHE_INVALID") from None
        except OSError:
            raise SemanticError("OPENCLIP_CACHE_UNAVAILABLE") from None


class SemanticMediaIndexer:
    MAX_FRAMES = 8
    MAX_CANDIDATES = 32

    def __init__(
        self,
        *,
        provider=None,
        storage=None,
        project_id=None,
        check=lambda: None,
        timeout_seconds=30,
        enabled=True,
        warnings=(),
        runner=None,
    ):
        if (
            type(timeout_seconds) not in {int, float}
            or not math.isfinite(timeout_seconds)
            or not 0 < timeout_seconds <= 30
            or type(enabled) is not bool
        ):
            raise SemanticError("OPENCLIP_CONFIGURATION_INVALID")
        self.provider, self.check = provider, check
        self.enabled, self.warnings = enabled, list(warnings)
        self.deadline = time.monotonic() + timeout_seconds
        self.runner = runner
        self.cache = (
            EmbeddingCache(storage, project_id, provider.model_sha256)
            if storage is not None and provider is not None
            else None
        )
        self._source_vectors = ()
        self._topic_vectors = ()
        self._catalog = []
        self.metrics = {"cache_hits": 0, "cache_misses": 0, "provider_calls": 0}

    @classmethod
    def from_settings(cls, settings, storage, project_id, check=lambda: None):
        enabled = getattr(settings, "openclip_enabled", False)
        timeout = min(30, getattr(settings, "visual_analysis_timeout_seconds", 30))
        threads = min(2, getattr(settings, "visual_cpu_threads", 2))
        warnings, provider = [], None
        if enabled:
            try:
                from workers.gpu.offload import GpuOffload

                provider = OpenCLIPProvider(
                    getattr(settings, "openclip_model_path", ""),
                    getattr(settings, "openclip_model_sha256", ""),
                    cpu_threads=threads,
                    check=check,
                    offload=GpuOffload.from_settings(settings),
                )
            except SemanticError as exc:
                warnings.append(exc.code)
        return cls(
            provider=provider,
            storage=storage,
            project_id=project_id,
            check=check,
            timeout_seconds=timeout,
            enabled=enabled,
            warnings=warnings,
            runner=FFmpegRunner(
                getattr(settings, "ffmpeg_path", "ffmpeg"),
                getattr(settings, "ffprobe_path", "ffprobe"),
                timeout,
                cpu_threads=threads,
            )
            if enabled and provider is not None
            else None,
        )

    def _check(self):
        # Owner cancellation/lease exceptions propagate; they are never optional fallbacks.
        self.check()
        if time.monotonic() >= self.deadline:
            raise SemanticError("OPENCLIP_TIMEOUT")

    def _vectors(self, images=(), texts=()):
        self._check()
        if self.provider is None:
            raise SemanticError("OPENCLIP_UNAVAILABLE")
        for image in images:
            validate_image(image)
        image_hashes = [hashlib.sha256(c).hexdigest() for c in images]
        text_hashes = [hashlib.sha256(t.encode("utf-8")).hexdigest() for t in texts]
        cached_images = [self.cache.get("image", h) if self.cache else None for h in image_hashes]
        cached_texts = [self.cache.get("text", h) if self.cache else None for h in text_hashes]
        missing_images = [i for i, v in enumerate(cached_images) if v is None]
        missing_texts = [i for i, v in enumerate(cached_texts) if v is None]
        missed = len(missing_images) + len(missing_texts)
        self.metrics["cache_hits"] += len(cached_images) + len(cached_texts) - missed
        self.metrics["cache_misses"] += missed
        if missing_images or missing_texts:
            self.metrics["provider_calls"] += 1
            result_images, result_texts = self.provider.encode(
                tuple(images[i] for i in missing_images),
                tuple(texts[i] for i in missing_texts),
                timeout_seconds=min(30, self.deadline - time.monotonic()),
                check=self._check,
            )
            if len(result_images) != len(missing_images) or len(result_texts) != len(missing_texts):
                raise SemanticError("OPENCLIP_EMBEDDING_INVALID")
            for kind, target, hashes, indices, values in (
                ("image", cached_images, image_hashes, missing_images, result_images),
                ("text", cached_texts, text_hashes, missing_texts, result_texts),
            ):
                for index, value in zip(indices, values, strict=True):
                    self._check()
                    vector = normalize_vector(value)
                    target[index] = vector
                    if self.cache:
                        self.cache.put(kind, hashes[index], vector)
        if len({len(v) for v in (*cached_images, *cached_texts)}) > 1:
            raise SemanticError("OPENCLIP_EMBEDDING_INVALID")
        self._check()
        return tuple(cached_images), tuple(cached_texts)

    def _document(self, samples=(), *, available=False):
        return {
            "version": "semantic-visual-v1",
            "available": available,
            "model": MODEL,
            "model_sha256": self.provider.model_sha256 if available else None,
            "samples": list(samples),
            "warnings": sorted(set(self.warnings)),
        }

    def describe_samples(self, images, times):
        self.check()
        self._source_vectors = self._topic_vectors = ()
        if not self.enabled:
            return self._document()
        if self.provider is None:
            return self._document()
        try:
            if (
                not isinstance(images, (tuple, list))
                or not isinstance(times, (tuple, list))
                or not 1 <= len(images) == len(times) <= self.MAX_FRAMES
                or any(type(t) is not int or not 0 <= t < 14_400_000_000 for t in times)
                or list(times) != sorted(set(times))
            ):
                raise SemanticError("OPENCLIP_SAMPLES_INVALID")
            vectors, concepts = self._vectors(images, PROMPTS)
            samples = []
            for timestamp, vector in zip(times, vectors, strict=True):
                scores = sorted(
                    ((TOPICS[i], cosine(vector, concept)) for i, concept in enumerate(concepts)),
                    key=lambda pair: (-pair[1], pair[0]),
                )
                samples.append(
                    {
                        "time_us": timestamp,
                        "matches": [
                            {"topic": topic, "cosine": round(score, 6)}
                            for topic, score in scores[:2]
                        ],
                    }
                )
            self._source_vectors = tuple(zip(times, vectors, strict=True))
            self._topic_vectors = concepts
            return self._document(samples, available=True)
        except SemanticError as exc:
            self.warnings.append(exc.code)
            return self._document()
        except MediaAbort:
            raise
        except Exception:
            self.check()
            self.warnings.append("OPENCLIP_UNAVAILABLE")
            return self._document()

    def _asset_image(self, path):
        if self.runner is None:
            raise SemanticError("OPENCLIP_PREVIEW_UNAVAILABLE")
        self._check()
        path = Path(path)
        remaining = min(30, self.deadline - time.monotonic())
        # Assets are normalized .mp4, including imported still images. No URLs/demuxer playlists.
        with self.runner.total_budget(remaining):
            raw = self.runner._run(
                [
                    self.runner.ffmpeg_path,
                    "-v",
                    "error",
                    "-nostdin",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-threads",
                    "2",
                    "-i",
                    str(path),
                    "-map",
                    "0:v:0",
                    "-an",
                    "-vf",
                    "scale=320:320:force_original_aspect_ratio=decrease",
                    "-frames:v",
                    "1",
                    "-c:v",
                    "mjpeg",
                    "-threads",
                    "2",
                    "-f",
                    "image2pipe",
                    "pipe:1",
                ],
                code="OPENCLIP_PREVIEW_UNAVAILABLE",
                phase="semantic_preview",
            )
        validate_image(raw)
        self._check()
        return raw

    def rank_catalog(self, candidates, context, verified_path):
        """Rank only trusted lexical candidates; never add a new segment or asset."""
        self.check()
        self._catalog = []
        if not self.enabled or self.provider is None or not callable(verified_path):
            return tuple(asset for asset, _key in candidates[:4])
        original = tuple(asset for asset, _key in candidates[:4])
        if not self._source_vectors:
            return original
        try:
            if not isinstance(candidates, (tuple, list)) or len(candidates) > self.MAX_CANDIDATES:
                raise SemanticError("OPENCLIP_CATALOG_LIMIT")
            images, trusted = [], []
            for asset, key in candidates:
                self._check()
                # The existing resolver enforces physical SHA and project ownership is checked upstream.
                path = verified_path(key, asset.sha256)
                images.append(self._asset_image(path))
                trusted.append(asset)
            vectors, _ = self._vectors(tuple(images))
            scores = []
            for asset, vector in zip(trusted, vectors, strict=True):
                topic_score = cosine(vector, self._topic_vectors[TOPICS.index(asset.topic)])
                observed = []
                for index in asset.eligible_segment_indices:
                    segment = context.segments[index]
                    inside = [
                        source
                        for timestamp, source in self._source_vectors
                        if segment.start_us <= timestamp < segment.end_us
                    ]
                    if inside:
                        observed.extend(cosine(vector, source) for source in inside)
                # At least one sampled source frame must support this eligible segment.
                if not observed or topic_score <= 0:
                    scores.append((asset, None, None))
                    continue
                frame_score = max(observed)
                score = (topic_score + frame_score) / 2
                scores.append((asset, score if frame_score > 0 else None, frame_score))
            if not any(score is not None for _asset, score, _frame in scores):
                self.warnings.append("OPENCLIP_CATALOG_NO_POSITIVE_EVIDENCE")
                return original
            scores.sort(
                key=lambda item: (
                    item[1] is None,
                    -(item[1] or 0),
                    item[0].artifact_id,
                )
            )
            self._catalog = [
                {
                    "artifact_id": asset.artifact_id,
                    "cosine": round(score, 6),
                    "model": MODEL,
                    "model_sha256": self.provider.model_sha256,
                }
                for asset, score, frame_score in scores[:4]
                if score is not None
            ]
            return tuple(asset for asset, _score, _frame in scores[:4])
        except MediaAbort:
            raise
        except SemanticError as exc:
            self.warnings.append(exc.code)
            return original
        except MediaError:
            self.check()
            self.warnings.append("OPENCLIP_PREVIEW_UNAVAILABLE")
            return original
        except Exception:
            self.check()
            self.warnings.append("OPENCLIP_CATALOG_UNAVAILABLE")
            return original

    def catalog_report(self):
        # A defensive copy prevents consumers from changing the indexer's verified snapshot.
        return json.loads(json.dumps(self._catalog, allow_nan=False))
