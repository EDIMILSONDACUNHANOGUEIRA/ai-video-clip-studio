"""Authenticated ownership-scoped accounting and bounded filesystem totals."""

import stat
from uuid import UUID

from fastapi import Depends
from sqlalchemy import func, select

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import MediaArtifact, MusicAsset, ProcessingJob, Project, Video
from backend.schemas.editing import StrictModel
from backend.services.caches import cache_files, cache_usage
from backend.services.deletion import fingerprint
from backend.services.storage_categories import category, summarize
from storage.inventory import is_link, local_inventory
from storage.local import LocalStorageProvider


class CacheCleanup(StrictModel):
    confirmed: bool = False
    token: str = ""


def _iso(value):
    return value.isoformat() if value else None


def register_storage_routes(app, sessions, storage):
    @app.get("/v1/storage/usage")
    def usage(owner: UUID = Depends(current_user)):
        with sessions() as session:
            projects = session.execute(
                select(Project.id, Project.title, Project.created_at)
                .where(Project.user_id == owner)
                .order_by(Project.created_at)
            ).all()
            rows = {
                p.id: {
                    "id": str(p.id),
                    "title": p.title,
                    "sources_bytes": 0,
                    "music_bytes": 0,
                    "artifacts_bytes": 0,
                    "objects": 0,
                    "created_at": _iso(p.created_at),
                    "last_activity_at": _iso(p.created_at),
                    "_categories": {},
                }
                for p in projects
            }
            for model, field, group in (
                (Video, "sources_bytes", "videos"),
                (MusicAsset, "music_bytes", "music"),
            ):
                query = (
                    select(model.project_id, func.count(), func.coalesce(func.sum(model.bytes), 0))
                    .join(Project, model.project_id == Project.id)
                    .where(Project.user_id == owner)
                    .group_by(model.project_id)
                )
                for project_id, count, size in session.execute(query):
                    rows[project_id][field] = size
                    rows[project_id]["objects"] += count
                    rows[project_id]["_categories"][group] = size
            artifacts = (
                select(
                    MediaArtifact.project_id, MediaArtifact.kind, MediaArtifact.mime_type,
                    func.count(), func.coalesce(func.sum(MediaArtifact.bytes), 0),
                    func.max(MediaArtifact.created_at),
                )
                .join(Project, MediaArtifact.project_id == Project.id)
                .where(Project.user_id == owner)
                .group_by(MediaArtifact.project_id, MediaArtifact.kind, MediaArtifact.mime_type)
            )
            for project_id, kind, mime, count, size, latest in session.execute(artifacts):
                row = rows[project_id]
                row["artifacts_bytes"] += size
                row["objects"] += count
                group = category(kind, mime)
                row["_categories"][group] = row["_categories"].get(group, 0) + size
                if latest and _iso(latest) > (row["last_activity_at"] or ""):
                    row["last_activity_at"] = _iso(latest)
            # Only this owner's work: another account's jobs are neither shown nor blocking.
            active = session.scalar(
                select(func.count())
                .select_from(ProcessingJob)
                .where(ProcessingJob.owner_id == owner, ProcessingJob.status.not_in(("COMPLETED", "FAILED")))
            )
        totals = {}
        for row in rows.values():
            row["bytes"] = row["sources_bytes"] + row["music_bytes"] + row["artifacts_bytes"]
            groups = row.pop("_categories")
            row["categories"] = summarize(groups)
            for name, size in groups.items():
                totals[name] = totals.get(name, 0) + size
        local = isinstance(storage, LocalStorageProvider)
        physical = local_inventory(storage.root) if local else None
        caches = cache_usage(storage) if local else None
        if physical:
            totals["temporaries"] = physical["temporary_bytes"]
        if caches:
            totals["caches"] = caches["semantic_bytes"]
        return {
            "projects": list(rows.values()),
            "registered_bytes": sum(row["bytes"] for row in rows.values()),
            "local": physical,
            "caches": caches,
            "categories": summarize(totals),
            "has_active_jobs": bool(active),
            "cleanup": {"minimum_age_days": 7, "offline_confirmation_required": True},
            "cache_cleanup": {"confirmation_required": True, "regenerable": True},
        }

    def cache_plan(session, owner):
        if not isinstance(storage, LocalStorageProvider):
            raise DomainError("CACHE_STORAGE_UNSUPPORTED", "Limpeza indisponível neste armazenamento.", 409)
        everyone = {str(i) for i in session.scalars(select(Project.id))}
        mine = {str(i) for i in session.scalars(select(Project.id).where(Project.user_id == owner))}
        files, complete = cache_files(storage)
        # The owner's projects, plus caches of projects that no longer exist.
        selected = [f for f in files if f["project_id"] in mine or f["project_id"] not in everyone]
        identity = [[f["key"], f["bytes"], f["mtime"], f["inode"], f["device"]] for f in selected]
        return selected, complete, fingerprint(identity)

    @app.post("/v1/storage/cache-cleanup/preview")
    def cache_cleanup_preview(owner: UUID = Depends(current_user)):
        with sessions() as session:
            files, complete, token = cache_plan(session, owner)
        return {
            "files": len(files),
            "bytes": sum(f["bytes"] for f in files),
            "complete": complete,
            "token": token,
            "category": "caches",
            "notes": ["O cache semântico é recriado automaticamente quando necessário."],
        }

    @app.post("/v1/storage/cache-cleanup")
    def cache_cleanup(body: CacheCleanup, owner: UUID = Depends(current_user)):
        if not body.confirmed:
            raise DomainError("CONFIRMATION_REQUIRED", "Confirme a limpeza após conferir a prévia.", 422)
        with sessions() as session:
            busy = session.scalar(
                select(func.count())
                .select_from(ProcessingJob)
                .join(Project, ProcessingJob.project_id == Project.id)
                .where(Project.user_id == owner, ProcessingJob.status.not_in(("COMPLETED", "FAILED")))
            )
            if busy:
                raise DomainError(
                    "CACHE_CLEANUP_BUSY", "Aguarde o processamento ativo terminar antes da limpeza.", 409
                )
            files, _, token = cache_plan(session, owner)
        if token != body.token:
            raise DomainError("CACHE_PLAN_CHANGED", "O cache mudou. Gere uma nova prévia.", 409)
        removed, size = 0, 0
        for item in files:
            path = storage.resolve(item["key"])
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if (
                is_link(info)
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or (info.st_size, info.st_mtime_ns, info.st_ino, info.st_dev)
                != (item["bytes"], item["mtime"], item["inode"], item["device"])
            ):
                raise DomainError("CACHE_PLAN_CHANGED", "O cache mudou. Gere uma nova prévia.", 409)
            path.unlink()  # Exact validated cache file; never a directory or recursive delete.
            removed += 1
            size += item["bytes"]
        return {"removed_files": removed, "removed_bytes": size}
