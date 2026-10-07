"""Authenticated workflow control; accepts identifiers, never commands or paths."""

from uuid import UUID

from fastapi import Depends

from backend.api.security import current_user


def register_auto_edit_routes(app, coordinator):
    @app.post("/v1/jobs/{job_id}/auto-edit/cancel")
    def cancel(job_id: UUID, owner: UUID = Depends(current_user)):
        return coordinator.cancel(job_id, owner)
