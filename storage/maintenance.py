"""Explicit offline cleanup of old, unreferenced attempt files only."""

import hashlib
import hmac
import json
import os
import re
import stat
import time
from pathlib import Path, PurePosixPath

from sqlalchemy import func, select

from backend.core.errors import DomainError
from backend.models import JobStep, MediaArtifact, MusicAsset, ProcessingJob, Video
from storage.inventory import is_link

KEY = re.compile(r"^attempts/[a-f0-9]{32}/workspace/[A-Za-z0-9._/-]{1,500}$")
DAY_NS = 86_400 * 1_000_000_000


def failure(code):
    raise DomainError(code, "A manutenção foi interrompida. Gere uma nova prévia.", 409)


def fingerprint(plan):
    return hashlib.sha256(
        json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def safe_path(root, key):
    if not KEY.fullmatch(key) or any(part in {"", ".", ".."} for part in key.split("/")):
        failure("CLEANUP_INVALID_PATH")
    path = root
    for part in PurePosixPath(key).parts:
        path = path / part
        if is_link(path.lstat()):
            failure("CLEANUP_UNSAFE_ENTRY")
    if not path.resolve().is_relative_to(root):
        failure("CLEANUP_INVALID_PATH")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        failure("CLEANUP_UNSAFE_ENTRY")
    return path, info


def protected_keys(sessions, root):
    protected = set()
    with sessions() as session:
        active = session.scalar(
            select(func.count())
            .select_from(ProcessingJob)
            .where(ProcessingJob.status.not_in(("COMPLETED", "FAILED")))
        )
        if active:
            failure("MAINTENANCE_BUSY")
        for model in (Video, MusicAsset, MediaArtifact):
            protected.update(session.scalars(select(model.storage_key)))

        def checkpoint_paths(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key in {"path", "storage_key", "workspace", "source_path"} and isinstance(
                        item, str
                    ):
                        candidate = item.replace("\\", "/")
                        if candidate.startswith("attempts/"):
                            protected.add(candidate)
                        elif candidate.startswith(root.as_posix() + "/"):
                            protected.add(candidate[len(root.as_posix()) + 1 :])
                    elif isinstance(item, (dict, list)):
                        checkpoint_paths(item)
            elif isinstance(value, list):
                for item in value:
                    checkpoint_paths(item)

        for checkpoint in session.scalars(select(JobStep.checkpoint)):
            checkpoint_paths(checkpoint)
    return protected


def create_plan(storage, sessions, *, minimum_age_days=7, cutoff_ns=None):
    if type(minimum_age_days) is not int or not 7 <= minimum_age_days <= 365:
        failure("CLEANUP_INVALID_RETENTION")
    latest_cutoff = time.time_ns() - minimum_age_days * DAY_NS
    cutoff_ns = latest_cutoff if cutoff_ns is None else cutoff_ns
    if type(cutoff_ns) is not int or not 0 < cutoff_ns <= latest_cutoff:
        failure("CLEANUP_INVALID_RETENTION")
    root = storage.root.resolve(strict=True)
    protected = protected_keys(sessions, root)
    root_info = root.stat()
    result = {
        "version": 1,
        "minimum_age_days": minimum_age_days,
        "cutoff_ns": cutoff_ns,
        "storage_identity": [root_info.st_dev, root_info.st_ino],
        "files": [],
        "bytes": 0,
        "skipped_entries": 0,
    }
    attempts = root / "attempts"
    if not attempts.exists():
        return result
    if is_link(attempts.lstat()):
        failure("CLEANUP_UNSAFE_ENTRY")
    deadline, visited = time.monotonic() + 120, 0
    for directory, children, names in os.walk(attempts, followlinks=False):
        visited += len(children)
        if visited > 50_000 or time.monotonic() >= deadline:
            failure("CLEANUP_SCAN_LIMIT")
        base = Path(directory)
        # Reject junctions as well as symlinks; retain unknown folder layouts.
        safe_children = []
        for name in children:
            child = base / name
            relative = child.relative_to(root).as_posix()
            if is_link(child.lstat()) or len(child.relative_to(root).parts) > 16:
                result["skipped_entries"] += 1
            elif base == attempts and not re.fullmatch(r"[a-f0-9]{32}", name):
                result["skipped_entries"] += 1
            elif base.parent == attempts and name != "workspace":
                result["skipped_entries"] += 1
            elif any(
                relative == key or relative.startswith(key.rstrip("/") + "/") for key in protected
            ):
                # Checkpoint directory references protect the entire subtree.
                result["skipped_entries"] += 1
            else:
                safe_children.append(name)
        children[:] = safe_children
        for name in names:
            visited += 1
            if visited > 50_000 or time.monotonic() >= deadline:
                failure("CLEANUP_SCAN_LIMIT")
            path = base / name
            key = path.relative_to(root).as_posix()
            if not KEY.fullmatch(key) or any(
                key == ref or key.startswith(ref.rstrip("/") + "/") for ref in protected
            ):
                continue
            try:
                path, info = safe_path(root, key)
            except DomainError:
                result["skipped_entries"] += 1
                continue
            if info.st_mtime_ns >= cutoff_ns:
                continue
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                while block := stream.read(1024 * 1024):
                    if time.monotonic() >= deadline:
                        failure("CLEANUP_SCAN_LIMIT")
                    digest.update(block)
            final = path.stat()
            if (info.st_size, info.st_mtime_ns, info.st_ino) != (
                final.st_size,
                final.st_mtime_ns,
                final.st_ino,
            ):
                failure("CLEANUP_PLAN_CHANGED")
            result["files"].append(
                {
                    "key": key,
                    "bytes": info.st_size,
                    "mtime_ns": info.st_mtime_ns,
                    "inode": info.st_ino,
                    "sha256": digest.hexdigest(),
                }
            )
            result["bytes"] += info.st_size
    result["files"].sort(key=lambda row: row["key"])
    return result


def apply_plan(storage, sessions, plan, expected_fingerprint, *, writers_paused=False):
    if not writers_paused:
        failure("MAINTENANCE_OFFLINE_REQUIRED")
    if not isinstance(plan, dict) or not isinstance(expected_fingerprint, str):
        failure("CLEANUP_PLAN_CHANGED")
    if not hmac.compare_digest(fingerprint(plan), expected_fingerprint):
        failure("CLEANUP_PLAN_CHANGED")
    current = create_plan(
        storage,
        sessions,
        minimum_age_days=plan.get("minimum_age_days"),
        cutoff_ns=plan.get("cutoff_ns"),
    )
    if not hmac.compare_digest(fingerprint(current), expected_fingerprint):
        failure("CLEANUP_PLAN_CHANGED")
    removed, size = 0, 0
    for item in current["files"]:
        path, info = safe_path(storage.root, item["key"])
        if (info.st_size, info.st_mtime_ns, info.st_ino) != (
            item["bytes"],
            item["mtime_ns"],
            item["inode"],
        ):
            failure("CLEANUP_PLAN_CHANGED")
        path.unlink()  # Exact validated file; never a recursive delete or directory removal.
        removed += 1
        size += item["bytes"]
    return {"removed_files": removed, "removed_bytes": size}
