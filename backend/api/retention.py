"""The expiration UI never exposes storage keys or another account's metadata."""

from datetime import timedelta
from uuid import UUID

from fastapi import Depends, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import Project, utcnow
from backend.models.commercial import RetainedObject
from backend.services import retention
from backend.services.rate_limit import request_limits
from storage.signing import InvalidToken, UrlSigner


def register_retention_routes(app, settings, sessions, storage):
    signer = UrlSigner(settings.session_secret.get_secret_value())

    @app.get("/v1/retention")
    def overview(response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        with sessions() as session:
            rows = session.scalars(
                select(RetainedObject)
                .where(RetainedObject.owner_id == owner, RetainedObject.deleted_at.is_(None))
                .order_by(RetainedObject.expires_at)
                .limit(500)
            ).all()
            now = utcnow()
            return {
                "enabled": retention.enabled(settings),
                "source_hours": settings.retention_source_hours,
                "edit_days": settings.retention_edit_days,
                "objects": [
                    {
                        "id": str(row.id),
                        "project_id": str(row.project_id),
                        "resource_id": str(row.resource_id),
                        "kind": row.kind,
                        "expires_at": row.expires_at.isoformat(),
                        "bytes": row.bytes,
                        "remaining_hours": max(
                            0, int((row.expires_at - now).total_seconds() // 3600)
                        ),
                    }
                    for row in rows
                ],
            }

    @app.post("/v1/retention/projects/{project_id}/bundle")
    def bundle(project_id: UUID, request: Request, owner: UUID = Depends(current_user)):
        if not retention.enabled(settings):
            raise DomainError("RETENTION_DISABLED", "A retenção automática está desativada.", 409)
        request_limits(request, ("bundle_prepare_account", str(owner)), strict=True)
        now = utcnow()
        with sessions.begin() as session:
            project = session.scalar(
                select(Project).where(Project.id == project_id, Project.user_id == owner)
                .with_for_update()
            )
            if project is None:
                raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
            rows = session.scalars(
                select(RetainedObject)
                .where(
                    RetainedObject.project_id == project_id,
                    RetainedObject.owner_id == owner,
                    RetainedObject.deleted_at.is_(None),
                    RetainedObject.expires_at > now,
                )
                .with_for_update()
                .limit(settings.retention_bundle_max_items + 1)
            ).all()
            if not rows:
                raise DomainError("EXPORT_EMPTY", "Não há arquivos disponíveis para exportar.", 409)
            if (
                len(rows) > settings.retention_bundle_max_items
                or sum(row.bytes for row in rows) > settings.retention_bundle_max_bytes
            ):
                raise DomainError(
                    "EXPORT_TOO_LARGE", "Divida a exportação em projetos menores.", 413
                )
            if any(row.lease_until and row.lease_until > now for row in rows):
                raise DomainError(
                    "EXPORT_BUSY",
                    "Já há uma exportação deste projeto em andamento. Aguarde alguns minutos.",
                    409,
                )
            for row in rows:
                row.lease_until = now + timedelta(minutes=6)
        token, expires = signer.sign("download", {"b": str(project_id), "u": str(owner)}, 60)
        return {"url": f"/v1/retention/bundles/{token}", "expires_at": expires}

    @app.get("/v1/retention/bundles/{token}")
    def download(token: str, request: Request, owner: UUID = Depends(current_user)):
        if not retention.enabled(settings):
            raise DomainError("RETENTION_DISABLED", "A retenção automática está desativada.", 409)
        request_limits(request, ("bundle_download_account", str(owner)), strict=True)
        try:
            claims = signer.verify(token, "download")
            if claims.get("u") != str(owner) or set(claims) != {"b", "u", "p", "x"}:
                raise InvalidToken("owner")
            project_id = UUID(claims["b"])
        except (InvalidToken, ValueError, TypeError, KeyError):
            raise DomainError(
                "EXPORT_LINK_EXPIRED",
                "O link de exportação expirou. Solicite um novo download.",
                403,
            ) from None
        with sessions() as session:
            project = session.scalar(
                select(Project).where(Project.id == project_id, Project.user_id == owner)
            )
            if project is None:
                raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
            rows = session.scalars(
                select(RetainedObject)
                .where(
                    RetainedObject.project_id == project_id,
                    RetainedObject.owner_id == owner,
                    RetainedObject.deleted_at.is_(None),
                    RetainedObject.lease_until > utcnow(),
                )
                .limit(settings.retention_bundle_max_items + 1)
            ).all()
            if (
                not rows
                or len(rows) > settings.retention_bundle_max_items
                or sum(row.bytes for row in rows) > settings.retention_bundle_max_bytes
            ):
                raise DomainError(
                    "EXPORT_UNAVAILABLE",
                    "Os arquivos desta exportação não estão mais disponíveis.",
                    409,
                )
        return StreamingResponse(
            retention.stream_bundle(storage, rows, max_bytes=settings.retention_bundle_max_bytes),
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="clip-studio-projeto.zip"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
