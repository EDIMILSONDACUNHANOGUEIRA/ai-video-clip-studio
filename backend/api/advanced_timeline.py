"""Authenticated, project-scoped OTIO export and non-mutating local validation."""
from uuid import UUID

from fastapi import Depends, Query
from fastapi.responses import Response
from sqlalchemy import select

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import ClipRevision, MediaArtifact, RenderJob, Video
from backend.schemas.advanced_timeline import TimelineValidateRequest, TimelineValidationResult
from backend.schemas.color import ColorCubeRequest, ColorPreviewRequest
from backend.services.editorial import owned_clip
from workers.advanced.color import (
    ColorUnavailable,
    bake_color_cube,
    color_runtime_status,
    preview_color,
)
from workers.advanced.timeline import (
    TimelineUnavailable,
    canonical_from_edl,
    export_otio,
    timeline_runtime_status,
    validate_otio,
)
from workers.rendering.edl import edit_decision_list


def _optional_error(error):
    if isinstance(error, (TimelineUnavailable, ColorUnavailable)):
        raise DomainError("ADVANCED_DEPENDENCY_UNAVAILABLE", "O recurso opcional não está instalado neste serviço.", 503) from None
    raise DomainError("ADVANCED_DOCUMENT_INVALID", "O documento excede os limites ou usa recursos não suportados.", 422) from None


def register_advanced_timeline_routes(app, sessions):
    @app.get("/v1/editor/color/runtime")
    def color_runtime(owner: UUID = Depends(current_user)):
        return color_runtime_status()

    @app.get("/v1/editor/timeline/runtime")
    def timeline_runtime(owner: UUID = Depends(current_user)):
        return timeline_runtime_status()

    @app.post("/v1/editor/color/preview")
    def color_preview(body: ColorPreviewRequest, owner: UUID = Depends(current_user)):
        try:
            return preview_color(body.profile, body.pixels)
        except (ColorUnavailable, ValueError) as error:
            _optional_error(error)

    @app.post("/v1/editor/color/cube")
    def color_cube(body: ColorCubeRequest, owner: UUID = Depends(current_user)):
        try:
            content = bake_color_cube(body.profile)
        except (ColorUnavailable, ValueError) as error:
            _optional_error(error)
        return Response(content, media_type="text/plain", headers={"Content-Disposition": 'attachment; filename="clip-studio-color.cube"', "Cache-Control": "no-store"})

    @app.get("/v1/clips/{clip_id}/timeline.otio")
    def timeline_export(clip_id: UUID, revision: int | None = Query(default=None, ge=1, le=1_000_000), owner: UUID = Depends(current_user)):
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            video = session.get(Video, clip.video_id)
            row = session.scalar(select(ClipRevision).where(ClipRevision.clip_id == clip.id, ClipRevision.revision == (revision or clip.current_revision)))
            if row is None or video is None or video.status != "READY" or not video.duration_us:
                raise DomainError("NOT_FOUND", "Revisão ou mídia validada não encontrada.", 404)
            render = session.scalar(select(RenderJob).where(RenderJob.clip_revision_id == row.id, RenderJob.status == "COMPLETED", RenderJob.artifact_id.is_not(None)).order_by(RenderJob.created_at.desc()).limit(1))
            artifact = session.get(MediaArtifact, render.artifact_id) if render else None
            edl = artifact.metadata_json.get("edit_decision_list") if artifact else None
            warnings = []
            if not edl:
                # Clearly marked interval proposal; never fabricate removed pauses.
                edl = edit_decision_list(row.document["start_us"], row.document["end_us"], None)
                warnings = ["NO_RENDER_EDL_LINEAR_INTERVAL_EXPORTED"]
            try:
                # The app exports portrait renders at fixed 30 fps. A future
                # renderer can pass exact numerator/denominator in artifact metadata.
                output_fps = artifact.metadata_json.get("output_fps_rational", [30, 1]) if artifact else [30, 1]
                if not isinstance(output_fps, list) or len(output_fps) != 2:
                    raise ValueError("TIMELINE_FPS_INVALID")
                canonical = canonical_from_edl(video_id=video.id, clip_id=clip.id, revision=row.revision, source_duration_us=video.duration_us, edl=edl, fps_numerator=output_fps[0], fps_denominator=output_fps[1], warnings=warnings)
                content = export_otio(canonical, row.document)
            except (TimelineUnavailable, ValueError) as error:
                _optional_error(error)
        return Response(content, media_type="application/vnd.opentimelineio+json", headers={"Content-Disposition": f'attachment; filename="clip-{clip_id}-r{canonical.revision}.otio"', "Cache-Control": "no-store"})

    @app.post("/v1/clips/{clip_id}/timeline/validate", response_model=TimelineValidationResult)
    def timeline_validate(clip_id: UUID, body: TimelineValidateRequest, owner: UUID = Depends(current_user)):
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            video = session.get(Video, clip.video_id)
            if video is None or not video.duration_us:
                raise DomainError("NOT_FOUND", "Mídia validada não encontrada.", 404)
            try:
                timeline = validate_otio(body.otio_json, video_id=video.id, clip_id=clip.id, source_duration_us=video.duration_us)
            except (TimelineUnavailable, ValueError) as error:
                _optional_error(error)
        return TimelineValidationResult(timeline=timeline, metadata_only_features=["captions", "crop", "audio_mix", "creative_effects"])
