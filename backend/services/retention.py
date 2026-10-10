"""Opt-in expiration for newly registered objects. Historical objects are never backfilled."""

from __future__ import annotations

import hashlib
import io
import time
import zipfile
from collections import deque
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import select

from backend.core.errors import DomainError
from backend.models import JobStep, MediaArtifact, ProcessingJob, Project, User, Video, utcnow
from backend.models.commercial import RetainedObject
from storage.base import validate_key


def enabled(settings):
    return bool(settings.is_cloud and settings.commercial_enabled and settings.retention_enabled)


def register_new(session, settings, resource, owner_id, *, now=None, new_publication=False):
    if not enabled(settings):
        return None
    # A policy applies only at the original publication boundary, never upon startup/re-read.
    existing = session.scalar(
        select(RetainedObject).where(RetainedObject.storage_key == resource.storage_key)
    )
    if existing:
        return existing
    if isinstance(resource, Video) and not new_publication:
        # Validating/rendering a historic source is not a new upload. Only its first publication
        # boundary explicitly opts in, so enabling this policy never backfills an old library.
        return None
    project = session.get(Project, resource.project_id)
    if project is None or project.user_id != owner_id:
        raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
    if session.get(User, owner_id).role == "admin":
        return None
    if isinstance(resource, Video) and resource.bytes <= 0:
        return None  # a pending link download has not published its source yet
    now = now or utcnow()
    kind = "source" if isinstance(resource, Video) else "edit"
    duration = (
        timedelta(hours=settings.retention_source_hours)
        if kind == "source"
        else timedelta(days=settings.retention_edit_days)
    )
    row = RetainedObject(
        id=uuid4(),
        owner_id=owner_id,
        project_id=resource.project_id,
        resource_id=resource.id,
        kind=kind,
        storage_key=validate_key(resource.storage_key),
        bytes=resource.bytes,
        checksum=resource.checksum,
        mime_type=resource.mime_type,
        created_at=now,
        expires_at=now + duration,
    )
    session.add(row)
    return row


def require_available(session, settings, storage_key, *, now=None):
    if not enabled(settings):
        return
    row = session.scalar(select(RetainedObject).where(RetainedObject.storage_key == storage_key))
    if row and (row.deleted_at or row.expires_at <= (now or utcnow())):
        raise DomainError(
            "MEDIA_EXPIRED",
            "O prazo deste arquivo terminou. Envie a fonte novamente para editar.",
            410,
        )


def _busy(session, row, now):
    if row.lease_until and row.lease_until > now:
        return True
    # Project-wide fencing also protects edited files/preview sources while new revisions are rendering.
    job = session.scalar(
        select(ProcessingJob.id)
        .where(
            ProcessingJob.project_id == row.project_id,
            ProcessingJob.status.not_in(("COMPLETED", "FAILED")),
        )
        .limit(1)
    )
    if job:
        return True
    step = session.scalar(
        select(JobStep.id)
        .join(ProcessingJob, JobStep.job_id == ProcessingJob.id)
        .where(
            ProcessingJob.project_id == row.project_id,
            JobStep.status == "RUNNING",
            JobStep.lease_expires_at > now,
        )
        .limit(1)
    )
    return step is not None


