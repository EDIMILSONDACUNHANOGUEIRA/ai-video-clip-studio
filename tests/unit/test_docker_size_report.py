"""Read-only Docker size report: parsing of real ``docker`` output shapes, no Docker calls."""

import json

import pytest

from scripts import docker_size_report as report

SUMMARY = """TYPE            TOTAL     ACTIVE    SIZE      RECLAIMABLE
Images          68        25        39.35GB   12.62GB (32%)
Containers      138       9         1.823MB   1.626MB (89%)
Local Volumes   20        20        9.191GB   0B (0%)
Build Cache     303       0         52.99GB   16.33GB
"""

SYSTEM_DF = """Images space usage:

REPOSITORY                     TAG            IMAGE ID       CREATED       SIZE      SHARED SIZE   UNIQUE SIZE   CONTAINERS
studio-professional-worker     20261005-a     1a0eaee50c70   1 hour ago    3.5GB     3.288GB       215.9MB       4
redis                          7.2.16-alpine  29e8589c3f9b   2 weeks ago   56.9MB    32B           56.89MB       5

Containers space usage:

CONTAINER ID   IMAGE     COMMAND   LOCAL VOLUMES   SIZE      CREATED   STATUS    NAMES

Local Volumes space usage:

VOLUME NAME                                     LINKS     SIZE
ai-video-clip-studio-phase8-final_studio_media  19        3.512GB
ai-video-clip-studio-phase8-final_studio_redis  1         2.098MB

Build cache usage: 52.99GB

CACHE ID       CACHE TYPE     SIZE      CREATED       LAST USED     USAGE     SHARED
"""

BUILDX = """ID:		aaa
Created at:	2026-10-06 03:36:34 +0000 UTC
Mutable:	false
Reclaimable:	true
Shared:		true
Size:		0.99GB
Description:	mount / from exec /bin/sh -c python -m pip install --require-hashes -r requirements.lock
Usage count:	1

ID:		bbb
Shared:		true
Size:		0.99GB
Description:	mount / from exec /bin/sh -c python -m pip install --require-hashes -r requirements.lock

ID:		ccc
Shared:		false
Size:		1.438GB
Description:	mount / from exec /bin/sh -c if [ "$STUDIO_INSTALL_VISION_DEPS" = "true" ]; then apt-get update && python -m pip install -r requirements-vision.lock
"""


@pytest.mark.parametrize(("text", "expected"), [
    ("39.35GB", 39_350_000_000), ("215.9MB", 215_900_000), ("3.142kB", 3_142), ("927B", 927), ("0B", 0),
])
def test_sizes_use_docker_decimal_units(text, expected):
    assert report.parse_size(text) == expected


def test_unknown_size_is_rejected():
    with pytest.raises(ValueError):
        report.parse_size("lots")


def test_summary_rows_keep_size_and_reclaimable():
    rows = report.parse_summary(SUMMARY)
    assert rows["Images"] == {"size": 39_350_000_000, "reclaimable": 12_620_000_000}
    assert rows["Build Cache"]["size"] == 52_990_000_000
    assert rows["Local Volumes"]["reclaimable"] == 0


def test_system_df_images_volumes_and_cache():
    parsed = report.parse_system_df(SYSTEM_DF)
    assert [i["repository"] for i in parsed["images"]] == ["studio-professional-worker", "redis"]
    assert parsed["images"][0]["unique"] == 215_900_000 and parsed["images"][0]["containers"] == 4
    assert parsed["volumes"][0] == {"name": "ai-video-clip-studio-phase8-final_studio_media", "links": 19, "size": 3_512_000_000}
    assert parsed["build_cache"] == 52_990_000_000


def test_build_cache_groups_and_repeated_steps():
    entries = report.parse_buildx_du(BUILDX)
    assert len(entries) == 3 and entries[2]["shared"] is False
    groups = {row["group"]: row for row in report.group_cache(entries)}
    assert groups["pip: base requirements"] == {"group": "pip: base requirements", "bytes": 1_980_000_000, "entries": 2}
    assert "pip: torch CPU / vision" in groups
    repeated = report.duplicate_layers(entries)
    assert repeated[0]["copies"] == 2 and "requirements.lock" in repeated[0]["step"]


def test_du_lines_become_bytes():
    assert report.parse_du("12\t/vm/docker/volumes\nnoise\n4\t/vm/docker/tmp") == {"/vm/docker/volumes": 12 * 1024, "/vm/docker/tmp": 4096}


def test_directory_size_counts_files_without_following_links(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.bin").write_bytes(b"1" * 10)
    (tmp_path / "y.bin").write_bytes(b"2" * 5)
    assert report.directory_size(tmp_path) == {"bytes": 15, "files": 2, "complete": True}


def test_markdown_states_read_only_and_log_blind_spot():
    data = {"created_at": "now", "summary": report.parse_summary(SUMMARY), "system_df": report.parse_system_df(SYSTEM_DF),
            "cache_groups": report.group_cache(report.parse_buildx_du(BUILDX)),
            "duplicate_layers": report.duplicate_layers(report.parse_buildx_du(BUILDX)),
            "vm": {"filesystem_used_bytes": 138 * 10**9, "areas": {"docker/containers": 46 * 10**9},
                   "largest_container_dirs": [{"id": "7f7c0161b7c6", "name": "x-backup-1", "status": "Exited", "bytes": 18 * 10**9}]},
            "host": {"models": {"bytes": 2_500_000_000, "files": 10, "complete": True}}}
    text = report.render_markdown(data)
    assert "nothing was removed" in text and "does not count container log files" in text
    assert "x-backup-1" in text and "39.4 GB" in text


def test_reports_are_never_overwritten(tmp_path, monkeypatch):
    target = tmp_path / "report.json"
    target.write_text(json.dumps({}), encoding="utf-8")
    monkeypatch.setattr(report, "_docker", lambda *args, **kwargs: pytest.fail("Docker must not be called"))
    with pytest.raises(SystemExit):
        report.main(["--json", str(target)])
