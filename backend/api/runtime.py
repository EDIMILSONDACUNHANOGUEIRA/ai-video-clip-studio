"""Configuration and last completed worker evidence, never an API-side Ollama probe."""

import asyncio
from threading import BoundedSemaphore
from uuid import UUID

from fastapi import Depends, Response
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from backend.api.security import current_user
from backend.models import MediaArtifact, ProcessingJob, Project
from backend.schemas.runtime import CompletedDirectorObservation, DirectorRuntime
from backend.services.ai_runtime import director_configuration, director_observation


def register_runtime_routes(app, sessions):
    # At most one optional diagnostic DB read can outlive the response deadline.
    reading = BoundedSemaphore(1)

    def last_observation(owner):
        if not reading.acquire(blocking=False):
            return "unavailable", None
        try:
            with sessions() as session:
                if session.get_bind().dialect.name == "postgresql":
                    session.execute(text("SET LOCAL statement_timeout = '1500ms'"))
                row = session.execute(
                    select(MediaArtifact.metadata_json, MediaArtifact.created_at)
                    .join(Project, Project.id == MediaArtifact.project_id)
                    .join(ProcessingJob, ProcessingJob.id == MediaArtifact.job_id)
                    .where(
                        Project.user_id == owner,
                        MediaArtifact.kind == "AI_EDIT_PLAN",
                        ProcessingJob.status == "COMPLETED",
                    )
                    .order_by(MediaArtifact.created_at.desc(), MediaArtifact.id.desc())
                    .limit(1)
                ).first()
            if row is None or not isinstance(row.metadata_json, dict):
                return "none", None
            # Older plans remain readable without inventing runtime provenance.
            summary = row.metadata_json.get("director_runtime_summary")
            if not isinstance(summary, dict):
                return "none", None
            validated = director_observation(
                {
                    "director_runtime": summary,
                    "proposal": {"warnings": summary.get("warnings")},
                }
            )
            if validated is None:
                return "none", None
            return "available", CompletedDirectorObservation(
                **validated, observed_at=row.created_at
            )
        except SQLAlchemyError:
            return "unavailable", None
        finally:
            reading.release()

    @app.get("/v1/ai-editor/runtime", response_model=DirectorRuntime)
    async def runtime(response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        result = DirectorRuntime(
            editor_enabled=app.state.settings.ai_editor_enabled,
            director=director_configuration(app.state.settings),
        )
        try:
            async with asyncio.timeout(2.5):
                status, observation = await asyncio.to_thread(last_observation, owner)
        except TimeoutError:
            status, observation = "unavailable", None
        return result.model_copy(
            update={
                "last_observation_status": status,
                "last_completed_edit": observation,
            }
        )
