"""What is on the models root and in the caches: presence, size and identity from ``lstat`` only,
bounded in files and time. Content hashes come from the verification records the jobs write, so a
scan never reads a model. Links are never followed and never count as installed."""

from __future__ import annotations

import json
import os
import shutil
import stat
import time
from pathlib import Path, PurePosixPath

from storage.inventory import is_link
from workers.model_manager.catalog import CACHE_AREAS, catalog, owners
from workers.model_manager.state import INVENTORY_VERSION, utcnow

STAGING = ".staging"
VERIFIED = "models/verified.json"  # under the cache root
MAX_VERIFIED_BYTES = 256 * 1024
MAX_CACHE_FILES = 20_000
MAX_OLLAMA_MANIFESTS = 64


def safe_lstat(root: Path, relative: str):
    """``lstat`` of ``root/relative`` when every component is a real directory and the leaf is a
    regular file; ``None`` when absent; ``False`` when something on the way is a link or a non-file."""
    path = root
    parts = PurePosixPath(relative).parts
    for index, part in enumerate(parts):
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        except OSError:
            return False
        if is_link(info):
            return False
        last = index == len(parts) - 1
        if (last and not stat.S_ISREG(info.st_mode)) or (not last and not stat.S_ISDIR(info.st_mode)):
            return False
    return info


def locate(path: str, entry):
    """Candidate on-disk places for a catalog path: canonical first, then each legacy prefix."""
    yield path, None
    for canonical, legacy in entry.legacy_prefixes:
        if path.startswith(canonical + "/"):
            yield legacy + path[len(canonical):], legacy


def _identity(info) -> dict:
    return {"bytes": info.st_size, "mtime_ns": info.st_mtime_ns, "inode": info.st_ino, "links": info.st_nlink}


def read_verified(cache_root: Path) -> dict:
    """``{on-disk path: {sha256, bytes, mtime_ns, inode}}`` written after hashing a file."""
    info = safe_lstat(cache_root, VERIFIED)
    if not info or info.st_size > MAX_VERIFIED_BYTES:
        return {}
    try:
        document = json.loads((cache_root / VERIFIED).read_bytes())
    except (OSError, ValueError):
        return {}
    files = document.get("files") if isinstance(document, dict) else None
    return {key: value for key, value in (files or {}).items()
            if isinstance(key, str) and isinstance(value, dict)} if isinstance(files, dict) else {}


def write_verified(cache_root: Path, records: dict) -> None:
    folder = cache_root / "models"
    folder.mkdir(parents=True, exist_ok=True)
    if is_link(folder.lstat()):
        raise OSError("cache folder is a link")
    current = read_verified(cache_root)
    current.update(records)
    content = json.dumps({"version": 1, "files": current}, sort_keys=True).encode()
    if len(content) > MAX_VERIFIED_BYTES:
        raise OSError("verification records too large")
    temporary = folder / f".verified-{os.getpid()}.tmp"
    temporary.write_bytes(content)
    os.replace(temporary, folder / "verified.json")


