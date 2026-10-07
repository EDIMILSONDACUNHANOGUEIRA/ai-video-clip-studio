"""Durable, sequential opt-in AI edits after the original clips are committed.

The base generation job and its exports remain intact. Each edit uses the existing
admission/outbox/revision fencing, with one child at a time and bounded indexed scans.
"""

from __future__ import annotations

import re
from copy import deepcopy
from uuid import UUID

from sqlalchemy import select

from backend.core.errors import DomainError
from backend.models import Clip, ClipRevision, JobStep, ProcessingJob, Project, User, utcnow
from backend.schemas.editing import EditingOptions
from backend.services.jobs import IDEMPOTENCY_ROUTE

ACTIVE_AUTO_EDIT_STATES = frozenset({"waiting_generation", "queued", "editing"})
TERMINAL_JOBS = frozenset({"COMPLETED", "FAILED"})


def auto_edit_view(job):
    if job is None or not job.auto_edit_status:
        return None
    data = job.auto_edit_data or {}
    items = [
        {
            "clip_id": item["clip_id"],
            "job_id": item.get("job_id"),
            "status": item["status"],
            **({"error_code": item["error_code"]} if item.get("error_code") else {}),
        }
        for item in data.get("items", [])
    ]
    active = next((item.get("job_id") for item in items if item["status"] == "editing"), None)
    return {
        "version": "auto-edit-workflow-v1",
        "status": job.auto_edit_status,
        "total": len(items),
        "completed": sum(item["status"] == "completed" for item in items),
        "failed": sum(item["status"] == "failed" for item in items),
        "active_job_id": active if job.auto_edit_status in ACTIVE_AUTO_EDIT_STATES else None,
        "items": items,
        **({"wait_code": data["wait_code"]} if data.get("wait_code") else {}),
        **({"error_code": data["error_code"]} if data.get("error_code") else {}),
    }


