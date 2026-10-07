"""Read-only Docker and storage size report.

Never prunes, deletes or stops anything. It reads ``docker system df -v``,
``docker buildx du --verbose`` and, optionally, measures the Docker Desktop VM
with a read-only helper container (``--vm-image``, an image already present,
never pulled). Container log files are attributed to container names because
``docker system df`` does not count them.

Usage:
    python scripts/docker_size_report.py --json report.json --markdown report.md \
        [--vm-image nginx:alpine] [--host-dir models=./models-cache ...]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

UNITS = {"B": 1, "kB": 10**3, "KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12}
SIZE = re.compile(r"^([\d.]+)\s*([kKMGT]?B)$")
# Docker Desktop keeps engine data and the containerd image store in these VM paths.
VM_PATHS = {"docker": "/var/lib/docker", "containerd": "/var/lib/desktop-containerd"}
AREAS = (
    "/vm/docker/containers", "/vm/docker/volumes", "/vm/docker/buildkit",
    "/vm/containerd/daemon/io.containerd.content.v1.content",
    "/vm/containerd/daemon/io.containerd.snapshotter.v1.overlayfs",
)


def parse_size(text: str) -> int:
    match = SIZE.match(text.strip())
    if not match:
        raise ValueError(f"Unrecognized size: {text!r}")
    return int(float(match.group(1)) * UNITS[match.group(2)])


def _section(text: str, title: str) -> list[str]:
    lines, inside = [], False
    for line in text.splitlines():
        if line.startswith(title):
            inside = True
            continue
        if inside and re.match(r"^[A-Z][a-z ]+ (space )?usage", line):
            break
        if inside:
            lines.append(line)
    return [line for line in lines if line.strip()]


def parse_summary(text: str) -> dict:
    """``docker system df`` rows: total size and reclaimable bytes per type."""
    rows = {}
    for line in text.splitlines()[1:]:
        cells = re.split(r"\s{2,}", line.strip())
        if len(cells) >= 5:
            rows[cells[0]] = {"size": parse_size(cells[3]), "reclaimable": parse_size(cells[4].split(" ")[0])}
    return rows


def parse_system_df(text: str) -> dict:
    """Images, volumes and the build cache total from ``docker system df -v``."""
    images = []
    for line in _section(text, "Images space usage")[1:]:
        cells = re.split(r"\s{2,}", line.strip())
        if len(cells) < 8:
            continue
        repository, tag, image_id, _created, size, shared, unique, containers = cells[:8]
        images.append({
            "repository": repository, "tag": tag, "id": image_id, "size": parse_size(size),
            "shared": parse_size(shared), "unique": parse_size(unique), "containers": int(containers),
        })
    volumes = []
    for line in _section(text, "Local Volumes space usage")[1:]:
        cells = line.split()
        if len(cells) == 3 and cells[1].isdigit():
            volumes.append({"name": cells[0], "links": int(cells[1]), "size": parse_size(cells[2])})
    cache = re.search(r"^Build cache usage:\s*(\S+)", text, re.M)
    return {"images": images, "volumes": volumes, "build_cache": parse_size(cache.group(1)) if cache else None}


def parse_buildx_du(text: str) -> list[dict]:
    entries = []
    for block in re.split(r"^ID:", text, flags=re.M)[1:]:
        size = re.search(r"^Size:\s+(\S+)", block, re.M)
        if not size:
            continue
        description = re.search(r"^Description:\s+(.*)$", block, re.M)
        shared = re.search(r"^Shared:\s+(\w+)", block, re.M)
        entries.append({
            "size": parse_size(size.group(1)),
            "description": description.group(1).strip() if description else "",
            "shared": (shared.group(1) == "true") if shared else None,
        })
    return entries


def classify_cache(description: str) -> str:
    rules = (
        ("requirements-vision", "pip: torch CPU / vision"),
        ("requirements-segmentation", "pip: segmentation (SAM2)"),
        ("requirements-editor", "pip: editor extras (OCIO/OTIO)"),
        ("requirements-dev", "pip: test dependencies"),
        ("requirements.lock", "pip: base requirements"),
        ("pnpm", "node: pnpm install/build"),
        ("next build", "node: pnpm install/build"),
        ("apt-get", "apt packages"),
    )
    for needle, group in rules:
        if needle in description:
            return group
    return "copy/base/other"


def group_cache(entries: list[dict]) -> list[dict]:
    groups: dict[str, dict] = {}
    for entry in entries:
        group = groups.setdefault(classify_cache(entry["description"]), {"bytes": 0, "entries": 0})
        group["bytes"] += entry["size"]
        group["entries"] += 1
    return sorted(({"group": k, **v} for k, v in groups.items()), key=lambda row: -row["bytes"])


def duplicate_layers(entries: list[dict], minimum: int = 100 * 10**6) -> list[dict]:
    """Identical build steps cached more than once (each copy occupies disk)."""
    counts: dict[str, dict] = {}
    for entry in entries:
        if entry["size"] < minimum:
            continue
        row = counts.setdefault(entry["description"][:160], {"copies": 0, "bytes": 0})
        row["copies"] += 1
        row["bytes"] += entry["size"]
    return sorted(({"step": k, **v} for k, v in counts.items() if v["copies"] > 1), key=lambda r: -r["bytes"])


def parse_du(text: str) -> dict[str, int]:
    """``du -sk`` lines (KiB) to bytes keyed by path."""
    result = {}
    for line in text.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[0].isdigit():
            result[parts[1].strip()] = int(parts[0]) * 1024
    return result


def directory_size(path: Path, limit: int = 2_000_000) -> dict:
    total, files, complete = 0, 0, True
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        complete = False
                    if files >= limit:
                        return {"bytes": total, "files": files, "complete": False}
        except OSError:
            complete = False
    return {"bytes": total, "files": files, "complete": complete}


def human(value: int | None) -> str:
    if value is None:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(value) < 1000 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{value} B"
        value /= 1000
    return str(value)


def _docker(docker: str, *args: str, timeout: int = 600) -> str:
    result = subprocess.run([docker, *args], capture_output=True, timeout=timeout, check=True)
    return result.stdout.decode("utf-8", errors="replace")


def vm_breakdown(docker: str, image: str) -> dict:
    """Read-only ``du`` inside the Docker Desktop VM through an existing helper image."""
    mounts = []
    for name, path in VM_PATHS.items():
        mounts += ["-v", f"{path}:/vm/{name}:ro"]
    # One du per area: a single du over several paths deduplicates shared inodes, and
    # /var/lib/docker/rootfs only holds merged mount views of running containers.
    areas = " ".join(AREAS)
    script = (f"df -k /vm/docker | tail -1; for d in {areas}; do du -sk $d 2>/dev/null; done; "
              "du -sk /vm/docker/containers/* 2>/dev/null")
    output = _docker(docker, "run", "--rm", "--pull", "never", "--network", "none", *mounts, image,
                     "sh", "-c", script, timeout=1800)
    lines = output.splitlines()
    filesystem = lines[0].split() if lines else []
    sizes = parse_du("\n".join(lines[1:]))
    containers = {k.rsplit("/", 1)[-1]: v for k, v in sizes.items() if "/vm/docker/containers/" in k}
    names = {}
    if containers:
        listing = _docker(docker, "ps", "-a", "--no-trunc", "--format", "{{.ID}}\t{{.Names}}\t{{.Status}}")
        for row in listing.splitlines():
            cid, name, status = (row.split("\t") + ["", ""])[:3]
            names[cid] = {"name": name, "status": status}
    largest = sorted(containers.items(), key=lambda item: -item[1])[:10]
    return {
        "filesystem_used_bytes": int(filesystem[2]) * 1024 if len(filesystem) > 3 else None,
        "areas": {k.replace("/vm/", ""): v for k, v in sizes.items() if k in AREAS},
        "largest_container_dirs": [{"id": cid[:12], **names.get(cid, {}), "bytes": size} for cid, size in largest],
    }


def render_markdown(report: dict) -> str:
    df, summary = report["system_df"], report["summary"]
    lines = [f"# Docker size report ({report['created_at']})", "", "Read-only measurement; nothing was removed.", ""]
    lines += ["| Type (docker system df) | Size | Reclaimable |", "| --- | --- | --- |"]
    for kind, row in summary.items():
        lines.append(f"| {kind} | {human(row['size'])} | {human(row['reclaimable'])} |")
    lines.append("")
    lines.append("`docker system df` does not count container log files; see the VM section.")
    lines += ["", "| Area | Size |", "| --- | --- |",
              f"| Volumes | {human(sum(v['size'] for v in df['volumes']))} |",
              f"| Build cache | {human(df['build_cache'])} |"]
    if report.get("vm"):
        lines.append(f"| VM filesystem used | {human(report['vm']['filesystem_used_bytes'])} |")
    lines += ["", "## Largest images (unique size)", "", "| Image | Size | Unique | Containers |", "| --- | --- | --- | --- |"]
    for image in sorted(df["images"], key=lambda i: -i["unique"])[:15]:
        lines.append(f"| {image['repository']}:{image['tag']} | {human(image['size'])} | {human(image['unique'])} | {image['containers']} |")
    lines += ["", "## Build cache by step type", "", "| Group | Entries | Size |", "| --- | --- | --- |"]
    for row in report["cache_groups"]:
        lines.append(f"| {row['group']} | {row['entries']} | {human(row['bytes'])} |")
    if report["duplicate_layers"]:
        lines += ["", "## Repeated cached steps", "", "| Copies | Size | Step |", "| --- | --- | --- |"]
        for row in report["duplicate_layers"][:10]:
            lines.append(f"| {row['copies']} | {human(row['bytes'])} | `{row['step'][:90]}` |")
    if report.get("vm"):
        lines += ["", "## Docker Desktop VM areas", "", "| Area | Size |", "| --- | --- |"]
        for area, size in sorted(report["vm"]["areas"].items(), key=lambda a: -a[1]):
            lines.append(f"| {area} | {human(size)} |")
        lines += ["", "## Largest container directories (logs)", "", "| Container | Status | Size |", "| --- | --- | --- |"]
        for row in report["vm"]["largest_container_dirs"]:
            lines.append(f"| {row.get('name', row['id'])} | {row.get('status', '')} | {human(row['bytes'])} |")
    if report.get("host"):
        lines += ["", "## Host directories", "", "| Name | Size | Files | Complete |", "| --- | --- | --- | --- |"]
        for name, row in report["host"].items():
            lines.append(f"| {name} | {human(row['bytes'])} | {row['files']} | {row['complete']} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--docker", default=os.environ.get("DOCKER") or shutil.which("docker") or "docker")
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--vm-image", help="Existing local image used read-only to measure the Docker Desktop VM")
    parser.add_argument("--host-dir", action="append", default=[], metavar="NAME=PATH")
    args = parser.parse_args(argv)
    for target in filter(None, (args.json, args.markdown)):
        if target.exists():
            parser.error(f"{target} already exists; reports are never overwritten")
    df_text = _docker(args.docker, "system", "df", "-v")
    entries = parse_buildx_du(_docker(args.docker, "buildx", "du", "--verbose"))
    report = {
        "version": "docker-size-report-v1",
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "read_only": True,
        "summary": parse_summary(_docker(args.docker, "system", "df")),
        "system_df": parse_system_df(df_text),
        "cache_groups": group_cache(entries),
        "duplicate_layers": duplicate_layers(entries),
        "vm": vm_breakdown(args.docker, args.vm_image) if args.vm_image else None,
        "host": {},
    }
    for item in args.host_dir:
        name, _, path = item.partition("=")
        report["host"][name] = directory_size(Path(path))
    with args.json.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    if args.markdown:
        with args.markdown.open("x", encoding="utf-8") as stream:
            stream.write(render_markdown(report))
    print(json.dumps({"json": str(args.json), "markdown": str(args.markdown) if args.markdown else None}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