def run_daily(sessions, settings, storage, *, notify=None, now=None, dry_run=True, limit=500):
    """Idempotent retries: an absent object is done; failure preserves a retryable DB row.

    Only exactly recorded, ownership-matching immutable keys are removed. No list/bucket/prefix
    deletion is performed. Dry-run is the default independently of deployment settings.
    """
    result = {"examined": 0, "expired": 0, "deleted": 0, "notified": 0, "busy": 0, "failed": 0}
    if not enabled(settings):
        return result
    now = now or utcnow()
    with sessions() as session:
        candidates = session.execute(
            select(RetainedObject.id, RetainedObject.owner_id, RetainedObject.project_id)
            .where(
                RetainedObject.deleted_at.is_(None),
                RetainedObject.expires_at <= now + timedelta(days=1),
            )
            .order_by(RetainedObject.expires_at)
            .limit(min(limit, 1000))
        ).all()
    for identity, owner_id, project_id in candidates:
        with sessions.begin() as session:
            # Match admission/purge: owner -> project -> retained object. Holding a retained row
            # while waiting for a project that is being deleted would reverse this order.
            user = session.scalar(select(User).where(User.id == owner_id).with_for_update())
            project = session.scalar(
                select(Project).where(Project.id == project_id).with_for_update()
            )
            row = session.scalar(
                select(RetainedObject).where(RetainedObject.id == identity).with_for_update()
            )
            if row is None or row.deleted_at:
                continue
            result["examined"] += 1
            source = session.get(Video if row.kind == "source" else MediaArtifact, row.resource_id)
            # No legacy lookups guessed from a prefix, and no synthetic key can become deletion input.
            if (
                project is None
                or user is None
                or row.owner_id != owner_id
                or row.project_id != project_id
                or project.user_id != row.owner_id
                or source is None
                or source.project_id != row.project_id
                or source.storage_key != row.storage_key
                or source.checksum != row.checksum
                or source.bytes != row.bytes
            ):
                result["failed"] += 1
                continue
            if _busy(session, row, now):
                result["busy"] += 1
                continue
            if row.expires_at > now:
                if (
                    not row.notified_at
                    and notify
                    and not dry_run
                    and user
                    and user.email
                    and not user.disabled
                ):
                    if notify(
                        "retention_notice",
                        user.email,
                        retention_deadline=row.expires_at.isoformat(),
                    ):
                        row.notified_at = now
                        result["notified"] += 1
                continue
            result["expired"] += 1
            if dry_run or not settings.retention_delete_enabled:
                continue
            try:
                validate_key(row.storage_key)
                current = storage.stat(row.storage_key) if storage.exists(row.storage_key) else None
                if current and (current.checksum != row.checksum or current.size != row.bytes):
                    result["failed"] += 1
                    continue
                storage.delete(row.storage_key)
            except (DomainError, OSError):
                result["failed"] += 1
                continue
            row.deleted_at = now
            # Preserve relational metadata and the surviving edits. No cascading project deletion.
            if row.kind == "source":
                source.status, source.error_code = "FAILED", "MEDIA_EXPIRED"
                source.media_metadata = {**source.media_metadata, "retention_expired": True}
            else:
                source.metadata_json = {**source.metadata_json, "retention_expired": True}
            result["deleted"] += 1
    return result


class _StreamingSink(io.RawIOBase):
    def __init__(self):
        self.chunks, self.position = deque(), 0

    def writable(self):
        return True

    def seekable(self):
        return False

    def tell(self):
        return self.position

    def write(self, data):
        data = bytes(data)
        self.position += len(data)
        if data:
            self.chunks.append(data)
        return len(data)

    def drain(self):
        while self.chunks:
            yield self.chunks.popleft()


def stream_bundle(storage, objects, *, max_bytes, timeout_seconds=300):
    """A bounded ZIP64 archive: generated names, no filesystem temp archive or full-video buffering."""
    sink, total, deadline = _StreamingSink(), 0, time.monotonic() + timeout_seconds
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
        for row in objects:
            extension = (
                ".mp4"
                if row.mime_type.startswith("video/")
                else ".json"
                if row.mime_type == "application/json"
                else ".bin"
            )
            name = f"{row.kind}/{UUID(str(row.resource_id)).hex}{extension}"
            digest, count = hashlib.sha256(), 0
            with (
                storage.open(validate_key(row.storage_key)) as source,
                archive.open(name, "w", force_zip64=True) as output,
            ):
                yield from sink.drain()
                while chunk := source.read(65536):
                    total += len(chunk)
                    count += len(chunk)
                    if total > max_bytes or count > row.bytes or time.monotonic() > deadline:
                        raise DomainError(
                            "EXPORT_TOO_LARGE", "O download completo excedeu seus limites.", 413
                        )
                    digest.update(chunk)
                    output.write(chunk)
                    yield from sink.drain()
            if count != row.bytes or digest.hexdigest() != row.checksum:
                raise DomainError(
                    "EXPORT_INVALID_OBJECT", "Um arquivo mudou durante a exportação.", 409
                )
            yield from sink.drain()
    yield from sink.drain()
