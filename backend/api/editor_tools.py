"""Professional editor tools: smart boundaries, history, previews and variations.

Every route is ownership-scoped. Suggestions never mutate a revision; changes
always create a new immutable revision through the same optimistic check.
"""

from typing import Literal
from uuid import UUID

from fastapi import Depends, Header
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import ClipRevision, MediaArtifact, Scene, Transcript, Video
from backend.schemas.editing import EditingOptions
from backend.services.editorial import clip_document, owned_clip, transcript_document
from backend.services.history import history_document, step


class SmartCutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)

    @model_validator(mode="after")
    def interval(self):
        if self.end_us <= self.start_us or self.end_us - self.start_us > 120_000_000:
            raise ValueError("Intervalo inválido")
        return self


class HistoryStep(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=1, le=1_000_000)


class PreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int | None = Field(default=None, ge=1, le=1_000_000)
    width: Literal[360, 540] = 540


class Variant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=40, pattern=r"^[^\x00-\x1f<>{}]+$")
    options: EditingOptions


class VariantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1, le=1_000_000)
    width: Literal[360, 540] = 540
    variants: list[Variant] = Field(min_length=2, max_length=3)


class SceneEditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_revision: int = Field(ge=1, le=1_000_000)
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)
    intent: Literal[
        "more_dynamic", "cleaner", "remove_effects", "swap_broll", "change_sfx",
        "better_captions", "change_framing", "change_music",
    ]
    preview: bool = True
    width: Literal[360, 540] = 540

    @model_validator(mode="after")
    def interval(self):
        if self.end_us - self.start_us < 300_000:
            raise ValueError("Cena curta demais")
        return self


def clip_evidence(session, clip):
    """Canonical transcript and measured scenes of the clip's analysis job."""
    row = session.scalar(select(Transcript).where(Transcript.job_id == clip.job_id))
    transcript = transcript_document(session, row) if row else {"segments": []}
    scenes = [
        {"start_us": s.start_us, "end_us": s.end_us}
        for s in session.scalars(
            select(Scene).where(Scene.job_id == clip.job_id).order_by(Scene.start_us).limit(15000)
        )
    ]
    return transcript, scenes


