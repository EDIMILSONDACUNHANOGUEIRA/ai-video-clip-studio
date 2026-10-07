"""Confirmed model jobs, run one at a time by the ``models`` worker.

* install: downloads only catalog files from their pinned HTTPS sources (every redirect stays on
  the allowed domains), checks size and SHA-256 before anything reaches its final place, never
  overwrites an existing file and writes into a per-job staging folder on the same disk.
* verify: hashes what is present and records the result for the inventory.
* uninstall: removes exactly the files of a previewed plan (same identities), keeping files that
  another installed model still needs; never a directory tree, never a link.
* clean_cache: removes old regular files from the selected disposable cache areas and staging
  left by finished jobs.

Errors are public codes; logs carry no URLs with credentials, paths of user media or secrets.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import ssl
import stat
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from storage.inventory import is_link
from workers.model_manager import inventory as inv
from workers.model_manager.catalog import BUNDLES, CACHE_AREAS, catalog, host_allowed, owners
from workers.model_manager.state import (
    ACTIVE_KEY,
    ACTIVE_TTL_SECONDS,
    INVENTORY_TTL_SECONDS,
    cancel_requested,
    publish_inventory,
    read_job,
    redis_client,
    refresh,
    release,
    save_job,
    utcnow,
)

USER_AGENT = "AI-Video-Clip-Studio-model-manager/1"
CHUNK = 1024 * 1024
MAX_MEMBER_BYTES = 64 * 1024 * 1024
CACHE_MIN_AGE_SECONDS = 600
VISUAL = ("visual/openclip.safetensors", "visual/face.tflite", "visual/pose.task")
log = logging.getLogger(__name__)


class ModelJobError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Cancelled(Exception):
    pass


# --- Transport -------------------------------------------------------------------------------------

class _AllowedRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or not host_allowed(target.hostname) or target.username or target.password:
            raise ModelJobError("MODEL_SOURCE_UNTRUSTED")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def make_opener():
    """HTTPS with certificate checks, no proxies from the environment, no cookies, allowed redirects."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _AllowedRedirects(),
                                       urllib.request.HTTPSHandler(context=ssl.create_default_context()))


def _open(opener, url: str, timeout: float, headers: dict | None = None):
    source = urlsplit(url)
    if source.scheme != "https" or not host_allowed(source.hostname):
        raise ModelJobError("MODEL_SOURCE_UNTRUSTED")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity",
                                                   **(headers or {})})
    try:
        response = opener.open(request, timeout=timeout)
    except ModelJobError:
        raise
    except urllib.error.HTTPError as error:
        raise ModelJobError("MODEL_SOURCE_UNAVAILABLE") from error
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise ModelJobError("MODEL_SOURCE_UNREACHABLE") from error
    final = urlsplit(response.geturl())
    if final.scheme != "https" or not host_allowed(final.hostname):
        response.close()
        raise ModelJobError("MODEL_SOURCE_UNTRUSTED")
    return response


class RemoteZip(io.RawIOBase):
    """A seekable view of a remote zip that reads only the ranges ``zipfile`` asks for."""

    def __init__(self, opener, url: str, size: int, timeout: float, budget: int):
        super().__init__()
        self.opener, self.url, self.size, self.timeout = opener, url, size, timeout
        self.position, self.downloaded, self.budget = 0, 0, budget

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        target = offset if whence == 0 else self.position + offset if whence == 1 else self.size + offset
        if not 0 <= target <= self.size:
            raise ModelJobError("MODEL_ARCHIVE_INVALID")
        self.position = target
        return target

    def read(self, length=-1):
        length = self.size - self.position if length is None or length < 0 else min(length, self.size - self.position)
        if length <= 0:
            return b""
        if length > MAX_MEMBER_BYTES or self.downloaded + length > self.budget:
            raise ModelJobError("MODEL_ARCHIVE_BUDGET")
        end = self.position + length - 1
        with _open(self.opener, self.url, self.timeout, {"Range": f"bytes={self.position}-{end}"}) as response:
            expected = f"bytes {self.position}-{end}/{self.size}"
            if response.status != 206 or response.headers.get("Content-Range", "").strip() != expected:
                raise ModelJobError("MODEL_SOURCE_CHANGED")
            value = response.read(length + 1)
        if len(value) != length:
            raise ModelJobError("MODEL_SOURCE_CHANGED")
        self.position += length
        self.downloaded += length
        return value

    def readinto(self, buffer):
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)


