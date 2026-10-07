"""Offline vectors and fictional assets; unit tests never load or download models."""

import hashlib
import io
import json
import socket
import subprocess
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_ai_editor import context_document

from backend.schemas.editing import EditingContext, OwnedVisualAsset
from storage.local import LocalStorageProvider
from workers.assets.editing import own_visual_catalog
from workers.rendering.media import MediaAbort
from workers.semantic.indexer import EmbeddingCache, SemanticMediaIndexer, cosine
from workers.semantic.providers import OpenCLIPProvider, SemanticError, normalize_vector

PROJECT = UUID("00000000-0000-4000-8000-000000000811")
OTHER_PROJECT = UUID("00000000-0000-4000-8000-000000000812")
MODEL_HASH = "a" * 64
IMAGE = b"\xff\xd8\xff" + b"fictional-source-jpeg"
LOW_IMAGE = b"\xff\xd8\xff" + b"fictional-low-jpeg"
HIGH_IMAGE = b"\xff\xd8\xff" + b"fictional-high-jpeg"


class FakeProvider:
    model_sha256 = MODEL_HASH

    def __init__(self, vectors=None, failure=None):
        self.calls = []
        self.vectors = vectors or {
            IMAGE: (1, 0, 0),
            LOW_IMAGE: (0.4, 0.9, 0),
            HIGH_IMAGE: (1, 0.1, 0),
        }
        self.failure = failure

    def encode(self, images, texts, *, timeout_seconds, check):
        self.calls.append((images, texts, timeout_seconds))
        check()
        if self.failure:
            raise self.failure
        return (
            tuple(self.vectors.get(image, (1, 0, 0)) for image in images),
            tuple(
                (1, 0, 0)
                if "technology computer" in text
                else (0.9, 0.1, 0)
                if "data center" in text
                else (-1, 0, 0)
                for text in texts
            ),
        )


def source():
    document = context_document()
    document["segments"][0]["text"] = "Software Python e computadores."
    return EditingContext.model_validate(document)


def asset(number, **changes):
    return OwnedVisualAsset.model_validate(
        {
            "artifact_id": f"00000000-0000-4000-8000-{number:012d}",
            "sha256": str(number % 10) * 64,
            "kind": "image",
            "topic": "technology",
            "duration_us": 2_000_000,
            "eligible_segment_indices": [0],
            **changes,
        }
    )


def row(number, **changes):
    item = asset(number)
    metadata = {
        "provider": "local",
        "license": "owned",
        "authorization_declared": True,
        "normalization": "asset-normalization-v1",
        "kind": item.kind,
        "topic": item.topic,
        "duration_us": item.duration_us,
    }
    metadata.update(changes.pop("metadata", {}))
    return SimpleNamespace(
        id=UUID(item.artifact_id),
        project_id=changes.pop("project_id", PROJECT),
        kind=changes.pop("kind", "EXTERNAL_ASSET"),
        checksum=item.sha256,
        storage_key=f"fictional/{number}.mp4",
        metadata_json=metadata,
        **changes,
    )


def sessions(rows):
    @contextmanager
    def factory():
        yield SimpleNamespace(scalars=lambda _statement: rows)

    return factory


@pytest.mark.parametrize(
    "vector",
    [[0, 0], [True, 1], ["1", 0], [float("nan"), 0], [float("inf"), 0], [1], [1] * 2049, None],
)
def test_vectors_reject_nonfinite_boolean_zero_and_unbounded_dimensions(vector):
    with pytest.raises(SemanticError, match="OPENCLIP_EMBEDDING_INVALID"):
        normalize_vector(vector)


def test_cosine_is_normalized_and_cannot_claim_probability():
    assert cosine([10, 0], [2, 0]) == 1
    assert cosine([1, 0], [-1, 0]) == -1
    assert cosine([1, 0], [0, 1]) == 0
    with pytest.raises(SemanticError):
        cosine([1, 0], [1, 0, 0])


def test_samples_are_bounded_sorted_fixed_vocabulary_and_do_not_expose_vectors():
    provider = FakeProvider()
    indexer = SemanticMediaIndexer(provider=provider)
    result = indexer.describe_samples((IMAGE, HIGH_IMAGE), (0, 2_000_000))
    assert result["available"] and result["model_sha256"] == MODEL_HASH
    assert result["samples"][0] == {
        "time_us": 0,
        "matches": [
            {"topic": "technology", "cosine": 1.0},
            {"topic": "data_center", "cosine": 0.993884},
        ],
    }
    assert set(result) == {"version", "available", "model", "model_sha256", "samples", "warnings"}
    assert len(provider.calls) == 1 and 0 < provider.calls[0][2] <= 30
    assert "fictional" not in json.dumps(result) and "vector" not in json.dumps(result)