class AutoEditCoordinator:
    def __init__(self, sessions, jobs, settings):
        self.sessions, self.jobs, self.settings = sessions, jobs, settings

    def _lock(self, session, identifier):
        identity = session.execute(
            select(ProcessingJob.owner_id, ProcessingJob.project_id).where(
                ProcessingJob.id == identifier
            )
        ).first()
        if identity is None:
            return None, None
        # Same lock order as JobService.create, before the parent/clip locks.
        session.scalar(select(User).where(User.id == identity.owner_id).with_for_update())
        project = session.scalar(
            select(Project)
            .where(Project.id == identity.project_id, Project.user_id == identity.owner_id)
            .with_for_update()
        )
        parent = session.scalar(
            select(ProcessingJob).where(ProcessingJob.id == identifier).with_for_update()
        )
        return parent, project

    def _save(self, session, parent, status, data):
        if parent.auto_edit_status == status and parent.auto_edit_data == data:
            return
        parent.auto_edit_status, parent.auto_edit_data = status, data
        parent.updated_at = utcnow()
        self.jobs._event(session, parent, "AUTO_EDIT_UPDATED", {"auto_edit_status": status})

    def _child(self, session, parent, key):
        return session.scalar(
            select(ProcessingJob).where(
                ProcessingJob.owner_id == parent.owner_id,
                ProcessingJob.project_id == parent.project_id,
                ProcessingJob.video_id == parent.video_id,
                ProcessingJob.idempotency_route == IDEMPOTENCY_ROUTE,
                ProcessingJob.idempotency_key == key,
            )
        )

    @staticmethod
    def _code(value, fallback="AUTO_EDIT_FAILED"):
        return (
            value if isinstance(value, str) and re.fullmatch(r"[A-Z_]{1,80}", value) else fallback
        )

    def _prepare(self, identifier):
        with self.sessions.begin() as session:
            parent, project = self._lock(session, identifier)
            if not parent or parent.auto_edit_status not in ACTIVE_AUTO_EDIT_STATES:
                return None
            data = deepcopy(parent.auto_edit_data or {})
            if (
                not project
                or project.config.get("deletion_pending")
                or parent.configuration.get("cancel_requested")
            ):
                self._save(session, parent, "cancelled", data)
                return None
            if parent.status == "FAILED":
                data["error_code"] = self._code(parent.error_code, "GENERATION_FAILED")
                self._save(session, parent, "failed", data)
                return None
            if parent.status != "COMPLETED":
                return None
            if not self.settings.ai_editor_enabled:
                data["error_code"] = "AI_EDITOR_DISABLED"
                self._save(session, parent, "failed", data)
                return None
            options = EditingOptions.model_validate(parent.configuration["auto_edit_options"])
            if "items" not in data:
                clips = list(
                    session.scalars(
                        select(Clip)
                        .where(
                            Clip.job_id == parent.id,
                            Clip.project_id == parent.project_id,
                            Clip.video_id == parent.video_id,
                        )
                        .order_by(Clip.created_at, Clip.id)
                        .limit(11)
                    )
                )
                if len(clips) > 10:
                    data["error_code"] = "AUTO_EDIT_CLIP_LIMIT"
                    self._save(session, parent, "failed", data)
                    return None
                items = []
                for clip in clips:
                    revision = session.scalar(
                        select(ClipRevision).where(
                            ClipRevision.clip_id == clip.id, ClipRevision.revision == 1
                        )
                    )
                    item = {"clip_id": str(clip.id), "expected_revision": 1, "status": "pending"}
                    if revision is None:
                        item.update(status="failed", error_code="REVISION_INVALID")
                    elif clip.current_revision != 1:
                        item.update(status="failed", error_code="REVISION_CONFLICT")
                    elif (
                        not 0
                        < revision.document["end_us"] - revision.document["start_us"]
                        <= 120_000_000
                    ):
                        item.update(status="failed", error_code="AI_INTERVAL_INVALID")
                    else:
                        item["revision_id"] = str(revision.id)
                        item["key"] = f"auto-edit:{parent.id}:{clip.id}:v1"
                    items.append(item)
                data["items"] = items
            for item in data["items"]:
                if item["status"] not in {"pending", "editing"}:
                    continue
                child = self._child(session, parent, item["key"])
                if child is not None:
                    item["job_id"] = str(child.id)
                    if child.configuration.get("auto_edit_parent_id") != str(parent.id):
                        item.update(status="failed", error_code="AUTO_EDIT_CHILD_INVALID")
                        continue
                    if child.status not in TERMINAL_JOBS:
                        item["status"] = "editing"
                        data.pop("wait_code", None)
                        self._save(session, parent, "editing", data)
                        return None
                    if child.error_code == "CANCELLED_BY_USER" or child.configuration.get(
                        "cancel_requested"
                    ):
                        item["status"] = "cancelled"
                        self._save(session, parent, "cancelled", data)
                        return None
                    item["status"] = "completed" if child.status == "COMPLETED" else "failed"
                    if child.status == "FAILED":
                        item["error_code"] = self._code(child.error_code)
                    continue
                # Persist a bounded snapshot of the original revision; no planning in HTTP.
                item["status"] = "pending"
                self._save(session, parent, "queued", data)
                return {
                    "parent_id": parent.id,
                    "project_id": parent.project_id,
                    "video_id": parent.video_id,
                    "owner_id": parent.owner_id,
                    "clip_id": item["clip_id"],
                    "key": item["key"],
                    "configuration": {
                        "pipeline": "render",
                        "clip_id": item["clip_id"],
                        "revision_id": item["revision_id"],
                        "expected_revision": item["expected_revision"],
                        "ai_edit_options": options.model_dump(mode="json"),
                        "auto_edit_parent_id": str(parent.id),
                    },
                }
            completed = sum(item["status"] == "completed" for item in data["items"])
            failed = sum(item["status"] == "failed" for item in data["items"])
            status = "partial" if completed and failed else "failed" if failed else "completed"
            data.pop("wait_code", None)
            self._save(session, parent, status, data)
            return None

    def _admit(self, specification):
        def precondition(session):
            parent = session.scalar(
                select(ProcessingJob)
                .where(ProcessingJob.id == specification["parent_id"])
                .with_for_update()
            )
            if (
                not parent
                or parent.auto_edit_status not in ACTIVE_AUTO_EDIT_STATES
                or parent.status != "COMPLETED"
                or parent.configuration.get("cancel_requested")
                or parent.owner_id != specification["owner_id"]
                or parent.project_id != specification["project_id"]
                or parent.video_id != specification["video_id"]
            ):
                raise DomainError(
                    "AUTO_EDIT_CANCELLED", "A edição automática foi interrompida.", 409
                )
            if not self.settings.ai_editor_enabled:
                raise DomainError("AI_EDITOR_DISABLED", "A edição automática está desativada.", 409)
            data = deepcopy(parent.auto_edit_data)
            item = next((i for i in data["items"] if i.get("key") == specification["key"]), None)
            if not item or item["status"] != "pending":
                raise DomainError(
                    "AUTO_EDIT_STATE_CHANGED", "O fluxo de edição foi atualizado.", 409
                )
            if any(i["status"] == "editing" for i in data["items"]):
                raise DomainError(
                    "AUTO_EDIT_STATE_CHANGED", "Uma edição já está em andamento.", 409
                )
            clip = session.scalar(
                select(Clip)
                .where(
                    Clip.id == UUID(specification["clip_id"]),
                    Clip.project_id == parent.project_id,
                    Clip.video_id == parent.video_id,
                    Clip.job_id == parent.id,
                )
                .with_for_update()
            )
            if not clip or clip.current_revision != item["expected_revision"]:
                raise DomainError(
                    "REVISION_CONFLICT", "O corte foi alterado antes da edição automática.", 409
                )
            revision = session.get(ClipRevision, UUID(item["revision_id"]))
            if (
                not revision
                or revision.clip_id != clip.id
                or revision.revision != item["expected_revision"]
            ):
                raise DomainError(
                    "REVISION_INVALID", "A revisão original não está disponível.", 409
                )
            item["status"] = "editing"
            data.pop("wait_code", None)
            self._save(session, parent, "editing", data)

        child = self.jobs.create(
            specification["project_id"],
            specification["video_id"],
            specification["owner_id"],
            specification["key"],
            configuration=specification["configuration"],
            precondition=precondition,
        )
        with self.sessions.begin() as session:
            parent, _ = self._lock(session, specification["parent_id"])
            if parent:
                data = deepcopy(parent.auto_edit_data or {})
                item = next(
                    (i for i in data.get("items", []) if i.get("key") == specification["key"]), None
                )
                if item and item.get("job_id") != str(child.id):
                    item["job_id"] = str(child.id)
                    self._save(session, parent, parent.auto_edit_status, data)
        return child

    def advance(self, identifier):
        specification = self._prepare(identifier)
        if specification is None:
            return False
        try:
            self._admit(specification)
        except DomainError as error:
            if error.code in {"AUTO_EDIT_STATE_CHANGED", "AUTO_EDIT_CANCELLED"}:
                return False
            with self.sessions.begin() as session:
                parent, project = self._lock(session, identifier)
                if not parent or parent.auto_edit_status not in ACTIVE_AUTO_EDIT_STATES:
                    return False
                data = deepcopy(parent.auto_edit_data)
                if error.code == "JOB_QUOTA_EXCEEDED":
                    data["wait_code"] = "JOB_QUOTA_EXCEEDED"
                    self._save(session, parent, "queued", data)
                    # Rotate bounded scans fairly while another workflow holds the quota.
                    parent.updated_at = utcnow()
                elif error.code == "DELETION_PENDING" or not project:
                    self._save(session, parent, "cancelled", data)
                else:
                    item = next(i for i in data["items"] if i.get("key") == specification["key"])
                    item.update(status="failed", error_code=self._code(error.code))
                    self._save(session, parent, "queued", data)
            return False
        return True

    def cancel(self, identifier, owner, *, cancel_generation=False):
        # Parent terminalization and every child cancellation commit together. Admission
        # locks the same parent, so a crash either rolls everything back or leaves durable
        # cancellation requests that the existing worker fencing/acknowledgements consume.
        with self.sessions.begin() as session:
            parent, _ = self._lock(session, identifier)
            if not parent or parent.owner_id != owner or not parent.auto_edit_status:
                raise DomainError("NOT_FOUND", "Fluxo de edição não encontrado.", 404)
            if parent.auto_edit_status in ACTIVE_AUTO_EDIT_STATES:
                self._save(session, parent, "cancelled", deepcopy(parent.auto_edit_data or {}))
            keys = [
                item["key"]
                for item in (parent.auto_edit_data or {}).get("items", [])
                if item.get("key")
            ]
            children = list(
                session.scalars(
                    select(ProcessingJob)
                    .where(
                        ProcessingJob.owner_id == parent.owner_id,
                        ProcessingJob.project_id == parent.project_id,
                        ProcessingJob.video_id == parent.video_id,
                        ProcessingJob.idempotency_route == IDEMPOTENCY_ROUTE,
                        ProcessingJob.idempotency_key.in_(keys),
                    )
                    .order_by(ProcessingJob.id)
                    .with_for_update()
                )
            )
            children = [
                child
                for child in children
                if child.configuration.get("auto_edit_parent_id") == str(parent.id)
            ]
            requested = (
                int(self.jobs.request_cancel_locked(session, parent)) if cancel_generation else 0
            )
            requested += sum(self.jobs.request_cancel_locked(session, child) for child in children)
            child_ids = [child.id for child in children]
            if cancel_generation:
                child_ids.append(parent.id)
            requires_ack = bool(
                child_ids
                and session.scalar(
                    select(JobStep.id).where(
                        JobStep.job_id.in_(child_ids), JobStep.active_tokens != []
                    )
                )
            )
            return {
                "auto_edit": auto_edit_view(parent),
                "requested": requested,
                "requires_worker_ack": requires_ack,
            }

    def tick(self, limit=20):
        limit = max(1, min(100, int(limit)))
        with self.sessions() as session:
            identifiers = list(
                session.scalars(
                    select(ProcessingJob.id)
                    .where(
                        ProcessingJob.auto_edit_status.in_(ACTIVE_AUTO_EDIT_STATES),
                        ProcessingJob.status.in_(TERMINAL_JOBS),
                    )
                    .order_by(ProcessingJob.updated_at, ProcessingJob.id)
                    .limit(limit)
                )
            )
        admitted = 0
        for identifier in identifiers:
            admitted += int(self.advance(identifier))
        return admitted