# --- Files -----------------------------------------------------------------------------------------

def _ensure_directory(root: Path, relative: PurePosixPath) -> Path:
    """Create ``root/relative`` one level at a time, refusing links and non-directories."""
    path = root
    for part in relative.parts:
        path = path / part
        try:
            path.mkdir(mode=0o755)
        except FileExistsError:
            pass
        info = path.lstat()
        if is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise ModelJobError("MODEL_PATH_UNSAFE")
    return path


def _hash(path: Path, progress, check) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(CHUNK):
            digest.update(block)
            progress(len(block))
            check()
    return digest.hexdigest()


def _place(root: Path, relative: str, temporary: Path, executable: bool) -> os.stat_result:
    """Move a verified staging file to its final place without ever replacing an existing file."""
    final_parent = _ensure_directory(root, PurePosixPath(relative).parent)
    final = final_parent / PurePosixPath(relative).name
    temporary.chmod(0o755 if executable else 0o644)
    try:
        os.link(temporary, final)
        temporary.unlink()
    except FileExistsError:
        raise ModelJobError("MODEL_FILE_CONFLICT") from None
    except OSError:
        # Some bind-mounted filesystems do not support hard links; only this worker writes here.
        if os.path.lexists(final):
            raise ModelJobError("MODEL_FILE_CONFLICT") from None
        os.replace(temporary, final)
    return final.lstat()


class Job:
    """Progress, cancellation and the single-job lock while one job runs."""

    def __init__(self, client, record: dict, deadline: float):
        self.client, self.record, self.deadline = client, record, deadline
        self._saved = 0.0
        self._checked = 0.0
        self._stop = threading.Event()

    def start(self):
        def keep_lock():
            while not self._stop.wait(30):
                try:
                    refresh(self.client, self.record["id"])
                except Exception:  # noqa: BLE001 - a missed refresh only shortens the lock
                    log.warning("Model job lock was not refreshed")

        threading.Thread(target=keep_lock, name="model-job-lock", daemon=True).start()

    def stop(self):
        self._stop.set()

    def total(self, value: int):
        self.record["bytes_total"] = int(value)
        self.save(force=True)

    def progress(self, amount: int):
        self.record["bytes_done"] = int(self.record.get("bytes_done", 0)) + amount
        self.save()

    def save(self, force=False):
        now = time.monotonic()
        if force or now - self._saved >= 1:
            self._saved = now
            save_job(self.client, self.record)

    def check(self):
        now = time.monotonic()
        if now > self.deadline:
            raise ModelJobError("MODEL_JOB_TIMEOUT")
        if now - self._checked >= 0.5:  # at most two broker reads per second
            self._checked = now
            if cancel_requested(self.client, self.record["id"]):
                raise Cancelled()


def _download(opener, item, temporary: Path, job: Job, timeout: float) -> None:
    with _open(opener, item.source.url, timeout) as response:
        declared = response.headers.get("Content-Length")
        if declared is not None and declared.isdigit() and int(declared) != item.bytes:
            raise ModelJobError("MODEL_SOURCE_CHANGED")
        digest, size = hashlib.sha256(), 0
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as output:
            while True:
                try:
                    chunk = response.read(CHUNK)
                except OSError as error:
                    raise ModelJobError("MODEL_SOURCE_UNREACHABLE") from error
                if not chunk:
                    break
                size += len(chunk)
                if size > item.bytes:
                    raise ModelJobError("MODEL_SOURCE_CHANGED")
                digest.update(chunk)
                output.write(chunk)
                job.progress(len(chunk))
                job.check()
    if size != item.bytes or digest.hexdigest() != item.sha256:
        raise ModelJobError("MODEL_CHECKSUM_MISMATCH")