@pytest.mark.parametrize(
    "images,times",
    [
        ((IMAGE,) * 9, tuple(range(9))),
        ((IMAGE,), (True,)),
        ((IMAGE,), (2, 1)),
        ((IMAGE, IMAGE), (1, 1)),
        ((b"invalid-image",), (0,)),
        ((), ()),
    ],
)
def test_invalid_samples_fallback_without_calling_provider(images, times):
    provider = FakeProvider()
    result = SemanticMediaIndexer(provider=provider).describe_samples(images, times)
    assert not result["available"] and result["warnings"]
    assert not provider.calls


def test_disabled_settings_never_construct_provider_or_inspect_model(monkeypatch):
    monkeypatch.setattr(
        "workers.semantic.indexer.OpenCLIPProvider",
        lambda *_args, **_kwargs: pytest.fail("Disabled feature must not inspect weights"),
    )
    settings = SimpleNamespace(ffmpeg_path="unused", ffprobe_path="unused", openclip_enabled=False)
    indexer = SemanticMediaIndexer.from_settings(settings, None, PROJECT, lambda: None)
    assert indexer.describe_samples((IMAGE,), (0,)) == {
        "version": "semantic-visual-v1",
        "available": False,
        "model": "ViT-B-32",
        "model_sha256": None,
        "samples": [],
        "warnings": [],
    }


def test_unconfigured_model_falls_back_and_sanitizes_exception():
    settings = SimpleNamespace(
        ffmpeg_path="unused",
        ffprobe_path="unused",
        openclip_enabled=True,
        openclip_model_path="/private/missing.safetensors",
        openclip_model_sha256=MODEL_HASH,
    )
    result = SemanticMediaIndexer.from_settings(settings, None, PROJECT).describe_samples(
        (IMAGE,), (0,)
    )
    assert not result["available"]
    assert result["warnings"] == ["OPENCLIP_MODEL_UNAVAILABLE"]
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize(
    "failure", [SemanticError("OPENCLIP_TIMEOUT"), ValueError("private transcript and path")]
)
def test_model_errors_are_optional_sanitized_fallbacks(failure):
    result = SemanticMediaIndexer(provider=FakeProvider(failure=failure)).describe_samples(
        (IMAGE,), (0,)
    )
    assert not result["available"] and result["samples"] == []
    assert "private" not in json.dumps(result)


def test_owner_cancellation_is_never_converted_to_fallback():
    error = MediaAbort("LEASE_LOST", "Stop the fictional attempt")
    indexer = SemanticMediaIndexer(provider=FakeProvider(failure=error))
    with pytest.raises(MediaAbort) as raised:
        indexer.describe_samples((IMAGE,), (0,))
    assert raised.value is error


def test_cache_is_content_addressed_project_model_preprocess_scoped_and_reused(tmp_path):
    storage = LocalStorageProvider(tmp_path)
    provider = FakeProvider()
    first = SemanticMediaIndexer(provider=provider, storage=storage, project_id=PROJECT)
    result = first.describe_samples((IMAGE,), (0,))
    assert result["available"]
    cached = [(p, p.read_bytes()) for p in tmp_path.rglob("*.json")]
    assert len(cached) == 8
    second = SemanticMediaIndexer(provider=provider, storage=storage, project_id=PROJECT)
    assert second.describe_samples((IMAGE,), (0,)) == result
    assert len(provider.calls) == 1
    assert all(path.read_bytes() == before for path, before in cached)
    h = hashlib.sha256(IMAGE).hexdigest()
    cache = first.cache
    assert cache.key("image", h) != EmbeddingCache(storage, OTHER_PROJECT, MODEL_HASH).key(
        "image", h
    )
    assert cache.key("image", h) != EmbeddingCache(storage, PROJECT, "b" * 64).key("image", h)
    assert cache.key("image", h) != EmbeddingCache(
        storage, PROJECT, MODEL_HASH, preprocess="next-v2"
    ).key("image", h)
    assert cache.key("image", h) != cache.key("text", h)
    assert all(b"fictional" not in before and b"photo" not in before for _path, before in cached)


