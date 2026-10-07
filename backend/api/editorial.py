from uuid import UUID

from fastapi import Depends, Header
from sqlalchemy import select

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import Clip, ClipCandidate, MediaArtifact, Project, Transcript
from backend.schemas.api import RevisionDocument
from backend.schemas.editing import AIEditRequest
from backend.services.editorial import clip_document, owned_clip, save_revision, transcript_document


def register_editorial_routes(app, sessions, jobs):
    @app.get("/v1/jobs/{job_id}/transcript")
    def get_transcript(job_id: UUID, owner: UUID = Depends(current_user)):
        jobs.get(job_id, owner)
        with sessions() as session:
            row = session.scalar(select(Transcript).where(Transcript.job_id == job_id))
            if row is None:
                raise DomainError("NOT_FOUND", "Transcrição ainda não disponível.", 404)
            return transcript_document(session, row)

    @app.get("/v1/projects/{project_id}/clips")
    def clips(project_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            project = session.scalar(
                select(Project).where(Project.id == project_id, Project.user_id == owner)
            )
            if project is None:
                raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
            return [
                clip_document(session, c)
                for c in session.scalars(
                    select(Clip)
                    .where(Clip.project_id == project_id)
                    .order_by(Clip.created_at)
                    .limit(100)
                )
            ]

    @app.get("/v1/jobs/{job_id}/candidates")
    def candidates(job_id: UUID, owner: UUID = Depends(current_user)):
        jobs.get(job_id, owner)
        with sessions() as session:
            return [
                {
                    "id": str(c.id),
                    "start_us": c.start_us,
                    "end_us": c.end_us,
                    "score": c.score,
                    "coverage": c.coverage,
                    **c.explanation,
                }
                for c in session.scalars(
                    select(ClipCandidate).where(ClipCandidate.job_id == job_id).limit(1000)
                )
            ]

    @app.get("/v1/clips/{clip_id}")
    def clip(clip_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            return clip_document(session, owned_clip(session, clip_id, owner))

    @app.get("/v1/clips/{clip_id}/revisions/{revision}")
    def revision(clip_id: UUID, revision: int, owner: UUID = Depends(current_user)):
        with sessions() as session:
            return clip_document(session, owned_clip(session, clip_id, owner), revision)

    @app.patch("/v1/clips/{clip_id}")
    def edit(clip_id: UUID, body: RevisionDocument, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            return save_revision(session, owned_clip(session, clip_id, owner, True), body)

    @app.post("/v1/clips/{clip_id}/renders", status_code=202)
    def render(
        clip_id: UUID,
        revision: int | None = None,
        key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            document = clip_document(session, clip, revision)
            configuration = {
                "pipeline": "render",
                "clip_id": str(clip.id),
                "revision_id": document["revision_id"],
            }
            project_id, video_id = clip.project_id, clip.video_id
        job = jobs.create(project_id, video_id, owner, key, configuration=configuration)
        return {"id": str(job.id), "status": job.status, "scope": "render"}

    @app.post("/v1/clips/{clip_id}/ai-edits", status_code=202)
    def ai_edit(
        clip_id: UUID,
        body: AIEditRequest,
        key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        if not app.state.settings.ai_editor_enabled:
            raise DomainError("AI_EDITOR_DISABLED", "A edição automática está desativada.", 409)
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            base = clip_document(session, clip, body.expected_revision)
            if base["document"]["end_us"] - base["document"]["start_us"] > 120_000_000:
                raise DomainError(
                    "AI_INTERVAL_INVALID", "Edite um trecho de até 120 segundos.", 422
                )
            configuration = {
                "pipeline": "render",
                "clip_id": str(clip.id),
                "revision_id": base["revision_id"],
                "expected_revision": body.expected_revision,
                "ai_edit_options": body.options.model_dump(mode="json"),
                "ai_edit_controls": body.model_dump(
                    mode="json", exclude={"options", "expected_revision"}
                ),
            }
            if body.source_plan_id:
                plan = session.get(MediaArtifact, UUID(body.source_plan_id))
                if (
                    not plan
                    or plan.project_id != clip.project_id
                    or plan.kind != "AI_EDIT_PLAN"
                    or plan.metadata_json.get("clip_id") != str(clip.id)
                ):
                    raise DomainError("NOT_FOUND", "Plano não encontrado neste corte.", 404)
            for identifier in [*body.sound_asset_ids, *[a.artifact_id for a in body.visual_assets]]:
                asset = session.get(MediaArtifact, UUID(identifier))
                if (
                    not asset
                    or asset.project_id != clip.project_id
                    or asset.kind != "EXTERNAL_ASSET"
                ):
                    raise DomainError("NOT_FOUND", "Recurso não encontrado neste projeto.", 404)
            project_id, video_id = clip.project_id, clip.video_id

        def check_revision(session):
            latest = owned_clip(session, clip_id, owner, True)
            if latest.current_revision != body.expected_revision:
                raise DomainError(
                    "REVISION_CONFLICT", "O clip foi alterado; recarregue antes de editar.", 409
                )

        job = jobs.create(
            project_id,
            video_id,
            owner,
            key,
            configuration=configuration,
            precondition=check_revision,
        )
        return {"id": str(job.id), "status": job.status, "scope": "render"}