def _scan_tree(root: Path, deadline: float, limit: int, *, older_than: float | None = None):
    """``(files, complete)`` of regular files below ``root`` without following links."""
    files, stack = [], [root]
    try:
        if is_link(root.lstat()) or not root.is_dir():
            return files, True
    except FileNotFoundError:
        return files, True
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for item in entries:
            if len(files) >= limit or time.monotonic() > deadline:
                return files, False
            try:
                # lstat, not the cached DirEntry stat: on Windows that one has no inode.
                info = Path(item.path).lstat()
            except OSError:
                continue
            if is_link(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                stack.append(Path(item.path))
            elif stat.S_ISREG(info.st_mode) and (older_than is None or info.st_mtime < older_than):
                files.append((Path(item.path), info))
    return files, True


def _ollama(root: Path) -> list[dict]:
    """Models in the Ollama store, read from its manifests (sizes as declared there)."""
    base = root / "ollama" / "manifests"
    found, _ = _scan_tree(base, time.monotonic() + 2, MAX_OLLAMA_MANIFESTS)
    models = []
    for path, info in found:
        if info.st_size > 64 * 1024:
            continue
        try:
            document = json.loads(path.read_bytes())
            layers = [*document.get("layers", []), document.get("config") or {}]
            size = sum(int(layer.get("size", 0)) for layer in layers if isinstance(layer, dict))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        parts = path.relative_to(base).parts  # registry/namespace/model/tag
        if len(parts) != 4:
            continue
        name = parts[2] if parts[1] == "library" else f"{parts[1]}/{parts[2]}"
        models.append({"name": f"{name}:{parts[3]}"[:120], "bytes": size,
                       "modified_at": int(info.st_mtime)})
    return sorted(models, key=lambda item: item["name"])


def scan(models_root: Path, cache_root: Path, *, active_job: str | None = None, deadline_seconds: float = 10) -> dict:
    deadline = time.monotonic() + deadline_seconds
    models_root, cache_root = Path(models_root), Path(cache_root)
    verified = read_verified(cache_root)
    files, unsafe, generated, checks = {}, [], {}, {}
    for entry in catalog().values():
        for item in entry.files:
            for candidate, legacy in locate(item.path, entry):
                info = safe_lstat(models_root, candidate)
                if info is False:
                    unsafe.append(candidate)
                    break
                if info:
                    files[item.path] = {"at": candidate, "legacy": legacy, **_identity(info)}
                    record = verified.get(candidate) or {}
                    if (record.get("bytes"), record.get("mtime_ns"), record.get("inode")) == (
                            info.st_size, info.st_mtime_ns, info.st_ino):
                        checks[item.path] = record.get("sha256") == item.sha256
                    break
        for relative in entry.generated:
            for candidate, _legacy in locate(relative, entry):
                info = safe_lstat(models_root, candidate)
                if info:
                    generated[relative] = True
                    break
    cache = {}
    for area in CACHE_AREAS:
        found, complete = _scan_tree(cache_root / area.path, deadline, MAX_CACHE_FILES)
        cache[area.id] = {"bytes": sum(info.st_size for _, info in found), "files": len(found), "complete": complete}
    staged, complete = _scan_tree(models_root / STAGING, deadline, MAX_CACHE_FILES)
    leftovers = [path for path, _ in staged if active_job is None or active_job not in path.parts]
    cache["staging"] = {"bytes": sum(info.st_size for path, info in staged if path in leftovers),
                        "files": len(leftovers), "complete": complete}
    try:
        usage = shutil.disk_usage(models_root)
        disk = {"free_bytes": usage.free, "total_bytes": usage.total}
    except OSError:
        disk = {"free_bytes": None, "total_bytes": None}
    return {
        "version": INVENTORY_VERSION, "observed_at": utcnow().isoformat(),
        "root": {**disk, "writable": os.access(models_root, os.W_OK)},
        "files": files, "verified": checks, "generated": generated, "unsafe": sorted(set(unsafe))[:32],
        "ollama": _ollama(models_root), "cache": cache, "active_job": active_job,
    }


def entry_state(entry, inventory: dict) -> dict:
    """Status of one Studio-managed entry from an inventory (used by the API and the jobs)."""
    files = inventory.get("files") or {}
    checks = inventory.get("verified") or {}
    present = [item for item in entry.files if item.path in files]
    wrong = [item.path for item in present if files[item.path].get("bytes") != item.bytes
             or checks.get(item.path) is False]
    generated = all((inventory.get("generated") or {}).get(path) for path in entry.generated)
    unsafe = [path for path in inventory.get("unsafe") or () if path.split("/")[0] in {entry.folder} | {
        legacy.split("/")[0] for _, legacy in entry.legacy_prefixes}]
    if not entry.files:
        status = "unavailable"
    elif wrong or unsafe:
        status = "damaged"
    elif len(present) == len(entry.files) and generated:
        status = "installed"
    elif any(owners(item.path) == (entry.id,) for item in present):
        status = "partial"
    else:
        # Nothing of its own on disk: files shared with another model (such as a text encoder) do
        # not make this one "partly installed", and do not keep that file alive on uninstall.
        status = "not_installed"
    legacy = next((files[item.path]["legacy"] for item in present if files[item.path].get("legacy")), None)
    canonical = entry.legacy_prefixes[0][0] if entry.legacy_prefixes else entry.folder
    location = (legacy or canonical) if present else None
    return {
        "status": status,
        "installed_bytes": sum(files[item.path]["bytes"] for item in present),
        "missing_bytes": sum(item.bytes for item in entry.files if item.path not in files),
        "verified": bool(entry.files) and all(checks.get(item.path) is True for item in entry.files),
        "damaged_files": sorted(set(wrong + unsafe))[:16],
        "location": location,
    }
