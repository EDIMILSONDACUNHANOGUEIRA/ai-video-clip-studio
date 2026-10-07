"""Move existing objects to the per-user key layout (docs/CLOUD_MODE.md) without deleting anything.

Dry run by default: lists the videos, music and artifacts whose keys are still "flat".
``--apply``: copies each object to ``users/{user}/projects/{project}/<old key>``, checks size and
SHA-256 against its row, then points that row at the new key in its own transaction (only if the
row still has the old key). The old objects stay where they are, so anything that still mentions
them keeps working; removing them is a separate, explicit maintenance decision.
"""

from __future__ import annotations

import argparse
import json

from sqlalchemy import select, update

from backend.models import MediaArtifact, MusicAsset, Project, Video
from storage.keys import object_key, split_owner

MODELS = (Video, MusicAsset, MediaArtifact)
LOCAL_ONLY = ("sc/", "attempts/")
EMPTY = "0" * 64


def plan(session) -> list[dict]:
    rows = []
    for model in MODELS:
        query = (select(model.id, model.storage_key, model.checksum, model.bytes, model.project_id, Project.user_id)
                 .join(Project, model.project_id == Project.id).order_by(model.id))
        for identifier, key, checksum, size, project_id, user_id in session.execute(query):
            if split_owner(key)[0] is not None or key.startswith(LOCAL_ONLY):
                continue
            rows.append({"table": model.__tablename__, "id": identifier, "key": key, "checksum": checksum,
                         "bytes": size, "target": object_key("user", key, user_id=user_id, project_id=project_id),
                         "skip": "incomplete_upload" if checksum == EMPTY or not size else None})
    return rows


def migrate(row: dict, storage, sessions) -> str:
    """``moved`` / ``already_there`` / a skip or failure code; never deletes."""
    if row["skip"]:
        return row["skip"]
    model = next(model for model in MODELS if model.__tablename__ == row["table"])
    if storage.size(row["target"]) is None:  # a cheap existence check (HEAD on S3)
        with storage.open(row["key"]) as source:
            stored = storage.put(row["target"], source, row["bytes"])
        if stored.size != row["bytes"] or stored.checksum != row["checksum"]:
            return "copy_mismatch"  # the new object is left for inspection; the row is unchanged
    else:  # left by an interrupted run: reuse it only when it is exactly the same object
        existing = storage.stat(row["target"])
        if existing.size != row["bytes"] or existing.checksum != row["checksum"]:
            return "target_differs"
    with sessions.begin() as session:
        changed = session.execute(update(model).where(model.id == row["id"], model.storage_key == row["key"])
                                  .values(storage_key=row["target"])).rowcount
    return "moved" if changed == 1 else "row_changed"


def main(argv=None, *, settings=None, sessions=None, storage=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="Copy, verify and repoint the rows.")
    arguments = parser.parse_args(argv)
    if sessions is None:
        from backend.core.database import make_engine, make_session_factory
        from backend.core.settings import Settings
        from storage import create_storage

        settings = settings or Settings()
        sessions = make_session_factory(make_engine(settings.database_url.get_secret_value()), settings=settings)
        storage = storage or create_storage(settings)
    with sessions() as session:
        rows = plan(session)
    report = {"objects": len(rows), "bytes": sum(row["bytes"] or 0 for row in rows),
              "tables": {model.__tablename__: sum(row["table"] == model.__tablename__ for row in rows) for model in MODELS},
              "applied": arguments.apply, "results": {}}
    if arguments.apply:
        for row in rows:
            result = migrate(row, storage, sessions)
            report["results"][result] = report["results"].get(result, 0) + 1
    print(json.dumps(report, indent=2))
    failures = {key: value for key, value in report["results"].items() if key not in {"moved", "already_there", "incomplete_upload"}}
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