def register_editor_tool_routes(app, sessions, jobs):
    settings = app.state.settings

    @app.post("/v1/clips/{clip_id}/smart-cut")
    def smart_cut(clip_id: UUID, body: SmartCutRequest, owner: UUID = Depends(current_user)):
        from workers.pacing.smart_cut import cuts_inside_words, plan_smart_cut

        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            duration = session.get(Video, clip.video_id).duration_us or 0
            if body.end_us > duration:
                raise DomainError("INVALID_INTERVAL", "O trecho excede a duração da fonte.", 422)
            transcript, scenes = clip_evidence(session, clip)
        plan = plan_smart_cut(
            transcript,
            start_us=body.start_us,
            end_us=body.end_us,
            source_duration_us=duration,
            safe_margin_us=settings.cut_safe_margin_ms * 1000,
            scenes=scenes,
        )
        plan["issues_before"] = cuts_inside_words(transcript, body.start_us, body.end_us)
        plan["issues_after"] = cuts_inside_words(transcript, plan["start_us"], plan["end_us"])
        plan["applied"] = False
        return plan

    @app.get("/v1/clips/{clip_id}/history")
    def history(clip_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            return history_document(session, owned_clip(session, clip_id, owner))

    def history_step(clip_id, body, owner, action):
        with sessions.begin() as session:
            clip = owned_clip(session, clip_id, owner, True)
            step(session, clip, body.expected_revision, action)
            return clip_document(session, clip)

    @app.post("/v1/clips/{clip_id}/undo")
    def undo(clip_id: UUID, body: HistoryStep, owner: UUID = Depends(current_user)):
        return history_step(clip_id, body, owner, "undo")

    @app.post("/v1/clips/{clip_id}/redo")
    def redo(clip_id: UUID, body: HistoryStep, owner: UUID = Depends(current_user)):
        return history_step(clip_id, body, owner, "redo")

    @app.get("/v1/editor/templates")
    def templates(owner: UUID = Depends(current_user)):
        from workers.ai_editor.templates import describe_templates

        return describe_templates()

    @app.get("/v1/editor/category-packages")
    def category_packages(owner: UUID = Depends(current_user)):
        from workers.ai_editor.category_packages import describe_packages

        return describe_packages()

    def preview_job(clip_id, owner, key, revision, configuration, *, current=None):
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            document = clip_document(session, clip, revision)
            if current is not None and clip.current_revision != current:
                raise DomainError(
                    "REVISION_CONFLICT", "O clip foi alterado; recarregue antes de comparar.", 409
                )
            project_id, video_id = clip.project_id, clip.video_id
        job = jobs.create(
            project_id, video_id, owner, key,
            configuration={"pipeline": "render", "clip_id": str(clip_id),
                           "revision_id": document["revision_id"], **configuration},
        )
        return {"id": str(job.id), "status": job.status, "scope": "preview"}

    @app.post("/v1/clips/{clip_id}/previews", status_code=202)
    def preview(
        clip_id: UUID,
        body: PreviewRequest,
        key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        return preview_job(
            clip_id, owner, key, body.revision,
            {"preview": {"width": body.width, "label": "Prévia da revisão"}},
        )

    @app.post("/v1/clips/{clip_id}/variants", status_code=202)
    def variants(
        clip_id: UUID,
        body: VariantRequest,
        key: str = Header(..., alias="Idempotency-Key", max_length=120),
        owner: UUID = Depends(current_user),
    ):
        if not settings.ai_editor_enabled:
            raise DomainError("AI_EDITOR_DISABLED", "A edição automática está desativada.", 409)
        created = []
        for index, variant in enumerate(body.variants):
            job = preview_job(
                clip_id, owner, f"{key}:v{index}", body.expected_revision,
                {
                    "expected_revision": body.expected_revision,
                    "ai_edit_options": variant.options.model_dump(mode="json"),
                    "ai_edit_controls": {},
                    "preview": {"width": body.width, "label": variant.label, "variant": index},
                },
                current=body.expected_revision,
            )
            created.append({**job, "label": variant.label})
        return {"jobs": created, "source_video_duplicated": False}

    @app.get("/v1/clips/{clip_id}/previews")
    def previews(clip_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            numbers = {
                str(row.id): row.revision
                for row in session.scalars(select(ClipRevision).where(ClipRevision.clip_id == clip.id))
            }
            rows = session.scalars(
                select(MediaArtifact)
                .where(MediaArtifact.project_id == clip.project_id,
                       MediaArtifact.kind.like("PREVIEW_%"))
                .order_by(MediaArtifact.created_at.desc())
                .limit(200)
            ).all()
            result = []
            for row in rows:
                meta = row.metadata_json or {}
                if meta.get("clip_id") != str(clip.id):
                    continue
                result.append({
                    "id": str(row.id),
                    "content_url": f"/v1/artifacts/{row.id}/content",
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                    "base_revision": numbers.get(meta.get("base_revision_id")),
                    **{k: meta.get(k) for k in (
                        "label", "variant", "preview", "summary", "review", "ai_options",
                        "quality_gate",
                        "plan_artifact_id", "scene_edit", "warnings", "output_duration_us",
                    )},
                })
            return {"previews": result[:50]}

    @app.post("/v1/clips/{clip_id}/scene-edits", status_code=202)
    def scene_edit(
        clip_id: UUID,
        body: SceneEditRequest,
        key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        from workers.ai_editor.scene_edit import REQUIRES_BASE_PLAN

        if not settings.ai_editor_enabled:
            raise DomainError("AI_EDITOR_DISABLED", "A edição automática está desativada.", 409)
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            base = clip_document(session, clip, body.expected_revision)
            document = base["document"]
            if not document["start_us"] <= body.start_us < body.end_us <= document["end_us"]:
                raise DomainError("SCENE_OUTSIDE_CLIP", "A cena precisa estar dentro do corte.", 422)
            if body.intent in REQUIRES_BASE_PLAN and "ai_edit" not in base:
                raise DomainError(
                    "SCENE_EDIT_REQUIRES_AI_PLAN",
                    "Esta revisão não tem efeitos automáticos para alterar nesta cena.", 409,
                )
            project_id, video_id = clip.project_id, clip.video_id
        configuration = {
            "pipeline": "render",
            "clip_id": str(clip_id),
            "revision_id": base["revision_id"],
            "expected_revision": body.expected_revision,
            # The worker inherits the saved plan options when the base has one.
            "ai_edit_options": EditingOptions().model_dump(mode="json"),
            "ai_edit_controls": {},
            "scene_edit": {"start_us": body.start_us, "end_us": body.end_us, "intent": body.intent},
        }
        if body.preview:
            configuration["preview"] = {"width": body.width, "label": f"Cena: {body.intent}"}

        def check_revision(session):
            latest = owned_clip(session, clip_id, owner, True)
            if latest.current_revision != body.expected_revision:
                raise DomainError(
                    "REVISION_CONFLICT", "O clip foi alterado; recarregue antes de editar.", 409
                )

        job = jobs.create(
            project_id, video_id, owner, key, configuration=configuration,
            precondition=None if body.preview else check_revision,
        )
        return {"id": str(job.id), "status": job.status,
                "scope": "preview" if body.preview else "render", "partial_render": False}