def _members(opener, url: str, archive_bytes: int, items, staging: dict, job: Job, timeout: float) -> None:
    budget = sum(item.bytes for item in items) * 2 + 8 * 1024 * 1024
    try:
        archive = zipfile.ZipFile(RemoteZip(opener, url, archive_bytes, timeout, budget))
    except zipfile.BadZipFile as error:
        raise ModelJobError("MODEL_ARCHIVE_INVALID") from error
    with archive:
        for item in items:
            try:
                info = archive.getinfo(item.source.member)
            except KeyError:
                raise ModelJobError("MODEL_ARCHIVE_INVALID") from None
            if info.file_size != item.bytes or info.file_size > MAX_MEMBER_BYTES or info.is_dir():
                raise ModelJobError("MODEL_SOURCE_CHANGED")
            data = archive.read(info)
            if len(data) != item.bytes or hashlib.sha256(data).hexdigest() != item.sha256:
                raise ModelJobError("MODEL_CHECKSUM_MISMATCH")
            descriptor = os.open(staging[item.path], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
            job.progress(item.bytes)
            job.check()


def _whisper_manifest(entry) -> bytes:
    from workers.transcription.model import (
        LICENSE_URL,
        MODEL_BASE_URL,
        MODEL_ID,
        MODEL_REVISION,
        PINNED_FILES,
    )

    return json.dumps({
        "schema_version": 1, "id": MODEL_ID, "revision": MODEL_REVISION, "license": "MIT",
        "prepared_at": utcnow().isoformat(), "prepared_by": "model-manager",
        "model_card_url": f"{MODEL_BASE_URL}/README.md", "upstream_license_url": LICENSE_URL,
        "files": {name: {"bytes": size, "sha256": checksum} for name, (size, checksum) in PINNED_FILES.items()},
    }, indent=2).encode()


GENERATORS = {"whisper/tiny/manifest.json": _whisper_manifest}


def _visual_manifest() -> bytes:
    """Same format as ``scripts/prepare_visual_models.py`` writes; the launcher checks it."""
    models = []
    for model_id in ("openclip-vit-b-32", "mediapipe-landmarks"):
        entry = catalog()[model_id]
        for item in entry.files:
            models.append({"name": PurePosixPath(item.path).name, "url": item.source.url, "sha256": item.sha256,
                           "bytes": item.bytes, "license": entry.license, "model_card": entry.license_url})
    order = {PurePosixPath(path).name: index for index, path in enumerate(VISUAL)}
    models.sort(key=lambda row: order[row["name"]])
    return json.dumps({"version": "visual-models-v1", "complete": True, "models": models,
                       "prepared_by": "model-manager"}, indent=2).encode()


def _write_new(root: Path, relative: str, content: bytes, staging: Path) -> bool:
    if inv.safe_lstat(root, relative):
        return False
    temporary = staging / f"generated-{hashlib.sha256(relative.encode()).hexdigest()[:16]}"
    temporary.write_bytes(content)
    _place(root, relative, temporary, False)
    return True


# --- Actions ---------------------------------------------------------------------------------------

def _placer(entry, legacy: str | None):
    if legacy is None:
        return lambda path: path
    canonical = next(canonical for canonical, old in entry.legacy_prefixes if old == legacy)
    return lambda path: legacy + path[len(canonical):] if path.startswith(canonical + "/") else path


def _record(settings, records: dict) -> None:
    """Verification records only spare a later re-hash; failing to write them fails nothing."""
    try:
        inv.write_verified(Path(settings.cache_root), records)
    except OSError:
        log.warning("Model verification records were not written")


def install(entry, settings, job: Job, *, opener) -> dict:
    root, record = Path(settings.models_root), job.record
    if not entry.installable:
        raise ModelJobError("MODEL_NOT_INSTALLABLE")
    staging = _ensure_directory(root, PurePosixPath(inv.STAGING)) / record["id"]
    staging.mkdir(mode=0o700)
    try:
        present, missing, legacy = [], [], None
        for item in entry.files:
            places = [(path, prefix, inv.safe_lstat(root, path)) for path, prefix in inv.locate(item.path, entry)]
            if any(info is False for _, _, info in places):
                raise ModelJobError("MODEL_PATH_UNSAFE")
            found = next(((path, prefix, info) for path, prefix, info in places if info), None)
            if found and found[2].st_size != item.bytes:
                raise ModelJobError("MODEL_FILE_CONFLICT")
            if found:
                present.append((item, found[0]))
                legacy = legacy or found[1]
            else:
                missing.append(item)
        # A model already partly at its legacy place is completed there, never split in two.
        place = _placer(entry, legacy)
        missing = [(item, place(item.path)) for item in missing]
        needed = sum(item.bytes for item, _ in missing)
        if shutil.disk_usage(root).free < needed + settings.models_free_space_margin_bytes:
            raise ModelJobError("MODEL_DISK_FULL")
        job.total(sum(item.bytes for item in entry.files))
        records = {}
        for item, path in present:  # verify what is already there before adding anything
            if _hash(root / path, job.progress, job.check) != item.sha256:
                raise ModelJobError("MODEL_FILE_CONFLICT")
            info = (root / path).lstat()
            records[path] = {"sha256": item.sha256, "bytes": info.st_size, "mtime_ns": info.st_mtime_ns, "inode": info.st_ino}
        temporary = {item.path: staging / f"{index}.part" for index, (item, _) in enumerate(missing)}
        archives: dict[tuple[str, int], list] = {}
        for item, _ in missing:
            if item.bundled:
                content = (BUNDLES / item.bundled).read_bytes()
                if len(content) != item.bytes or hashlib.sha256(content).hexdigest() != item.sha256:
                    raise ModelJobError("MODEL_CHECKSUM_MISMATCH")
                temporary[item.path].write_bytes(content)
                job.progress(item.bytes)
            elif item.source.member:
                archives.setdefault((item.source.url, item.source.archive_bytes), []).append(item)
            else:
                _download(opener, item, temporary[item.path], job, settings.models_download_timeout_seconds)
            job.check()
        for (url, size), items in archives.items():
            _members(opener, url, size, items, temporary, job, settings.models_download_timeout_seconds)
        # Everything verified: only now does any file reach its final place.
        for item, path in missing:
            info = _place(root, path, temporary[item.path], item.executable)
            records[path] = {"sha256": item.sha256, "bytes": info.st_size, "mtime_ns": info.st_mtime_ns, "inode": info.st_ino}
        generated = [place(relative) for relative in entry.generated
                     if _write_new(root, place(relative), GENERATORS[relative](entry), staging)]
        if entry.folder == "visual" and all(inv.safe_lstat(root, path) for path in VISUAL):
            if _write_new(root, "visual/manifest.json", _visual_manifest(), staging):
                generated.append("visual/manifest.json")
        _record(settings, records)
        return {"downloaded_files": len(missing), "verified_files": len(present), "generated": generated,
                "downloaded_bytes": needed}
    finally:
        _remove_own_staging(staging)


def verify(entry, settings, job: Job) -> dict:
    root = Path(settings.models_root)
    targets = []
    for item in entry.files:
        for path, _ in inv.locate(item.path, entry):
            info = inv.safe_lstat(root, path)
            if info is False:
                raise ModelJobError("MODEL_PATH_UNSAFE")
            if info:
                targets.append((item, path))
                break
    if not targets:
        raise ModelJobError("MODEL_NOT_INSTALLED")
    job.total(sum(item.bytes for item, _ in targets))
    records, mismatched = {}, []
    for item, path in targets:
        before = (root / path).lstat()
        digest = _hash(root / path, job.progress, job.check) if before.st_size == item.bytes else None
        if digest != item.sha256:
            mismatched.append(path)
        records[path] = {"sha256": digest or "size-mismatch", "bytes": before.st_size,
                         "mtime_ns": before.st_mtime_ns, "inode": before.st_ino}
    _record(settings, records)
    return {"verified_files": len(targets) - len(mismatched), "mismatched_files": mismatched[:16]}


def uninstall_plan(entry, inventory: dict) -> dict:
    """The exact files an uninstall would remove (shared by the API preview and the worker)."""
    files = inventory.get("files") or {}
    installed = {other.id for other in catalog().values() if other.files
                 and inv.entry_state(other, inventory)["status"] in {"installed", "partial", "damaged"}}
    remove, kept = [], []
    for item in entry.files:
        current = files.get(item.path)
        if not current:
            continue
        sharing = sorted(owner for owner in owners(item.path) if owner != entry.id and owner in installed)
        if sharing:
            kept.append({"path": current["at"], "bytes": current["bytes"], "shared_with": sharing})
        else:
            remove.append({key: current[key] for key in ("at", "bytes", "mtime_ns", "inode", "links")})
    generated = (inventory.get("generated") or {})
    extra = [path for path in entry.generated if generated.get(path)]
    if entry.folder == "visual":
        extra.append("visual/manifest.json")
    identity = sorted([row["at"], row["bytes"], row["mtime_ns"], row["inode"]] for row in remove)
    token = hashlib.sha256(json.dumps([entry.id, identity], separators=(",", ":")).encode()).hexdigest()
    return {"remove": remove, "kept": kept, "metadata": extra, "token": token,
            "bytes": sum(row["bytes"] for row in remove),
            "freed_bytes": sum(row["bytes"] for row in remove if row["links"] == 1)}


def uninstall(entry, settings, job: Job, token: str) -> dict:
    root = Path(settings.models_root)
    current = inv.scan(root, Path(settings.cache_root), active_job=job.record["id"])
    plan = uninstall_plan(entry, current)
    if plan["token"] != token or not plan["remove"]:
        raise ModelJobError("MODEL_PLAN_CHANGED")
    job.total(plan["bytes"])
    removed, freed = 0, 0
    for row in plan["remove"]:
        job.check()
        info = inv.safe_lstat(root, row["at"])
        if not info or (info.st_size, info.st_mtime_ns, info.st_ino) != (row["bytes"], row["mtime_ns"], row["inode"]):
            raise ModelJobError("MODEL_PLAN_CHANGED")
        (root / row["at"]).unlink()  # one verified regular file, never a tree or a link
        removed += 1
        freed += row["bytes"] if info.st_nlink == 1 else 0
        job.progress(row["bytes"])
    for relative in plan["metadata"]:
        for path, _ in inv.locate(relative, entry):
            if inv.safe_lstat(root, path):
                (root / path).unlink()
    _prune_empty(root, [row["at"] for row in plan["remove"]], stop=entry.folder)
    return {"removed_files": removed, "freed_bytes": freed, "kept_shared": len(plan["kept"])}


def clean_cache(settings, job: Job, areas: list[str]) -> dict:
    allowed = {area.id: area for area in CACHE_AREAS}
    if not areas or any(area not in allowed and area != "staging" for area in areas):
        raise ModelJobError("MODEL_CACHE_AREA_INVALID")
    cutoff = time.time() - CACHE_MIN_AGE_SECONDS
    deadline = time.monotonic() + 60
    removed, size = 0, 0
    for area in areas:
        if area == "staging":
            base = Path(settings.models_root) / inv.STAGING
        else:
            base = Path(settings.cache_root) / allowed[area].path
        found, _ = inv._scan_tree(base, deadline, inv.MAX_CACHE_FILES, older_than=cutoff)
        for path, info in found:
            if area == "staging" and job.record["id"] in path.parts:
                continue
            job.check()
            current = path.lstat()
            if is_link(current) or not stat.S_ISREG(current.st_mode) or current.st_ino != info.st_ino:
                continue
            path.unlink()
            removed += 1
            size += info.st_size
        _prune_tree(base)
    return {"removed_files": removed, "removed_bytes": size}


def _prune_empty(root: Path, paths: list[str], *, stop: str) -> None:
    """Remove now-empty parent folders of removed files, never above the entry folder."""
    for relative in sorted(paths, key=lambda value: -len(PurePosixPath(value).parts)):
        parent = PurePosixPath(relative).parent
        while parent.parts and parent.as_posix() != stop and len(parent.parts) > 1:
            try:
                (root / parent).rmdir()
            except OSError:
                break
            parent = parent.parent


def _prune_tree(base: Path) -> None:
    for current, folders, _files in os.walk(base, topdown=False):
        for folder in folders:
            path = Path(current) / folder
            try:
                if not is_link(path.lstat()):
                    path.rmdir()
            except OSError:
                continue


def _remove_own_staging(staging: Path) -> None:
    try:
        for item in staging.iterdir():
            info = item.lstat()
            if not is_link(info) and stat.S_ISREG(info.st_mode):
                item.unlink()
        staging.rmdir()
    except OSError:
        log.warning("Model staging folder was left for the cache cleanup")


# --- Entry point ------------------------------------------------------------------------------------

def publish(settings, client, active_job=None) -> None:
    inventory = inv.scan(Path(settings.models_root), Path(settings.cache_root), active_job=active_job)
    publish_inventory(client, inventory)


def run_job(job_id: str, settings, *, redis_factory=None, opener=None) -> dict | None:
    with redis_client(settings, redis_factory, timeout=10) as client:
        record = read_job(client, job_id)
        if not record or record.get("status") != "QUEUED":
            return record  # duplicate delivery or an expired/cancelled job
        holder = client.get(ACTIVE_KEY)
        holder = holder.decode() if isinstance(holder, bytes) else holder
        if holder != job_id and not (holder is None and client.set(ACTIVE_KEY, job_id, nx=True, ex=ACTIVE_TTL_SECONDS)):
            record.update(status="FAILED", error_code="MODEL_JOB_ACTIVE")
            return save_job(client, record)
        entry = catalog().get(record.get("model_id") or "")
        record.update(status="RUNNING", started_at=utcnow().isoformat())
        save_job(client, record)
        job = Job(client, record, time.monotonic() + settings.models_install_max_seconds)
        job.start()
        try:
            if record["action"] != "clean_cache" and entry is None:
                raise ModelJobError("MODEL_UNKNOWN")
            if record["action"] == "install":
                result = install(entry, settings, job, opener=opener or make_opener())
            elif record["action"] == "verify":
                result = verify(entry, settings, job)
            elif record["action"] == "uninstall":
                result = uninstall(entry, settings, job, str((record.get("payload") or {}).get("token", "")))
            elif record["action"] == "clean_cache":
                result = clean_cache(settings, job, list((record.get("payload") or {}).get("areas") or []))
            else:
                raise ModelJobError("MODEL_JOB_ACTION_INVALID")
            record.update(status="COMPLETED", result=result)
        except Cancelled:
            record.update(status="CANCELLED", error_code="MODEL_JOB_CANCELLED")
        except ModelJobError as error:
            record.update(status="FAILED", error_code=error.code)
        except Exception as error:  # noqa: BLE001 - the job record must always reach a final state
            log.warning("Model job failed: %s", type(error).__name__)
            record.update(status="FAILED", error_code="MODEL_JOB_FAILED")
        finally:
            job.stop()
            # The inventory goes first: whoever sees the job finish must also see its effect.
            try:
                publish(settings, client)
            except Exception:  # noqa: BLE001 - the periodic heartbeat publishes again
                log.warning("Model inventory was not published after the job")
            record["finished_at"] = utcnow().isoformat()
            save_job(client, record)
            release(client, job_id)
        return record


__all__ = ["INVENTORY_TTL_SECONDS", "ModelJobError", "run_job", "uninstall_plan"]
