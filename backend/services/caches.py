"""Semantic embedding cache (``sc/*.json``): regenerable files owned by one project.

File names are hashes, so ownership is read from the validated envelope that
``workers.semantic.indexer.EmbeddingCache`` writes. Scans are bounded; an
incomplete scan never attributes or removes anything.
"""

import json
import re
import stat
import time

from storage.inventory import is_link

DIRECTORY = "sc"
NAME = re.compile(r"[A-Za-z0-9_-]{43}\.json")
MAX_CACHE_BYTES = 96 * 1024  # Same bound as the indexer's cache reader.
UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _entries(storage, deadline, limit):
    """``(entries, complete)``; unknown names, links and folders are left alone."""
    root = storage.root / DIRECTORY
    try:
        if is_link(root.lstat()) or not root.is_dir():
            return [], True
    except FileNotFoundError:
        return [], True
    entries = []
    for entry in sorted(root.iterdir()):
        if len(entries) >= limit or time.monotonic() > deadline:
            return entries, False
        info = entry.lstat()
        if not is_link(info) and stat.S_ISREG(info.st_mode) and NAME.fullmatch(entry.name):
            entries.append((entry, info))
    return entries, True


def cache_usage(storage, *, max_seconds=2.0, limit=50_000) -> dict:
    """Total size without reading contents (the storage panel's quick view)."""
    entries, complete = _entries(storage, time.monotonic() + max_seconds, limit)
    return {"semantic_bytes": sum(i.st_size for _, i in entries), "semantic_files": len(entries),
            "complete": complete}


def cache_files(storage, project_ids=None, *, max_seconds=10.0, limit=20_000):
    """``(files, complete)`` for cache entries owned by ``project_ids``.

    ``project_ids`` is a set of UUID strings; ``None`` returns every readable
    entry with its owner. Unreadable or foreign-format files are never listed.
    """
    deadline = time.monotonic() + max_seconds
    entries, complete = _entries(storage, deadline, limit)
    files = []
    for path, info in entries:
        if time.monotonic() > deadline:
            return files, False
        if not 1 <= info.st_size <= MAX_CACHE_BYTES or info.st_nlink != 1:
            continue
        try:
            with path.open("rb") as stream:
                document = json.loads(stream.read(MAX_CACHE_BYTES + 1))
            owner = document.get("project_id") if isinstance(document, dict) else None
        except (OSError, ValueError):
            continue
        if not isinstance(owner, str) or not UUID_TEXT.fullmatch(owner):
            continue
        if project_ids is not None and owner not in project_ids:
            continue
        files.append({
            "key": f"{DIRECTORY}/{path.name}", "bytes": info.st_size, "mtime": info.st_mtime_ns,
            "inode": info.st_ino, "device": info.st_dev, "sha256": None,
            "kind": "semantic_cache", "category": "caches", "project_id": owner,
        })
    return files, complete