def test_corrupted_cache_is_preserved_and_not_used_as_model_evidence(tmp_path):
    storage = LocalStorageProvider(tmp_path)
    cache = EmbeddingCache(storage, PROJECT, MODEL_HASH)
    content_hash = hashlib.sha256(IMAGE).hexdigest()
    malformed = b'{"vector":[1,0],"model_sha256":"forged"}'
    storage.put(cache.key("image", content_hash), io.BytesIO(malformed), 4096)
    provider = FakeProvider()
    result = SemanticMediaIndexer(
        provider=provider, storage=storage, project_id=PROJECT
    ).describe_samples((IMAGE,), (0,))
    assert not result["available"] and result["warnings"] == ["OPENCLIP_CACHE_INVALID"]
    assert not provider.calls
    assert storage.resolve(cache.key("image", content_hash)).read_bytes() == malformed


def test_cached_vector_digest_is_checked_before_reuse(tmp_path):
    storage = LocalStorageProvider(tmp_path)
    cache = EmbeddingCache(storage, PROJECT, MODEL_HASH)
    h = hashlib.sha256(IMAGE).hexdigest()
    document = {**cache.identity("image", h), "vector": [1, 0], "vector_sha256": "0" * 64}
    storage.put(cache.key("image", h), io.BytesIO(json.dumps(document).encode()), 4096)
    with pytest.raises(SemanticError, match="OPENCLIP_CACHE_INVALID"):
        cache.get("image", h)


def test_racing_cache_writer_can_reuse_same_vector_but_cannot_overwrite(tmp_path):
    storage = LocalStorageProvider(tmp_path)
    cache = EmbeddingCache(storage, PROJECT, MODEL_HASH)
    h = hashlib.sha256(IMAGE).hexdigest()
    cache.put("image", h, [1, 0])
    before = storage.resolve(cache.key("image", h)).read_bytes()
    cache.put("image", h, [10, 0])
    with pytest.raises(SemanticError, match="OPENCLIP_CACHE_INVALID"):
        cache.put("image", h, [0, 1])
    assert storage.resolve(cache.key("image", h)).read_bytes() == before


def test_visual_ranking_checks_physical_hash_and_preserves_lexical_eligibility(monkeypatch):
    first, second = asset(1), asset(2)
    indexer = SemanticMediaIndexer(provider=FakeProvider())
    assert indexer.describe_samples((IMAGE,), (0,))["available"]
    verified = []

    def verify(key, checksum):
        verified.append((key, checksum))
        return Path(key)

    monkeypatch.setattr(
        indexer, "_asset_image", lambda path: LOW_IMAGE if str(path) == "low" else HIGH_IMAGE
    )
    result = indexer.rank_catalog(((first, "low"), (second, "high")), source(), verify)
    assert result == (second, first)
    assert verified == [("low", first.sha256), ("high", second.sha256)]
    report = indexer.catalog_report()
    assert report[0]["artifact_id"] == second.artifact_id
    assert set(report[0]) == {"artifact_id", "cosine", "model", "model_sha256"}
    assert 0 < report[1]["cosine"] < report[0]["cosine"] <= 1
    report[0]["artifact_id"] = "forged"
    assert indexer.catalog_report()[0]["artifact_id"] == second.artifact_id


def test_no_sampled_frame_in_eligible_segment_preserves_original_catalog(monkeypatch):
    indexer = SemanticMediaIndexer(provider=FakeProvider())
    assert indexer.describe_samples((IMAGE,), (9_000_000,))["available"]
    monkeypatch.setattr(indexer, "_asset_image", lambda _path: HIGH_IMAGE)
    candidates = ((asset(1), "low"), (asset(2), "high"))
    assert indexer.rank_catalog(candidates, source(), lambda key, _sha: Path(key)) == (
        asset(1),
        asset(2),
    )
    assert indexer.catalog_report() == []
    assert "OPENCLIP_CATALOG_NO_POSITIVE_EVIDENCE" in indexer.warnings


def test_checksum_failure_falls_back_without_decoding_asset(monkeypatch):
    indexer = SemanticMediaIndexer(provider=FakeProvider())
    indexer.describe_samples((IMAGE,), (0,))
    monkeypatch.setattr(
        indexer, "_asset_image", lambda _path: pytest.fail("Unverified bytes cannot be decoded")
    )

    def bad_hash(_key, _sha):
        raise ValueError("private changed asset")

    assert indexer.rank_catalog(((asset(1), "invalid"),), source(), bad_hash) == (asset(1),)
    assert indexer.catalog_report() == []
    assert indexer.warnings == ["OPENCLIP_CATALOG_UNAVAILABLE"]


