"""ModelManager (docs/MODELS.md): catalog identities, inventory, confirmed jobs and the API.

Downloads use an in-memory transport; nothing here reaches the network or a real models folder.
"""

import hashlib
import io
import json
import os
import shutil
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.responses import JSONResponse

from backend.core.errors import DomainError
from workers.model_manager import catalog as catalog_module
from workers.model_manager import inventory as inv
from workers.model_manager import jobs, state, usage
from workers.model_manager.catalog import ModelEntry, ModelFile, Source, host_allowed

ROOT = Path(__file__).resolve().parents[2]


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# --- Fakes ------------------------------------------------------------------------------------------

class FakeRedis:
    def __init__(self):
        self.values, self.hashes, self.expiry = {}, {}, {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def get(self, key):
        value = self.values.get(key)
        return value.encode() if isinstance(value, str) else value

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return None
        self.values[key] = value
        self.expiry[key] = ex
        return True

    def exists(self, key):
        return int(key in self.values)

    def delete(self, key):
        self.values.pop(key, None)

    def eval(self, script, _count, key, value, *args):
        current = self.values.get(key)
        if current != value:
            return 0
        if "del" in script:
            self.values.pop(key)
        else:
            self.expiry[key] = int(args[0])
        return 1

    def hset(self, name, key, value):
        self.hashes.setdefault(name, {})[key] = value

    def hgetall(self, name):
        return {k.encode(): v.encode() for k, v in self.hashes.get(name, {}).items()}


class Response(io.BytesIO):
    def __init__(self, content: bytes, url: str, *, status=200, headers=None):
        super().__init__(content)
        self.status, self._url, self.headers = status, url, headers or {}

    def geturl(self):
        return self._url


class FakeOpener:
    """Serves fixed bodies by URL; honours single byte ranges like the CDNs do."""

    def __init__(self, files: dict[str, bytes], *, final=None, length=None):
        self.files, self.final, self.length, self.requests = files, final or {}, length or {}, []

    def open(self, request, timeout):
        url = request.full_url
        self.requests.append((url, request.get_header("Range")))
        body = self.files[url]
        header = request.get_header("Range")
        final = self.final.get(url, url)
        if header:
            start, end = (int(part) for part in header.removeprefix("bytes=").split("-"))
            return Response(body[start:end + 1], final, status=206,
                            headers={"Content-Range": f"bytes {start}-{end}/{len(body)}"})
        return Response(body, final, headers={"Content-Length": str(self.length.get(url, len(body)))})


def settings(tmp_path, **extra):
    models, cache = tmp_path / "models", tmp_path / "cache"
    models.mkdir(exist_ok=True)
    cache.mkdir(exist_ok=True)
    return SimpleNamespace(redis_url=SecretStr("redis://fake"), models_root=models, cache_root=cache,
                           models_download_timeout_seconds=5, models_install_max_seconds=60,
                           models_free_space_margin_bytes=0, **extra)


A, B, SHARED, BETA, GAMMA, WHISPER = b"alpha-content", b"bee", b"shared-vae", b"beta-model", b"gamma-model", b"whisper!"
MEMBER = b"member-bytes" * 50


def zipped() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("pkg/tool", MEMBER)
        archive.writestr("pkg/other", b"unused" * 1000)
    return buffer.getvalue()


ZIP = zipped()
HF = "https://huggingface.co/org/repo/resolve/0123/"


def fake_catalog():
    entries = (
        ModelEntry(id="alpha", title="Alpha", family="vision", purpose="p", folder="visual",
                   files=(ModelFile("visual/a.bin", len(A), sha(A), Source(HF + "a.bin")),
                          ModelFile("visual/b.bin", len(B), sha(B), Source(HF + "b.bin"))),
                   license="MIT", license_url="https://example.invalid", commercial_use="allowed", runs_on="cpu_gpu",
                   vram_gb=1.0, ram_gb=1.0, features=("openclip",)),
        ModelEntry(id="beta", title="Beta", family="generative_video", purpose="p", folder="comfy",
                   files=(ModelFile("comfy/vae/shared.bin", len(SHARED), sha(SHARED), Source(HF + "shared.bin")),
                          ModelFile("comfy/diffusion_models/beta.bin", len(BETA), sha(BETA), Source(HF + "beta.bin"))),
                   license="Apache-2.0", license_url="https://example.invalid", commercial_use="allowed", runs_on="comfy",
                   vram_gb=8.0, ram_gb=16.0, providers=("beta_provider",)),
        ModelEntry(id="gamma", title="Gamma", family="generative_video", purpose="p", folder="comfy",
                   files=(ModelFile("comfy/vae/shared.bin", len(SHARED), sha(SHARED), Source(HF + "shared.bin")),
                          ModelFile("comfy/diffusion_models/gamma.bin", len(GAMMA), sha(GAMMA), Source(HF + "gamma.bin"))),
                   license="Apache-2.0", license_url="https://example.invalid", commercial_use="allowed", runs_on="comfy",
                   vram_gb=8.0, ram_gb=16.0, providers=("gamma_provider",)),
        ModelEntry(id="speech", title="Speech", family="transcription", purpose="p", folder="whisper",
                   files=(ModelFile("whisper/tiny/model.bin", len(WHISPER), sha(WHISPER), Source(HF + "model.bin")),
                          ModelFile("whisper/tiny/extra.bin", len(B), sha(B), Source(HF + "b.bin"))),
                   license="MIT", license_url="https://example.invalid", commercial_use="allowed", runs_on="cpu",
                   vram_gb=None, ram_gb=1.0, features=("transcription",), required=True,
                   legacy_prefixes=(("whisper/tiny", "tiny"),), generated=("whisper/tiny/manifest.json",)),
        ModelEntry(id="zipped", title="Zipped", family="interpolation", purpose="p", folder="rife",
                   files=(ModelFile("rife/tool", len(MEMBER), sha(MEMBER),
                                    Source("https://github.com/o/r/releases/download/v1/pkg.zip", "pkg/tool", len(ZIP)),
                                    executable=True),),
                   license="MIT", license_url="https://example.invalid", commercial_use="allowed", runs_on="cpu",
                   vram_gb=None, ram_gb=1.0, features=("interpolation",)),
        ModelEntry(id="external", title="External", family="llm", purpose="p", folder="ollama", files=(),
                   license="x", license_url="https://example.invalid", commercial_use="conditional", runs_on="ollama",
                   vram_gb=None, ram_gb=None, installable=False, managed_by="ollama"),
    )
    result = {entry.id: entry for entry in entries}
    catalog_module._validate(result)
    return result


@pytest.fixture
def fake(monkeypatch):
    entries = fake_catalog()
    for module in (catalog_module, inv, jobs):
        monkeypatch.setattr(module, "catalog", lambda: entries)
    monkeypatch.setattr(jobs, "GENERATORS", {"whisper/tiny/manifest.json": lambda entry: b'{"generated": true}'})
    return entries


SERVED = {HF + "a.bin": A, HF + "b.bin": B, HF + "shared.bin": SHARED, HF + "beta.bin": BETA, HF + "gamma.bin": GAMMA,
          HF + "model.bin": WHISPER, "https://github.com/o/r/releases/download/v1/pkg.zip": ZIP}


def job_for(client, action, model_id, payload=None):
    record = state.create_job(client, action, model_id, payload)
    assert record is not None
    return record


def run(tmp_path, client, action, model_id, payload=None, opener=None, **extra):
    record = job_for(client, action, model_id, payload)
    return jobs.run_job(record["id"], settings(tmp_path, **extra), redis_factory=lambda *a, **k: client,
                        opener=opener or FakeOpener(dict(SERVED)))


def write(root: Path, relative: str, content: bytes):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# --- Catalog ------------------------------------------------------------------------------------------

def test_catalog_identities_match_the_pins_the_runtimes_already_verify():
    from scripts import prepare_visual_models, professional_runtime
    from workers.advanced import segmentation
    from workers.generative.catalog import PROVIDERS
    from workers.transcription.model import PINNED_FILES

    entries = catalog_module.catalog()
    files = {item.path: item for entry in entries.values() for item in entry.files}
    for name, (size, digest) in PINNED_FILES.items():
        assert (files[f"whisper/tiny/{name}"].bytes, files[f"whisper/tiny/{name}"].sha256) == (size, digest)
    for model in prepare_visual_models.MODELS:
        item = files[f"visual/{model['name']}"]
        assert (item.bytes, item.sha256, item.source.url) == (model["bytes"], model["sha256"], model["url"])
    assert files["deepfilter/deep-filter-linux"].sha256 == professional_runtime.LINUX_BINARY_SHA256
    assert files["deepfilter/DeepFilterNet3_onnx.tar.gz"].sha256 == professional_runtime.MODEL_SHA256
    assert files["rife/rife_linux/rife-ncnn-vulkan"].sha256 == professional_runtime.BINARY_SHA
    for name, digest in professional_runtime.MODEL_FILES.items():
        assert files[f"rife/rife-v4.6/{name}"].sha256 == digest
    assert files["realesrgan/RealESRGAN_x4plus.pth"].sha256 == professional_runtime.RESTORATION_SHA
    assert files["sam2/sam2.1_hiera_tiny.pt"].sha256 == professional_runtime.MODEL_SHA == segmentation.MODEL_SHA
    assert files["sam2/manifest.json"].sha256 == professional_runtime.SAM_SOURCE_MANIFEST_SHA
    bundled = (catalog_module.BUNDLES / "sam2.1-hiera-tiny.manifest.json").read_bytes()
    assert sha(bundled) == professional_runtime.SAM_SOURCE_MANIFEST_SHA
    rows = json.loads(bundled)
    assert {f"sam2/{row['path']}" for row in rows if row["path"].startswith("source/")} <= set(files)
    assert all(row.get("commit") == segmentation.SOURCE_COMMIT for row in rows if row["path"].startswith("source/sam2/"))
    for provider in PROVIDERS.values():
        for model in provider.models:
            assert f"comfy/{model.folder}/{model.name}" in files, provider.id


def test_catalog_only_lists_pinned_https_sources_on_allowed_domains():
    for entry in catalog_module.catalog().values():
        assert entry.installable == (entry.managed_by == "studio" and bool(entry.files)), entry.id
        for item in entry.files:
            assert catalog_module.SHA256.fullmatch(item.sha256) and item.bytes > 0
            if item.source:
                assert item.source.url.startswith("https://") and host_allowed(item.source.url.split("/")[2])
    assert catalog_module.catalog()["whisper-tiny"].required
    assert not catalog_module.catalog()["framepack-i2v"].installable
    assert not catalog_module.catalog()["pyannote-diarization"].installable  # terms need the user's own account


@pytest.mark.parametrize("change, error", [
    (dict(path="visual/../escape"), "invalid catalog file"),
    (dict(path="/visual/a.bin"), "invalid catalog file"),
    (dict(path="visual\\a.bin"), "invalid catalog file"),
    (dict(path="comfy/a.bin"), "invalid catalog file"),
    (dict(source=Source("http://huggingface.co/a")), "source not allowed"),
    (dict(source=Source("https://evil.example/a")), "source not allowed"),
    (dict(source=Source("https://user:pw@huggingface.co/a")), "source not allowed"),
    (dict(source=Source("https://github.com/a.zip", member="x")), "archive member"),
    (dict(sha256="0" * 63), "invalid catalog file"),
])
def test_catalog_validation_rejects_unsafe_rows(change, error):
    base = dict(path="visual/a.bin", bytes=1, sha256="0" * 64, source=Source("https://huggingface.co/a"))
    entry = ModelEntry(id="bad", title="Bad", family="vision", purpose="p", folder="visual",
                       files=(ModelFile(**{**base, **change}),), license="x", license_url="https://x.invalid",
                       commercial_use="allowed", runs_on="cpu", vram_gb=None, ram_gb=None)
    with pytest.raises(ValueError, match=error):
        catalog_module._validate({"bad": entry})


def test_conflicting_identities_for_one_path_are_rejected():
    first = fake_catalog()["beta"]
    second = ModelEntry(**{**first.__dict__, "id": "other", "files": (ModelFile("comfy/vae/shared.bin", 99, "1" * 64,
                                                                                  Source(HF + "x")),)})
    with pytest.raises(ValueError, match="conflicting"):
        catalog_module._validate({"beta": first, "other": second})


def test_download_domains_cover_the_cdns_and_nothing_else():
    assert all(host_allowed(host) for host in ("huggingface.co", "us.aws.cdn.hf.co", "github.com",
                                               "release-assets.githubusercontent.com", "storage.googleapis.com"))
    assert not any(host_allowed(host) for host in ("evilhf.co", "hf.co.evil.com", "localhost", "redis", "10.0.0.1",
                                                   "githubusercontent.com.evil", None, ""))


# --- Inventory -------------------------------------------------------------------------------------------

def test_inventory_reports_status_from_lstat_and_legacy_places(tmp_path, fake):
    config = settings(tmp_path)
    write(config.models_root, "visual/a.bin", A)
    write(config.models_root, "tiny/model.bin", WHISPER)
    write(config.models_root, "tiny/extra.bin", B)
    write(config.models_root, "tiny/manifest.json", b"{}")
    write(config.models_root, "comfy/vae/shared.bin", b"wrong-size!!")
    inventory = inv.scan(config.models_root, config.cache_root)
    assert inv.entry_state(fake["alpha"], inventory)["status"] == "partial"
    speech = inv.entry_state(fake["speech"], inventory)
    assert speech["status"] == "installed" and speech["location"] == "tiny" and inventory["files"]["whisper/tiny/model.bin"]["at"] == "tiny/model.bin"
    assert inv.entry_state(fake["beta"], inventory)["status"] == "damaged"
    assert inv.entry_state(fake["zipped"], inventory)["status"] == "not_installed"
    assert inventory["root"]["free_bytes"] > 0 and inventory["version"] == state.INVENTORY_VERSION


def test_inventory_marks_verified_files_only_while_their_identity_is_unchanged(tmp_path, fake):
    config = settings(tmp_path)
    path = write(config.models_root, "visual/a.bin", A)
    write(config.models_root, "visual/b.bin", B)
    info = path.stat()
    inv.write_verified(config.cache_root, {"visual/a.bin": {"sha256": sha(A), "bytes": info.st_size,
                                                            "mtime_ns": info.st_mtime_ns, "inode": info.st_ino}})
    inventory = inv.scan(config.models_root, config.cache_root)
    assert inventory["verified"] == {"visual/a.bin": True} and not inv.entry_state(fake["alpha"], inventory)["verified"]
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
    assert inv.scan(config.models_root, config.cache_root)["verified"] == {}


def test_links_never_count_as_installed(tmp_path, fake):
    config = settings(tmp_path)
    target = write(tmp_path, "elsewhere/a.bin", A)
    (config.models_root / "visual").mkdir()
    try:
        os.symlink(target, config.models_root / "visual" / "a.bin")
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not available here")
    inventory = inv.scan(config.models_root, config.cache_root)
    assert "visual/a.bin" not in inventory["files"] and "visual/a.bin" in inventory["unsafe"]
    assert inv.entry_state(fake["alpha"], inventory)["status"] == "damaged"


def test_ollama_models_are_read_from_their_manifests(tmp_path, fake):
    config = settings(tmp_path)
    manifest = {"config": {"size": 10}, "layers": [{"size": 1000}, {"size": 24}]}
    write(config.models_root, "ollama/manifests/registry.ollama.ai/library/llama3.2/1b", json.dumps(manifest).encode())
    assert inv.scan(config.models_root, config.cache_root)["ollama"][0] | {"modified_at": 0} == {
        "name": "llama3.2:1b", "bytes": 1034, "modified_at": 0}


# --- Install -----------------------------------------------------------------------------------------

def test_install_downloads_verifies_then_places_and_records(tmp_path, fake):
    client = FakeRedis()
    record = run(tmp_path, client, "install", "alpha")
    root = tmp_path / "models"
    assert record["status"] == "COMPLETED", record
    assert (root / "visual/a.bin").read_bytes() == A and (root / "visual/b.bin").read_bytes() == B
    assert record["bytes_done"] == record["bytes_total"] == len(A) + len(B)
    assert not list((root / ".staging").iterdir())
    published = json.loads(client.values[state.INVENTORY_KEY])
    assert inv.entry_state(fake["alpha"], published) == {**inv.entry_state(fake["alpha"], published), "status": "installed", "verified": True}
    assert state.ACTIVE_KEY not in client.values


def test_whoever_sees_the_job_finish_also_sees_its_effect(tmp_path, fake, monkeypatch):
    """The panel refreshes as soon as a job is final, so the inventory is published first."""
    client, seen = FakeRedis(), []
    original = jobs.save_job

    def spy(redis, record):
        if record.get("status") in state.FINAL:
            seen.append(inv.entry_state(fake["alpha"], json.loads(redis.values[state.INVENTORY_KEY]))["status"])
        return original(redis, record)

    monkeypatch.setattr(jobs, "save_job", spy)
    assert run(tmp_path, client, "install", "alpha")["status"] == "COMPLETED"
    assert seen == ["installed"]


def test_install_never_places_anything_when_one_file_fails(tmp_path, fake):
    client = FakeRedis()
    served = {**SERVED, HF + "b.bin": b"bad"}
    record = run(tmp_path, client, "install", "alpha", opener=FakeOpener(served))
    assert (record["status"], record["error_code"]) == ("FAILED", "MODEL_CHECKSUM_MISMATCH")
    assert not (tmp_path / "models/visual/a.bin").exists() and not list((tmp_path / "models/.staging").iterdir())


@pytest.mark.parametrize("opener, code", [
    (FakeOpener({**SERVED, HF + "a.bin": A + b"!"}), "MODEL_SOURCE_CHANGED"),
    (FakeOpener(dict(SERVED), length={HF + "a.bin": 999}), "MODEL_SOURCE_CHANGED"),
    (FakeOpener(dict(SERVED), final={HF + "a.bin": "https://evil.example/a.bin"}), "MODEL_SOURCE_UNTRUSTED"),
])
def test_install_rejects_changed_or_redirected_sources(tmp_path, fake, opener, code):
    record = run(tmp_path, FakeRedis(), "install", "alpha", opener=opener)
    assert (record["status"], record["error_code"]) == ("FAILED", code)
    assert not (tmp_path / "models/visual").exists()


def test_redirects_must_stay_on_https_and_allowed_domains():
    import urllib.request

    handler = jobs._AllowedRedirects()
    request = urllib.request.Request(HF + "a.bin")
    allowed = handler.redirect_request(request, None, 302, "Found", {}, "https://us.aws.cdn.hf.co/blob")
    assert allowed.full_url == "https://us.aws.cdn.hf.co/blob"
    for target in ("http://us.aws.cdn.hf.co/blob", "https://169.254.169.254/latest", "https://redis:6379/"):
        with pytest.raises(jobs.ModelJobError, match="MODEL_SOURCE_UNTRUSTED"):
            handler.redirect_request(request, None, 302, "Found", {}, target)


def test_existing_files_are_verified_and_never_replaced(tmp_path, fake):
    root = tmp_path / "models"
    write(root, "visual/a.bin", b"x" * len(A))  # same size, different content
    record = run(tmp_path, FakeRedis(), "install", "alpha")
    assert (record["status"], record["error_code"]) == ("FAILED", "MODEL_FILE_CONFLICT")
    assert (root / "visual/a.bin").read_bytes() == b"x" * len(A) and not (root / "visual/b.bin").exists()
    write(root, "visual/a.bin", A)
    assert run(tmp_path, FakeRedis(), "install", "alpha")["status"] == "COMPLETED"


def test_install_completes_a_legacy_folder_in_place(tmp_path, fake):
    root = tmp_path / "models"
    write(root, "tiny/model.bin", WHISPER)
    record = run(tmp_path, FakeRedis(), "install", "speech")
    assert record["status"] == "COMPLETED", record
    assert (root / "tiny/extra.bin").read_bytes() == B and (root / "tiny/manifest.json").exists()
    assert not (root / "whisper").exists()


def test_archive_members_are_read_by_range_without_the_whole_archive(tmp_path, fake):
    opener = FakeOpener(dict(SERVED))
    record = run(tmp_path, FakeRedis(), "install", "zipped", opener=opener)
    assert record["status"] == "COMPLETED", record
    assert (tmp_path / "models/rife/tool").read_bytes() == MEMBER
    assert all(range_ for _url, range_ in opener.requests)
    assert sum(int(r.split("-")[1]) - int(r.split("=")[1].split("-")[0]) + 1 for _u, r in opener.requests) < len(ZIP)


def test_disk_space_is_checked_before_downloading(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(jobs.shutil, "disk_usage", lambda _path: SimpleNamespace(free=4, total=10, used=6))
    opener = FakeOpener(dict(SERVED))
    record = run(tmp_path, FakeRedis(), "install", "alpha", opener=opener)
    assert (record["status"], record["error_code"]) == ("FAILED", "MODEL_DISK_FULL") and not opener.requests


def test_cancel_stops_the_download_and_cleans_its_staging(tmp_path, fake):
    client = FakeRedis()
    record = job_for(client, "install", "alpha")
    state.request_cancel(client, record["id"])
    finished = jobs.run_job(record["id"], settings(tmp_path), redis_factory=lambda *a, **k: client,
                            opener=FakeOpener(dict(SERVED)))
    assert finished["status"] == "CANCELLED"
    assert not (tmp_path / "models/visual/a.bin").exists() and not list((tmp_path / "models/.staging").iterdir())


def test_visual_manifest_matches_what_the_launcher_verifies():
    from scripts.prepare_visual_models import MODELS

    manifest = json.loads(jobs._visual_manifest())
    assert manifest["version"] == "visual-models-v1" and manifest["complete"] is True
    assert [(m["name"], m["bytes"], m["sha256"]) for m in manifest["models"]] == [
        (m["name"], m["bytes"], m["sha256"]) for m in MODELS]


def test_generated_asr_manifest_passes_the_runtime_verification(tmp_path, monkeypatch):
    from workers.transcription import model

    folder = tmp_path / "tiny"
    folder.mkdir()
    (folder / "manifest.json").write_bytes(jobs._whisper_manifest(None))
    with pytest.raises(model.TranscriptionError) as missing:  # the weights themselves are still required
        model.verify_model(folder)
    assert missing.value.code == "ASR_MODEL_INVALID"
    digests = {}
    for name, (size, digest) in model.PINNED_FILES.items():
        with (folder / name).open("wb") as stream:
            stream.truncate(size)  # right size; the hash below stands in for the real weights
        digests[str((folder / name).resolve())] = digest
    monkeypatch.setattr(model, "file_sha256", lambda path: digests[str(Path(path).resolve())])
    assert model.verify_model(folder)["revision"] == model.MODEL_REVISION


# --- Verify, uninstall and cache ------------------------------------------------------------------

def test_verify_records_mismatches_for_the_inventory(tmp_path, fake):
    root = tmp_path / "models"
    write(root, "visual/a.bin", A)
    write(root, "visual/b.bin", b"zzz")
    record = run(tmp_path, FakeRedis(), "verify", "alpha")
    assert record["status"] == "COMPLETED" and record["result"]["mismatched_files"] == ["visual/b.bin"]
    inventory = inv.scan(root, tmp_path / "cache")
    assert inventory["verified"] == {"visual/a.bin": True, "visual/b.bin": False}
    assert inv.entry_state(fake["alpha"], inventory)["status"] == "damaged"


def test_uninstall_keeps_files_another_installed_model_needs(tmp_path, fake):
    root = tmp_path / "models"
    for relative, content in (("comfy/vae/shared.bin", SHARED), ("comfy/diffusion_models/beta.bin", BETA),
                              ("comfy/diffusion_models/gamma.bin", GAMMA)):
        write(root, relative, content)
    plan = jobs.uninstall_plan(fake["beta"], inv.scan(root, tmp_path / "cache"))
    assert [row["at"] for row in plan["remove"]] == ["comfy/diffusion_models/beta.bin"]
    assert plan["kept"] == [{"path": "comfy/vae/shared.bin", "bytes": len(SHARED), "shared_with": ["gamma"]}]
    client = FakeRedis()
    record = run(tmp_path, client, "uninstall", "beta", {"token": plan["token"]})
    assert record["status"] == "COMPLETED" and record["result"] == {"removed_files": 1, "freed_bytes": len(BETA), "kept_shared": 1}
    assert (root / "comfy/vae/shared.bin").exists() and not (root / "comfy/diffusion_models/beta.bin").exists()
    plan = jobs.uninstall_plan(fake["gamma"], inv.scan(root, tmp_path / "cache"))
    assert sorted(row["at"] for row in plan["remove"]) == ["comfy/diffusion_models/gamma.bin", "comfy/vae/shared.bin"]
    assert run(tmp_path, client, "uninstall", "gamma", {"token": plan["token"]})["status"] == "COMPLETED"
    assert (root / "comfy").is_dir() and not any((root / "comfy").rglob("*.bin"))


def test_uninstall_refuses_a_plan_that_changed_after_the_preview(tmp_path, fake):
    root = tmp_path / "models"
    write(root, "visual/a.bin", A)
    write(root, "visual/b.bin", B)
    plan = jobs.uninstall_plan(fake["alpha"], inv.scan(root, tmp_path / "cache"))
    write(root, "visual/b.bin", b"other-size")
    record = run(tmp_path, FakeRedis(), "uninstall", "alpha", {"token": plan["token"]})
    assert (record["status"], record["error_code"]) == ("FAILED", "MODEL_PLAN_CHANGED")
    assert (root / "visual/a.bin").exists()
    assert run(tmp_path, FakeRedis(), "uninstall", "alpha", {"token": "0" * 64})["error_code"] == "MODEL_PLAN_CHANGED"


def test_hard_linked_copies_free_no_space_and_say_so(tmp_path, fake):
    root = tmp_path / "models"
    original = write(tmp_path, "legacy/a.bin", A)
    (root / "visual").mkdir(parents=True)
    os.link(original, root / "visual/a.bin")
    plan = jobs.uninstall_plan(fake["alpha"], inv.scan(root, tmp_path / "cache"))
    assert plan["bytes"] == len(A) and plan["freed_bytes"] == 0


def test_cache_cleanup_removes_only_old_regular_files_of_selected_areas(tmp_path, fake):
    cache, root = tmp_path / "cache", tmp_path / "models"
    old = write(cache, "gpu/triton/kernel.bin", b"k" * 100)
    recent = write(cache, "gpu/cuda/fresh.bin", b"f" * 10)
    other = write(cache, "comfy/x.bin", b"c")
    leftover = write(root, ".staging/0b0b0b0b-0000-4000-8000-000000000000/0.part", b"p" * 7)
    stale = time.time() - 3600
    for path in (old, other, leftover):
        os.utime(path, (stale, stale))
    record = run(tmp_path, FakeRedis(), "clean_cache", None, {"areas": ["gpu", "staging"]})
    assert record["status"] == "COMPLETED" and record["result"] == {"removed_files": 2, "removed_bytes": 107}
    assert not old.exists() and recent.exists() and other.exists() and not leftover.exists()
    assert run(tmp_path, FakeRedis(), "clean_cache", None, {"areas": ["../etc"]})["error_code"] == "MODEL_CACHE_AREA_INVALID"


# --- Job lifecycle ----------------------------------------------------------------------------------

def test_duplicate_deliveries_and_foreign_locks_never_run_twice(tmp_path, fake):
    client = FakeRedis()
    record = job_for(client, "install", "alpha")
    config = settings(tmp_path)
    first = jobs.run_job(record["id"], config, redis_factory=lambda *a, **k: client, opener=FakeOpener(dict(SERVED)))
    again = jobs.run_job(record["id"], config, redis_factory=lambda *a, **k: client, opener=FakeOpener({}))
    assert first["status"] == again["status"] == "COMPLETED"
    blocked = job_for(client, "verify", "alpha")
    client.values[state.ACTIVE_KEY] = "someone-else"
    assert jobs.run_job(blocked["id"], config, redis_factory=lambda *a, **k: client)["error_code"] == "MODEL_JOB_ACTIVE"


def test_only_one_job_holds_the_lock_and_stale_records_become_final():
    client = FakeRedis()
    assert state.create_job(client, "install", "alpha") is not None
    assert state.create_job(client, "verify", "alpha") is None
    queued = json.loads(client.values[next(k for k in client.values if k.startswith("studio:models:job:"))])
    later = datetime.fromisoformat(queued["updated_at"]) + timedelta(seconds=state.QUEUE_EXPIRY_SECONDS + 61)
    assert state.read_job(client, queued["id"], now=later)["error_code"] == "MODEL_JOB_EXPIRED"
    queued["status"] = "RUNNING"
    state.save_job(client, queued)
    later = datetime.now(UTC) + timedelta(seconds=state.ACTIVE_TTL_SECONDS * 2 + 1)
    assert state.read_job(client, queued["id"], now=later)["error_code"] == "MODEL_JOB_STALE"
    assert state.read_job(client, "not-a-uuid") is None


def test_unexpected_errors_still_finish_the_job_and_release_the_lock(tmp_path, fake, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(jobs, "install", broken)
    client = FakeRedis()
    record = run(tmp_path, client, "install", "alpha")
    assert (record["status"], record["error_code"]) == ("FAILED", "MODEL_JOB_FAILED")
    assert state.ACTIVE_KEY not in client.values and record["finished_at"]


def test_inventory_is_read_only_while_fresh_and_well_formed(tmp_path, fake):
    client = FakeRedis()
    config = settings(tmp_path)
    state.publish_inventory(client, inv.scan(config.models_root, config.cache_root))
    assert state.read_inventory(config, redis_factory=lambda *a, **k: client) is not None
    later = datetime.now(UTC) + timedelta(seconds=state.INVENTORY_TTL_SECONDS + 1)
    assert state.read_inventory(config, redis_factory=lambda *a, **k: client, now=later) is None
    client.values[state.INVENTORY_KEY] = "{not json"
    assert state.read_inventory(config, redis_factory=lambda *a, **k: client) is None


def test_usage_marks_only_inside_workers_throttled_and_never_raising():
    client = FakeRedis()
    factory = lambda *a, **k: client  # noqa: E731
    usage._written.clear()
    assert not usage.mark("alpha", environment={"STUDIO_REDIS_URL": "redis://x"}, factory=factory)
    environment = {"STUDIO_REDIS_URL": "redis://x", "STUDIO_WORKER_ROLE": "cpu"}
    assert usage.mark("alpha", environment=environment, factory=factory, clock=lambda: 1000)
    assert not usage.mark("alpha", environment=environment, factory=factory, clock=lambda: 1030)
    assert usage.mark("alpha", environment=environment, factory=factory, clock=lambda: 1061)
    assert "alpha" in client.hashes[state.LAST_USED_KEY]

    def unreachable(*_a, **_k):
        raise ConnectionError("down")

    assert not usage.mark("beta", environment=environment, factory=unreachable, clock=lambda: 5000)
    assert set(state.read_last_used(SimpleNamespace(redis_url=SecretStr("x")), redis_factory=factory)) == {"alpha"}


# --- API ---------------------------------------------------------------------------------------------------

def api(tmp_path, fake, *, inventory=True, report="default", vram=6 * 1024**3, providers=(), sender=None, free=10**13):
    from backend.api import models as routes
    from backend.api.security import admin_user

    client = FakeRedis()
    config = settings(tmp_path, gpu_offload_enabled=bool(vram), generative_enabled=bool(providers),
                      generative_providers=list(providers))
    if inventory:
        scanned = inv.scan(config.models_root, config.cache_root)
        scanned["root"]["free_bytes"] = free  # the test temp folder may be a small tmpfs
        state.publish_inventory(client, scanned)
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def domain_error(_request, exc):
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, exc.status_code)

    app.dependency_overrides[admin_user] = lambda: "00000000-0000-4000-8000-000000000001"
    sent = []
    features = [{"id": "openclip", "enabled": True}, {"id": "transcription", "enabled": True}]
    routes.catalog = lambda: fake
    routes.register_model_routes(
        app, config, redis_factory=lambda *a, **k: client,
        sender=sender or (lambda name, payload, *, expires_seconds: sent.append((name, payload, expires_seconds))),
        worker_report=lambda: None if report is None else {"features": features if report == "default" else report},
        gpu_reader=lambda: {"device": {"vram_total_bytes": vram}} if vram else None)
    return TestClient(app), client, config, sent


@pytest.fixture
def restore_routes():
    from backend.api import models as routes

    original = routes.catalog
    yield
    routes.catalog = original


def test_listing_shows_status_size_vram_last_use_and_why_actions_are_blocked(tmp_path, fake, restore_routes):
    write(tmp_path / "models", "visual/a.bin", A)
    write(tmp_path / "models", "visual/b.bin", B)
    http, client, config, _ = api(tmp_path, fake)
    client.hset(state.LAST_USED_KEY, "alpha", "2026-10-07T10:00:00+00:00")
    body = http.get("/v1/models").json()
    rows = {row["id"]: row for row in body["models"]}
    assert body["manager"]["online"] and body["version"] == "model-manager-v1"
    alpha = rows["alpha"]
    assert (alpha["status"], alpha["installed"], alpha["size_bytes"], alpha["last_used_at"]) == (
        "installed", True, len(A) + len(B), "2026-10-07T10:00:00+00:00")
    assert alpha["in_use_by"] == ["Busca visual"] and alpha["actions"]["uninstall"] == {"allowed": False, "reason": "MODEL_IN_USE"}
    assert rows["beta"]["fits_vram"] is False and rows["beta"]["actions"]["install"]["allowed"]
    assert rows["speech"]["actions"]["uninstall"]["reason"] == "MODEL_REQUIRED"
    assert rows["external"]["actions"]["install"]["reason"] == "MODEL_MANAGED_EXTERNALLY"
    assert {area["id"] for area in body["cache"]} == {"gpu", "comfy", "models", "staging"}


def test_offline_manager_and_unknown_usage_block_every_change(tmp_path, fake, restore_routes):
    http, *_ = api(tmp_path, fake, inventory=False, report=None)
    rows = {row["id"]: row for row in http.get("/v1/models").json()["models"]}
    assert rows["alpha"]["status"] == "unknown" and rows["alpha"]["actions"]["install"]["reason"] == "MODEL_MANAGER_OFFLINE"
    response = http.post("/v1/models/alpha/install", json={"license_acknowledged": True, "confirmed": True})
    assert (response.status_code, response.json()["error"]["code"]) == (503, "MODEL_MANAGER_OFFLINE")
    write(tmp_path / "models", "comfy/diffusion_models/beta.bin", BETA)
    http, *_ = api(tmp_path, fake, report=None)
    rows = {row["id"]: row for row in http.get("/v1/models").json()["models"]}
    assert rows["alpha"]["actions"]["uninstall"]["reason"] == "MODEL_NOT_INSTALLED"
    assert rows["beta"]["actions"]["uninstall"]["allowed"]  # generative usage comes from settings, not the report


def test_install_requires_confirmation_and_queues_one_job(tmp_path, fake, restore_routes):
    http, client, _, sent = api(tmp_path, fake)
    assert http.post("/v1/models/alpha/install", json={"confirmed": True}).status_code == 422
    assert http.post("/v1/models/alpha/install", json={"license_acknowledged": True, "confirmed": False}).status_code == 422
    response = http.post("/v1/models/alpha/install", json={"license_acknowledged": True, "confirmed": True})
    assert response.status_code == 202 and response.json()["status"] == "QUEUED"
    assert sent == [("studio.models.run", {"job_id": response.json()["id"]}, state.QUEUE_EXPIRY_SECONDS)]
    second = http.post("/v1/models/beta/install", json={"license_acknowledged": True, "confirmed": True})
    assert (second.status_code, second.json()["error"]["code"]) == (409, "MODEL_JOB_ACTIVE")
    assert http.get(f"/v1/models/jobs/{response.json()['id']}").json()["status"] == "QUEUED"
    cancelled = http.post(f"/v1/models/jobs/{response.json()['id']}/cancel").json()
    assert cancelled["status"] == "CANCELLED" and state.ACTIVE_KEY not in client.values
    for path in ("/v1/models/external/install", "/v1/models/unknown/install", "/v1/models/..%2Fx/install"):
        assert http.post(path, json={"license_acknowledged": True, "confirmed": True}).status_code in {404, 409}


def test_a_broker_failure_releases_the_lock(tmp_path, fake, restore_routes):
    def failing(*_args, **_kwargs):
        raise ConnectionError("down")

    http, client, _, _ = api(tmp_path, fake, sender=failing)
    response = http.post("/v1/models/alpha/install", json={"license_acknowledged": True, "confirmed": True})
    assert (response.status_code, response.json()["error"]["code"]) == (503, "MODEL_QUEUE_UNAVAILABLE")
    assert state.ACTIVE_KEY not in client.values


def test_disk_space_and_existing_installs_are_checked_by_the_api(tmp_path, fake, restore_routes):
    write(tmp_path / "models", "visual/a.bin", A)
    write(tmp_path / "models", "visual/b.bin", B)
    http, *_ = api(tmp_path, fake)
    response = http.post("/v1/models/alpha/install", json={"license_acknowledged": True, "confirmed": True})
    assert response.json()["error"]["code"] == "MODEL_ALREADY_INSTALLED"
    http, *_ = api(tmp_path, fake, free=10)
    response = http.post("/v1/models/beta/install", json={"license_acknowledged": True, "confirmed": True})
    assert response.json()["error"]["code"] == "MODEL_DISK_FULL"


def test_uninstall_needs_the_previewed_token_and_the_typed_model_id(tmp_path, fake, restore_routes):
    write(tmp_path / "models", "comfy/vae/shared.bin", SHARED)
    write(tmp_path / "models", "comfy/diffusion_models/beta.bin", BETA)
    http, client, _, sent = api(tmp_path, fake)
    preview = http.post("/v1/models/beta/uninstall-preview").json()
    assert preview["file_count"] == 2 and preview["bytes"] == len(SHARED) + len(BETA)
    wrong = http.post("/v1/models/beta/uninstall", json={"token": preview["token"], "confirm_model_id": "gamma"})
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (422, "MODEL_CONFIRMATION_MISMATCH")
    stale = http.post("/v1/models/beta/uninstall", json={"token": "1" * 64, "confirm_model_id": "beta"})
    assert stale.json()["error"]["code"] == "MODEL_PLAN_CHANGED"
    accepted = http.post("/v1/models/beta/uninstall", json={"token": preview["token"], "confirm_model_id": "beta"})
    assert accepted.status_code == 202 and sent and client.values[state.ACTIVE_KEY] == accepted.json()["id"]
    record = state.read_job(client, accepted.json()["id"])
    assert record["payload"] == {"token": preview["token"]}
    http, *_ = api(tmp_path, fake, providers=("beta_provider",))
    blocked = http.post("/v1/models/beta/uninstall-preview")
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (409, "MODEL_IN_USE")


def test_cache_cleanup_accepts_only_known_areas_with_confirmation(tmp_path, fake, restore_routes):
    http, *_ = api(tmp_path, fake)
    assert http.post("/v1/models/cache-cleanup", json={"areas": ["gpu"], "confirmed": False}).status_code == 422
    assert http.post("/v1/models/cache-cleanup", json={"areas": ["/etc"], "confirmed": True}).status_code == 422
    response = http.post("/v1/models/cache-cleanup", json={"areas": ["gpu", "staging", "gpu"], "confirmed": True})
    assert response.status_code == 202 and response.json()["action"] == "clean_cache"


def test_models_role_is_routed_and_imports_only_packages_of_the_api_lock():
    import importlib
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_service_dependencies import imports, lock_names, module_file

    from workers.queue import ROLE_QUEUES, ROLE_TASK_MODULES, TASK_ROUTES

    assert ROLE_QUEUES["models"] == ("models",) and ROLE_TASK_MODULES["models"] == ("workers.tasks.models_entry",)
    assert TASK_ROUTES["studio.models*"] == "models"
    seen, third, pending = set(), set(), ["workers.celery_app", "workers.tasks.models_entry", "workers.model_manager.jobs"]
    while pending:
        name = pending.pop()
        if name in seen or module_file(name) is None:
            continue
        seen.add(name)
        parts = name.split(".")
        pending.extend(".".join(parts[:i]) for i in range(1, len(parts)))
        for target, module_level in imports(name, module_file(name)):
            if not module_level and not name.startswith("workers.model_manager"):
                continue
            root = target.split(".")[0]
            if root in {"backend", "workers", "storage"}:
                pending.append(target)
            elif root not in sys.stdlib_module_names and root != "__future__":
                third.add(root)
    aliases = {"pydantic_settings": "pydantic-settings", "yaml": "pyyaml"}
    installed = lock_names("requirements-api.lock")
    assert {root for root in third if aliases.get(root, root.replace("_", "-").lower()) not in installed} == set()
    assert not {"sqlalchemy", "psycopg", "torch", "cv2", "numpy"} & third
    assert importlib.util.find_spec("workers.tasks.models_entry") is not None


def test_model_manager_service_is_the_only_writer_of_the_models_root():
    import yaml

    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    manager = services["model_manager"]
    assert manager["command"] == ["python", "-m", "workers.serve", "models"]
    assert set(manager["environment"]) == {"STUDIO_WORKER_ROLE", "STUDIO_DEPLOYMENT_MODE", "STUDIO_REDIS_URL",
                                          "STUDIO_MODELS_ROOT", "STUDIO_CACHE_ROOT"}
    assert manager["networks"] == ["studio_private", "studio_download"] and "ports" not in manager
    assert manager["read_only"] is True and manager["cap_drop"] == ["ALL"]
    root = manager["volumes"][0]
    assert root["target"] == "/models" and not root.get("read_only") and "STUDIO_MODELS_HOST_PATH" in root["source"]
    for name, service in services.items():
        for volume in service.get("volumes") or ():
            if isinstance(volume, dict) and volume.get("target", "").startswith("/models") and name != "model_manager":
                assert volume.get("read_only") is True, name
    assert "studio_cache_gpu:/cache" in services["worker_gpu"]["volumes"]
    assert "studio_cache_comfy:/cache" in services["comfy"]["volumes"]
    assert shutil.which  # keeps the import used on every platform


# --- Layout migration ---------------------------------------------------------------------------------

def test_layout_migration_links_verified_bundles_and_keeps_the_old_configuration(tmp_path, fake, monkeypatch):
    from scripts import migrate_models_layout as migration

    monkeypatch.setattr(migration, "catalog", lambda: fake)
    root, config = tmp_path / "models", tmp_path / "config"
    root.mkdir()
    config.mkdir()
    visual = tmp_path / "bundles/visual"
    write(visual, "a.bin", A)
    write(visual, "b.bin", B)
    write(visual, "manifest.json", b'{"version": "visual-models-v1"}')
    rife = tmp_path / "bundles/rife"
    write(rife, "tool", MEMBER)
    (config / "local-visual-models.txt").write_text(str(visual), encoding="utf-8")
    (config / "local-professional.json").write_text(json.dumps({"version": "studio-local-professional-v1",
                                                                "rife_bundle": str(rife)}), encoding="utf-8")
    assert migration.main(["--models-root", str(root), "--config-dir", str(config)]) == 0
    assert not (root / "visual").exists()  # dry run changes nothing
    assert migration.main(["--models-root", str(root), "--config-dir", str(config), "--apply"]) == 0
    assert os.path.samefile(root / "visual/a.bin", visual / "a.bin") and os.path.samefile(root / "rife/tool", rife / "tool")
    assert (root / "visual/manifest.json").exists() and (visual / "a.bin").read_bytes() == A
    assert (config / "local-visual-models.txt").read_text(encoding="utf-8") == str((root / "visual").resolve())
    assert json.loads((config / "local-professional.json").read_text(encoding="utf-8"))["rife_bundle"] == str((root / "rife").resolve())
    assert (config / "local-visual-models.txt.before-models-layout").read_text(encoding="utf-8") == str(visual)
    result = migration.plan(root, migration.sources(config))
    assert result["links"] == [] and len(result["present"]) == 3  # running again is a no-op


def test_layout_migration_changes_nothing_when_a_file_differs(tmp_path, fake, monkeypatch):
    from scripts import migrate_models_layout as migration

    monkeypatch.setattr(migration, "catalog", lambda: fake)
    root, config = tmp_path / "models", tmp_path / "config"
    root.mkdir()
    config.mkdir()
    visual = tmp_path / "bundles/visual"
    write(visual, "a.bin", A)
    write(visual, "b.bin", B)
    write(root, "visual/b.bin", b"zzz")
    (config / "local-visual-models.txt").write_text(str(visual), encoding="utf-8")
    assert migration.main(["--models-root", str(root), "--config-dir", str(config), "--apply"]) == 1
    assert not (root / "visual/a.bin").exists() and (root / "visual/b.bin").read_bytes() == b"zzz"
    assert (config / "local-visual-models.txt").read_text(encoding="utf-8") == str(visual)
