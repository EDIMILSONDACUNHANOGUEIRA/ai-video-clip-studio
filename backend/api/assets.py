"""Owned asset jobs, safe capability flags and provenance; no external requests here."""

import hashlib
import re
from uuid import UUID, uuid5

from fastapi import Depends, File, Form, Header, UploadFile
from sqlalchemy import func, select

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import MediaArtifact, Project
from backend.schemas.assets import AssetJobRequest, GenerativeAssetRequest, LocalAssetJobRequest
from backend.services import quotas
from backend.services.editorial import owned_clip
from storage.keys import object_key


def asset_view(row):
    return {
        "id": str(row.id),
        "content_url": f"/v1/artifacts/{row.id}/content",
        "mime_type": row.mime_type,
        "bytes": row.bytes,
        "sha256": row.checksum,
        "metadata": {k: v for k, v in row.metadata_json.items() if k != "download_url"},
    }


def register_asset_routes(app, sessions, jobs):
    @app.get("/v1/effects")
    def effects(owner: UUID = Depends(current_user)):
        from workers.ai_editor.effects_registry import EffectsRegistry

        return {
            "version": EffectsRegistry.version,
            "effects": [
                {"name": name, "availability": state}
                for name, state in EffectsRegistry.catalog.items()
            ],
        }

    @app.post("/v1/clips/{clip_id}/local-assets", status_code=202)
    def local_asset(
        clip_id: UUID,
        file: UploadFile = File(...),
        kind: str = Form(...),
        topic: str = Form(...),
        authorized: bool = Form(...),
        key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        if not authorized:
            raise DomainError(
                "AUTHORIZATION_REQUIRED", "Confirme os direitos do recurso local.", 422
            )
        if not re.fullmatch(r"[!-~]{1,128}", key):
            raise DomainError("INVALID_IDEMPOTENCY_KEY", "Informe uma chave válida.", 422)
        identifier = uuid5(clip_id, str(owner) + ":local-asset:" + key)
        try:
            request = LocalAssetJobRequest(
                source_artifact_id=str(identifier), kind=kind, topic=topic
            )
        except ValueError:
            raise DomainError(
                "ASSET_MEDIA_INVALID", "Tipo ou tema de recurso inválido.", 422
            ) from None
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            project_id, video_id, source_job = clip.project_id, clip.video_id, clip.job_id
        limit = app.state.settings.asset_max_bytes
        content = file.file.read(limit + 1)
        if not content or len(content) > limit:
            raise DomainError("ASSET_MEDIA_INVALID", "Recurso vazio ou acima do limite.", 413)
        valid = (
            content.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"))
            if kind == "image"
            else content[4:8] == b"ftyp"
            if kind == "video"
            else content.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"))
            or content.startswith(b"RIFF")
            and content[8:12] == b"WAVE"
        )
        if not valid:
            raise DomainError("ASSET_MEDIA_INVALID", "Use PNG/JPEG, MP4 ou MP3/WAV válidos.", 422)
        digest = hashlib.sha256(content).hexdigest()
        with sessions.begin() as session:
            locked_project = session.scalar(
                select(Project)
                .where(Project.id == project_id, Project.user_id == owner)
                .with_for_update()
            )
            if locked_project is None or locked_project.config.get("deletion_pending"):
                raise DomainError(
                    "DELETION_PENDING", "Projeto indisponível para novos recursos.", 409
                )
            row = session.get(MediaArtifact, identifier)
            if row and (
                row.project_id != project_id
                or row.checksum != digest
                or row.metadata_json.get("kind") != kind
                or row.metadata_json.get("topic") != topic
            ):
                raise DomainError(
                    "IDEMPOTENCY_CONFLICT", "A chave já foi usada com outro recurso.", 409
                )
            if not row:
                count, total = session.execute(
                    select(func.count(), func.coalesce(func.sum(MediaArtifact.bytes), 0)).where(
                        MediaArtifact.project_id == project_id,
                        (MediaArtifact.kind == "EXTERNAL_ASSET")
                        | MediaArtifact.kind.like("LOCAL_SOURCE_%"),
                    )
                ).one()
                if (
                    count >= app.state.settings.asset_cache_max_items * 2
                    or total + len(content) > app.state.settings.asset_cache_max_bytes
                ):
                    raise DomainError(
                        "ASSET_CACHE_QUOTA", "Limite de recursos locais atingido.", 429
                    )
                import io

                quotas.require(session, app.state.settings, owner, "storage_bytes", len(content))
                stored = app.state.storage.put(
                    object_key(app.state.settings.key_layout, f"local-assets/{identifier.hex}.bin",
                               user_id=owner, project_id=project_id),
                    io.BytesIO(content), limit,
                )
                session.add(
                    MediaArtifact(
                        id=identifier,
                        job_id=source_job,
                        project_id=project_id,
                        kind="LOCAL_SOURCE_" + identifier.hex[:24],
                        storage_key=stored.key,
                        checksum=stored.checksum,
                        bytes=stored.size,
                        mime_type="application/octet-stream",
                        metadata_json={
                            "provider": "local",
                            "kind": kind,
                            "topic": topic,
                            "authorization_declared": True,
                            "license": "owned",
                            "author": "Local authorized library",
                            "origin": "local upload",
                            "attribution": "Recurso local autorizado",
                            "id": str(identifier),
                        },
                    )
                )
        job = jobs.create(
            project_id,
            video_id,
            owner,
            key,
            configuration={
                "pipeline": "asset_local",
                "clip_id": str(clip_id),
                "local_asset_request": request.model_dump(),
            },
        )
        return {"id": str(job.id), "status": job.status, "scope": "asset_local"}

    @app.get("/v1/asset-providers")
    def providers(owner: UUID = Depends(current_user)):
        settings = app.state.settings
        return {
            name: {
                "enabled": getattr(settings, f"{name}_enabled"),
                "license_confirmed": settings.elevenlabs_license_confirmed
                if name == "elevenlabs"
                else True,
            }
            for name in ("pexels", "freesound", "elevenlabs")
        }

    @app.get("/v1/projects/{project_id}/assets")
    def assets(project_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            if not session.scalar(
                select(Project).where(Project.id == project_id, Project.user_id == owner)
            ):
                raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
            return [
                asset_view(a)
                for a in session.scalars(
                    select(MediaArtifact)
                    .where(
                        MediaArtifact.project_id == project_id,
                        MediaArtifact.kind == "EXTERNAL_ASSET",
                    )
                    .order_by(MediaArtifact.created_at.desc())
                    .limit(100)
                )
            ]

    @app.post("/v1/clips/{clip_id}/asset-jobs", status_code=202)
    def create(
        clip_id: UUID,
        body: AssetJobRequest,
        key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        settings = app.state.settings
        if not getattr(settings, f"{body.provider}_enabled"):
            raise DomainError(
                "ASSET_PROVIDER_DISABLED",
                "Este provedor está desativado na configuração local.",
                409,
            )
        if body.provider == "elevenlabs" and not settings.elevenlabs_license_confirmed:
            raise DomainError(
                "ASSET_LICENSE_REQUIRED",
                "Confirme os direitos da conta na configuração local.",
                409,
            )
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            project_id, video_id = clip.project_id, clip.video_id
            if body.source_artifact_id:
                try:
                    source = session.get(MediaArtifact, UUID(body.source_artifact_id))
                except ValueError:
                    source = None
                if not source or source.project_id != project_id or source.kind != "ASSET_SEARCH":
                    raise DomainError("NOT_FOUND", "Busca não encontrada neste projeto.", 404)

        def quota(session):
            if body.operation == "search":
                return
            count, total = session.execute(
                select(func.count(), func.coalesce(func.sum(MediaArtifact.bytes), 0)).where(
                    MediaArtifact.project_id == project_id, MediaArtifact.kind == "EXTERNAL_ASSET"
                )
            ).one()
            if count >= settings.asset_cache_max_items or total >= settings.asset_cache_max_bytes:
                raise DomainError(
                    "ASSET_CACHE_QUOTA", "Limite de recursos deste projeto atingido.", 429
                )

        job = jobs.create(
            project_id,
            video_id,
            owner,
            key,
            configuration={
                "pipeline": f"asset_{body.operation}",
                "clip_id": str(clip_id),
                "asset_request": body.model_dump(mode="json"),
            },
            precondition=quota,
        )
        return {"id": str(job.id), "status": job.status, "scope": f"asset_{body.operation}"}

    @app.post("/v1/clips/{clip_id}/generative-assets", status_code=202)
    def generative(
        clip_id: UUID,
        body: GenerativeAssetRequest,
        key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        """AI B-roll from a frame of the clip, on the optional ComfyUI service (opt-in)."""
        from workers.generative.catalog import PROVIDERS
        from workers.generative.service import read_status

        settings = app.state.settings
        if not settings.generative_enabled:
            raise DomainError("GENERATIVE_DISABLED", "A geração de vídeo com IA local está desativada.", 409)
        if body.provider not in settings.generative_providers or body.provider not in PROVIDERS:
            raise DomainError("PROVIDER_NOT_ENABLED", "Este provedor de IA não foi habilitado.", 409)
        entry = ((read_status(settings) or {}).get("providers") or {}).get(body.provider)
        if not entry or not entry.get("available"):
            reason = entry.get("reason") if entry else "GENERATIVE_OFFLINE"
            raise DomainError(reason if re.fullmatch(r"[A-Z_]{3,40}", reason or "") else "GENERATIVE_OFFLINE",
                              "Este provedor de IA não está disponível agora. Use a busca de B-roll tradicional.", 409)
        with sessions() as session:
            clip = owned_clip(session, clip_id, owner)
            project_id, video_id = clip.project_id, clip.video_id

        def quota(session):
            count, total = session.execute(
                select(func.count(), func.coalesce(func.sum(MediaArtifact.bytes), 0)).where(
                    MediaArtifact.project_id == project_id, MediaArtifact.kind == "EXTERNAL_ASSET"
                )
            ).one()
            if count >= settings.asset_cache_max_items or total >= settings.asset_cache_max_bytes:
                raise DomainError("ASSET_CACHE_QUOTA", "Limite de recursos deste projeto atingido.", 429)

        job = jobs.create(
            project_id, video_id, owner, key,
            configuration={"pipeline": "asset_generative", "clip_id": str(clip_id),
                           "generative_request": body.model_dump(mode="json")},
            precondition=quota,
        )
        return {"id": str(job.id), "status": job.status, "scope": "asset_generative"}