def test_adapter_defaults_are_identical_and_semantics_cannot_add_unowned_assets():
    rows = [
        row(10, project_id=OTHER_PROJECT),
        row(11, metadata={"authorization_declared": False}),
        row(12, metadata={"license": "unknown"}),
        row(13, metadata={"topic": "nature"}),
        *[row(i) for i in range(1, 36)],
    ]
    default = own_visual_catalog(source(), PROJECT, sessions(rows))
    assert default == tuple(asset(i) for i in range(1, 5))
    received = []

    class Ranking:
        def rank_catalog(self, candidates, context, verified_path):
            received.extend(candidates)
            assert callable(verified_path) and context == source()
            return tuple(item for item, _key in reversed(candidates[-4:]))

    ranked = own_visual_catalog(
        source(), PROJECT, sessions(rows), semantic_indexer=Ranking(), verified_path=lambda *_: None
    )
    assert len(received) == 32 and ranked == tuple(asset(i) for i in (32, 31, 30, 29))
    assert all(item.eligible_segment_indices == [0] for item, _key in received)


def model_fixture(tmp_path):
    path = tmp_path / "fictitious-weights.safetensors"
    content = b"fictional safetensor placeholder; never loaded" * 32
    path.write_bytes(content)
    return path, hashlib.sha256(content).hexdigest()


def test_provider_requires_local_hash_pinned_safetensors(tmp_path):
    path, checksum = model_fixture(tmp_path)
    provider = OpenCLIPProvider(path, checksum)
    assert provider.path == path and provider.cpu_threads == 2
    with pytest.raises(SemanticError, match="OPENCLIP_MODEL_CHECKSUM_INVALID"):
        OpenCLIPProvider(path, "0" * 64)
    for invalid in (
        "hf-hub:model",
        "https://example.invalid/model.safetensors",
        "relative.safetensors",
        path.with_suffix(".pt"),
    ):
        with pytest.raises(SemanticError):
            OpenCLIPProvider(invalid, checksum)
    with pytest.raises(SemanticError):
        OpenCLIPProvider(path, checksum, cpu_threads=3)


def test_provider_is_one_offline_bounded_child_process(tmp_path, monkeypatch):
    path, checksum = model_fixture(tmp_path)
    captured = {}

    class Process:
        pid, returncode = 99999999, 0

        def communicate(self, input=None, timeout=None):
            if input:
                captured["payload"] = json.loads(input)
            assert timeout <= 5
            return b'{"images":[[1,0]],"texts":[[1,0]]}', None

        def poll(self):
            return 0

    def launch(args, **kwargs):
        captured["args"], captured["options"] = args, kwargs
        captured["payload"] = json.load(kwargs["stdin"])
        return Process()

    monkeypatch.setattr("workers.semantic.providers.subprocess.Popen", launch)
    monkeypatch.setattr("workers.semantic.providers._rss_bytes", lambda _pid: 0)
    provider = OpenCLIPProvider(path, checksum)
    assert provider.encode((IMAGE,), ("A photo of technology computer",)) == (
        ((1.0, 0.0),),
        ((1.0, 0.0),),
    )
    assert captured["args"][-2:] == ["-m", "workers.semantic.runtime"]
    options = captured["options"]
    assert not options["shell"] and options["stderr"] == subprocess.DEVNULL
    assert options["env"]["HF_HUB_OFFLINE"] == "1"
    assert options["env"]["CUDA_VISIBLE_DEVICES"] == ""
    assert options["stdin"].closed
    assert captured["payload"]["model"] == "ViT-B-32"


