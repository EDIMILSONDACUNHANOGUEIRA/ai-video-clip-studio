"""Authenticated, write-once uploads of user-authorized local music."""

from uuid import UUID, uuid4

from fastapi import Depends, File, Form, UploadFile
from sqlalchemy import func, select
from starlette.responses import FileResponse, RedirectResponse

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import MusicAsset, Project
from backend.schemas.music_selection import MusicEditorialTags, declared_tags
from backend.services import quotas
from backend.services.music_validation import pending_expired
from storage.keys import object_key
from workers.rendering.media import MediaError
from workers.rendering.music import MUSIC_MAX_BYTES, validate_music_label


def music_view(asset):
    # A validation whose queued message already expired can no longer finish.
    expired = pending_expired(asset)
    value = {
        "id": str(asset.id),
        "project_id": str(asset.project_id),
        "original_name": asset.original_name,
        "status": "FAILED" if expired else asset.status,
        "bytes": asset.bytes,
        "mime_type": asset.mime_type,
        "duration_us": asset.duration_us,
        "error_code": "MUSIC_VALIDATION_TIMEOUT" if expired else asset.error_code,
        "authorization_declared": asset.media_metadata.get("authorization_declared", False),
        "rhythm": asset.media_metadata.get("rhythm"),
        "content_url": f"/v1/music-assets/{asset.id}/content" if asset.status == "READY" else None,
    }
    if asset.media_metadata.get("editorial_tags"):
        try:
            value["editorial_tags"] = declared_tags(asset.media_metadata)
        except ValueError:
            value["editorial_tags"] = None
    return value


def register_music_routes(app, sessions, storage, settings):
    def fail(identifier, code):
        with sessions.begin() as session:
            asset = session.get(MusicAsset, identifier)
            asset.status, asset.error_code = "FAILED", code

    def project(session, project_id, owner, *, lock=False):
        query = select(Project).where(Project.id == project_id, Project.user_id == owner)
        if lock:
            query = query.with_for_update()
        row = session.scalar(query)
        if row is None:
            raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
        if lock and row.config.get("deletion_pending"):
            raise DomainError("DELETION_PENDING", "A exclusão do projeto está em andamento.", 409)
        return row

    @app.get("/v1/projects/{project_id}/music-assets")
    def list_music(project_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            project(session, project_id, owner)
            return [
                music_view(a)
                for a in session.scalars(
                    select(MusicAsset)
                    .where(MusicAsset.project_id == project_id)
                    .order_by(MusicAsset.created_at, MusicAsset.id)
                    .limit(20)
                )
            ]

    @app.post("/v1/projects/{project_id}/music-assets", status_code=201)
    def upload_music(
        project_id: UUID,
        file: UploadFile = File(...),
        authorized: bool = Form(...),
        mood: str | None = Form(None),
        genre: str | None = Form(None),
        owner: UUID = Depends(current_user),
    ):
        if not authorized:
            raise DomainError(
                "AUTHORIZATION_REQUIRED", "Confirme sua autorização para usar a música.", 422
            )
        try:
            tags = MusicEditorialTags(mood=mood, genre=genre).model_dump(exclude_none=True)
        except ValueError:
            raise DomainError("MUSIC_TAGS_INVALID", "Escolha tags musicais válidas.", 422) from None
        tag_metadata = {"editorial_tags": tags} if tags else {}
        header = file.file.read(4096)
        file.file.seek(0)
        try:
            extension = validate_music_label(file.filename, file.content_type, header)
        except MediaError as exc:
            raise DomainError(
                exc.code, exc.message, 400 if exc.code == "INVALID_FILENAME" else 415
            ) from None
        identifier = uuid4()
        key = object_key(settings.key_layout, f"music/{identifier.hex}{extension}", user_id=owner, project_id=project_id)
        with sessions.begin() as session:
            project(session, project_id, owner, lock=True)
            quotas.require(session, settings, owner, "storage_bytes", file.size or 0)
            count = session.scalar(
                select(func.count())
                .select_from(MusicAsset)
                .where(MusicAsset.project_id == project_id)
            )
            if count >= 20:
                raise DomainError(
                    "MUSIC_QUOTA", "Limite de vinte músicas por projeto atingido.", 429
                )
            session.add(
                MusicAsset(
                    id=identifier,
                    project_id=project_id,
                    storage_key=key,
                    checksum="0" * 64,
                    bytes=0,
                    mime_type="audio/wav" if extension == ".wav" else "audio/mpeg",
                    original_name=file.filename,
                    status="QUARANTINED",
                    media_metadata={"authorization_declared": True, "upload_complete": False}
                    | tag_metadata,
                )
            )
        try:
            obj = storage.put(key, file.file, min(settings.max_upload_bytes, MUSIC_MAX_BYTES))
            with sessions.begin() as session:
                asset = session.get(MusicAsset, identifier)
                asset.checksum, asset.bytes = obj.checksum, obj.size
                asset.media_metadata = {
                    "authorization_declared": True,
                    "upload_complete": True,
                } | tag_metadata
        except Exception as exc:
            fail(identifier, exc.code if isinstance(exc, DomainError) else "MUSIC_UPLOAD_FAILED")
            raise
        # Probe and decode run on the cpu-light worker; the API never parses the audio.
        validation = app.state.music_validation
        try:
            validation.submit(identifier)
        except Exception:
            fail(identifier, "MUSIC_VALIDATION_UNAVAILABLE")
            raise DomainError(
                "MUSIC_VALIDATION_UNAVAILABLE",
                "A validação de músicas está indisponível. Tente novamente em instantes.",
                503,
            ) from None
        validation.wait(identifier, settings.music_validation_wait_seconds)
        with sessions() as session:
            asset = session.get(MusicAsset, identifier)
            if asset.status == "FAILED":
                code = asset.error_code or "INVALID_MUSIC"
                message = asset.media_metadata.get("validation_error") or "Áudio inválido."
                raise DomainError(code, message, 503 if code == "media_binary_unavailable" else 422)
            # READY, or still QUARANTINED while the worker validates (the interface polls).
            return music_view(asset)

    @app.get("/v1/music-assets/{asset_id}/content")
    def content(asset_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            asset = session.scalar(
                select(MusicAsset)
                .join(Project)
                .where(MusicAsset.id == asset_id, Project.user_id == owner)
            )
            if asset is None:
                raise DomainError("NOT_FOUND", "Música não encontrada.", 404)
            if asset.status != "READY":
                raise DomainError("MUSIC_NOT_READY", "Música ainda não validada.", 409)
            if storage.is_remote(asset.storage_key):
                signed = storage.presign_download(
                    asset.storage_key, filename=f"music-{asset.id}", content_type=asset.mime_type,
                    ttl=settings.storage_url_ttl_seconds, owner=str(owner),
                )
                return RedirectResponse(signed.url, status_code=307)
            path = storage.resolve(asset.storage_key)
            if not path.is_file():
                raise DomainError("MUSIC_MISSING", "Música indisponível.", 404)
            return FileResponse(
                path, media_type=asset.mime_type, filename=f"music-{asset.id}{path.suffix}"
            )
