"""Bounded, read-only local inventory; never follows links or returns filenames."""

import os
import shutil
import stat
import time
from pathlib import Path


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def local_inventory(root: Path, *, max_entries=50_000, max_seconds=2.0):
    result = {
        "bytes": 0,
        "files": 0,
        "temporary_bytes": 0,
        "temporary_files": 0,
        "complete": True,
        "skipped_entries": 0,
        "disk_free_bytes": None,
        "disk_total_bytes": None,
    }
    if is_link(root.lstat()) or not root.is_dir():
        raise OSError("Unsafe storage root")
    usage = shutil.disk_usage(root)
    result.update(disk_free_bytes=usage.free, disk_total_bytes=usage.total)
    deadline, visited = time.monotonic() + max_seconds, 0
    pending = [(root, False, 0)]
    while pending:
        path, temporary, depth = pending.pop()
        try:
            if is_link(path.lstat()) or not path.resolve().is_relative_to(root):
                result["complete"] = False
                result["skipped_entries"] += 1
                continue
            with os.scandir(path) as entries:
                for entry in entries:
                    if visited >= max_entries or time.monotonic() >= deadline:
                        result["complete"] = False
                        return result
                    visited += 1
                    info = entry.stat(follow_symlinks=False)
                    if is_link(info):
                        result["skipped_entries"] += 1
                        result["complete"] = False
                    elif stat.S_ISDIR(info.st_mode):
                        if depth >= 16:
                            result["complete"] = False
                            result["skipped_entries"] += 1
                        else:
                            pending.append(
                                (
                                    Path(entry.path),
                                    temporary or (depth == 0 and entry.name == "attempts"),
                                    depth + 1,
                                )
                            )
                    elif stat.S_ISREG(info.st_mode):
                        result["bytes"] += info.st_size
                        result["files"] += 1
                        if temporary:
                            result["temporary_bytes"] += info.st_size
                            result["temporary_files"] += 1
                    else:
                        result["complete"] = False
                        result["skipped_entries"] += 1
        except OSError:
            result["complete"] = False
            result["skipped_entries"] += 1
    return result