def test_large_request_reaches_a_slow_real_child_across_monitor_retries(tmp_path, monkeypatch):
    """Actual subprocess transport; no neural model or image decoder runs here."""
    import sys

    path, checksum = model_fixture(tmp_path)
    original = subprocess.Popen
    content = b"\xff\xd8\xff" + b"fictitious pixels" * 4000
    digest = hashlib.sha256(content).hexdigest()
    code = (
        "import base64,hashlib,json,sys,time;time.sleep(.3);"
        "data=json.load(sys.stdin);"
        "assert len(data['images'])==8;"
        f"assert all(hashlib.sha256(base64.b64decode(v)).hexdigest()=='{digest}' for v in data['images']);"
        "print(json.dumps({'images':[[1,0]]*8,'texts':[[1,0]]}))"
    )

    def delayed_reader(_arguments, **kwargs):
        assert kwargs["stdin"] != subprocess.PIPE and not kwargs["shell"]
        return original([sys.executable, "-c", code], **kwargs)

    monkeypatch.setattr("workers.semantic.providers.subprocess.Popen", delayed_reader)
    provider = OpenCLIPProvider(path, checksum)
    images, texts = provider.encode((content,) * 8, ("A photo of technology",), timeout_seconds=5)
    assert images == ((1.0, 0.0),) * 8 and texts == ((1.0, 0.0),)
    assert provider.last_run_metrics["status"] == "passed"
    assert provider.last_run_metrics["elapsed_seconds"] >= 0.3


@pytest.mark.parametrize("mode", ["timeout", "memory", "cancel"])
def test_timeout_memory_or_owner_cancel_terminate_only_own_inference_child(
    tmp_path, monkeypatch, mode
):
    from workers.semantic.providers import MAX_MEMORY_BYTES

    path, checksum = model_fixture(tmp_path)
    terminated, checks = [], []

    class Process:
        pid, returncode = 99999999, None

        def communicate(self, input=None, timeout=None):
            if self.returncode is None:
                raise subprocess.TimeoutExpired("fictional-child", timeout)
            return b"", None

        def poll(self):
            return self.returncode

    child = Process()
    monkeypatch.setattr("workers.semantic.providers.subprocess.Popen", lambda *_a, **_k: child)
    monkeypatch.setattr(
        "workers.semantic.providers._rss_bytes",
        lambda _pid: MAX_MEMORY_BYTES + 1 if mode == "memory" else 0,
    )

    def terminate(process):
        assert process is child
        terminated.append(process)
        process.returncode = -9

    monkeypatch.setattr("workers.semantic.providers._terminate_group", terminate)
    abort = MediaAbort("LEASE_LOST", "Stop the fictional inference")

    def check():
        checks.append(True)
        if mode == "cancel" and len(checks) == 2:
            raise abort

    provider = OpenCLIPProvider(path, checksum)
    if mode == "timeout":
        clock = iter([0.0, 1.0])
        monkeypatch.setattr("workers.semantic.providers.time.monotonic", lambda: next(clock, 1.0))
    with pytest.raises(MediaAbort if mode == "cancel" else SemanticError) as raised:
        provider.encode((IMAGE,), (), timeout_seconds=0.01, check=check)
    assert terminated == [child]
    assert (
        raised.value is abort
        if mode == "cancel"
        else raised.value.code
        == {
            "timeout": "OPENCLIP_TIMEOUT",
            "memory": "OPENCLIP_MEMORY_LIMIT",
        }[mode]
    )


@pytest.mark.parametrize(
    "output",
    [
        b'{"images":[[1,0]],"texts":[[1,0,0]]}',
        b'{"images":[[true,0]],"texts":[]}',
        b'{"images":[],"texts":[]}',
        b'{"path":"private"}',
        b"not-json",
    ],
)
def test_child_responses_cannot_forge_dimensions_extra_paths_or_nonfinite_values(
    tmp_path, monkeypatch, output
):
    path, checksum = model_fixture(tmp_path)

    class Process:
        pid, returncode = 99999999, 0

        def communicate(self, input=None, timeout=None):
            return output, None

        def poll(self):
            return 0

    monkeypatch.setattr("workers.semantic.providers.subprocess.Popen", lambda *_a, **_k: Process())
    monkeypatch.setattr("workers.semantic.providers._rss_bytes", lambda _pid: 0)
    with pytest.raises(SemanticError):
        OpenCLIPProvider(path, checksum).encode((IMAGE,), ("technology",))


def test_runtime_denies_network_without_touching_parent_sockets():
    code = (
        "from workers.semantic.runtime import _deny_network; import socket; _deny_network(); "
        "\ntry: socket.socket(socket.AF_INET, socket.SOCK_STREAM)"
        "\nexcept OSError: print('blocked')"
        "\nelse: raise AssertionError('Network remained enabled')"
    )
    import sys

    result = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=10)
    assert result.returncode == 0 and result.stdout.strip() == b"blocked"
    assert socket.socket is not None
