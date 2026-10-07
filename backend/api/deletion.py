"""Authenticated deletion previews and explicit confirmation; no frontend paths."""

from typing import Annotated
from uuid import UUID

from fastapi import Depends
from pydantic import Field, field_validator

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.schemas.editing import StrictModel
from backend.services.deletion import DeletionService

# JSON carries UUIDs as strings; the strict base model would refuse them.
Identifier = Annotated[UUID, Field(strict=False)]


class DeleteConfirmation(StrictModel):
    confirmed: bool = False


class BatchPreview(StrictModel):
    project_ids: list[Identifier] = Field(min_length=1, max_length=20)

    @field_validator("project_ids")
    @classmethod
    def unique(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("Repeated identifiers")
        return values


class BatchExecute(StrictModel):
    operation_ids: list[Identifier] = Field(min_length=1, max_length=20)
    confirmed: bool = False

    @field_validator("operation_ids")
    @classmethod
    def unique(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("Repeated identifiers")
        return values


def _outcome(call):
    try:
        return {"ok": True, "result": call()}
    except DomainError as error:
        return {"ok": False, "error": {"code": error.code, "message": error.message}}


def register_deletion_routes(app, sessions, storage, jobs):
    service = DeletionService(sessions, storage, jobs)

    @app.post("/v1/projects/{project_id}/deletion-preview")
    def preview_project(project_id: UUID, owner: UUID = Depends(current_user)):
        return service.preview(owner, project_id, "project")

    @app.post("/v1/videos/{video_id}/deletion-preview")
    def preview_video(video_id: UUID, owner: UUID = Depends(current_user)):
        return service.preview(owner, video_id, "video")

    @app.post("/v1/deletions/{operation_id}/cancel-jobs")
    def cancel(operation_id: UUID, body: DeleteConfirmation, owner: UUID = Depends(current_user)):
        if not body.confirmed:
            raise DomainError("CONFIRMATION_REQUIRED", "Confirme o cancelamento dos jobs.", 422)
        return service.cancel_jobs(owner, operation_id)

    @app.post("/v1/deletions/{operation_id}/execute")
    def execute(operation_id: UUID, body: DeleteConfirmation, owner: UUID = Depends(current_user)):
        if not body.confirmed:
            raise DomainError(
                "CONFIRMATION_REQUIRED", "Confirme a exclusão após conferir a prévia.", 422
            )
        return service.execute(owner, operation_id)

    # Several projects: one independent preview/operation per project, so a
    # blocked project never stops (or partially deletes) the others.
    @app.post("/v1/deletions/batch-preview")
    def batch_preview(body: BatchPreview, owner: UUID = Depends(current_user)):
        items = [
            {"project_id": str(identifier),
             **_outcome(lambda i=identifier: service.preview(owner, i, "project"))}
            for identifier in body.project_ids
        ]
        ready = [i["result"] for i in items if i["ok"]]
        return {
            "items": items,
            "bytes": sum(r["bytes"] for r in ready),
            "files": sum(r["files"] for r in ready),
            "blocked": sum(not i["ok"] or bool(i["result"]["active_jobs"]) for i in items),
        }

    @app.post("/v1/deletions/batch-execute")
    def batch_execute(body: BatchExecute, owner: UUID = Depends(current_user)):
        if not body.confirmed:
            raise DomainError(
                "CONFIRMATION_REQUIRED", "Confirme a exclusão após conferir a prévia.", 422
            )
        items = [
            {"operation_id": str(identifier),
             **_outcome(lambda i=identifier: service.execute(owner, i))}
            for identifier in body.operation_ids
        ]
        return {"items": items, "deleted": sum(i["ok"] for i in items)}
