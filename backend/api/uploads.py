"""Direct uploads and downloads through short-lived signed URLs.

Flow (same code for local disk and S3-compatible storage):
  POST /v1/uploads/presign  -> the API reserves a QUARANTINED video and a server-generated key
  PUT  <signed url>          -> the browser sends the bytes to storage (local: this API; cloud: bucket)
  POST /v1/uploads/{id}/complete -> size, container signature and SHA-256 are verified
Downloads: GET /v1/artifacts/{id}/download-url returns a signed URL; files never stream
through the API in cloud mode. The client never chooses keys, paths or sizes after signing.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import anyio
from fastapi import Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from starlette.responses import FileResponse

from backend.api.brand import owned_project
from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import MediaArtifact, Project, Video
from backend.services import quotas
from backend.services.uploads import upload_extension, validate_upload_label
from storage.keys import object_key
from storage.signing import InvalidToken

EMPTY_CHECKSUM = "0" * 64


class PresignUpload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: UUID = Field(strict=False)
    filename: str = Field(min_length=1, max_length=180)
    content_type: str = Field(min_length=1, max_length=100)
    size: int = Field(gt=0)
    authorized: bool


def _token_claims(signer, token, purpose, owner):
    if signer is None:
        raise DomainError("SIGNED_URL_UNAVAILABLE", "URLs assinadas indisponíveis.", 409)
    try:
        claims = signer.verify(token, purpose)
    except InvalidToken:
        raise DomainError("SIGNED_URL_INVALID", "Link expirado ou inválido. Gere um novo.", 403) from None
    # Local URLs also travel with the session cookie: bind them to the same user.
    if claims.get("u") != str(owner):
        raise DomainError("SIGNED_URL_INVALID", "Link expirado ou inválido. Gere um novo.", 403)
    return claims


def register_upload_routes(app, sessions, storage, settings, video_view):
    signer = getattr(storage, "signer", None)
    ttl = settings.storage_url_ttl_seconds

    @app.get("/v1/storage/capabilities")
    def capabilities(owner: UUID = Depends(current_user)):
        return {
            "version": "storage-capabilities-v1",
            "backend": storage.backend,
            "direct_upload": True,
            "direct_download": True,
            "max_upload_bytes": settings.max_upload_bytes,
            "url_ttl_seconds": ttl,
        }

    @app.post("/v1/uploads/presign", status_code=201)
    def presign(body: PresignUpload, request: Request, owner: UUID = Depends(current_user)):
        from backend.services.rate_limit import request_limits

        request_limits(request, ("upload_account", str(owner)))
        if not body.authorized:
            raise DomainError("AUTHORIZATION_REQUIRED", "Confirme a autorização para processar o vídeo.", 422)
        if body.size > settings.max_upload_bytes:
            raise DomainError("UPLOAD_TOO_LARGE", "O vídeo ultrapassa o limite de upload configurado.", 413)
        extension = upload_extension(body.filename, body.content_type)
        content_type = body.content_type.split(";", 1)[0].strip().lower()
        video_id = uuid4()
        key = object_key(settings.key_layout, f"sources/{video_id.hex}{extension}", user_id=owner,
                         project_id=body.project_id)
        with sessions.begin() as session:
            owned_project(session, body.project_id, owner, lock=True)
            count = session.scalar(
                select(func.count()).select_from(Video).where(Video.project_id == body.project_id)
            )
            if count >= 20:
                raise DomainError("VIDEO_QUOTA", "Limite de vídeos por projeto atingido.", 429)
            quotas.require(session, settings, owner, "storage_bytes", body.size)
            signed = storage.presign_upload(key, content_type=content_type, size=body.size, ttl=ttl, owner=str(owner))
            video = Video(
                id=video_id, project_id=body.project_id, storage_key=key, checksum=EMPTY_CHECKSUM,
                bytes=0, mime_type=content_type, original_name=body.filename, status="QUARANTINED",
                media_metadata={"upload_complete": False, "direct_upload": {
                    "declared_size": body.size, "expires_at": signed.expires_at}},
            )
            session.add(video)
            session.flush()
            result = video_view(video)
        return {"video": result, "upload": {"method": signed.method, "url": signed.url,
                                            "headers": signed.headers, "expires_at": signed.expires_at}}

    @app.put("/v1/storage/uploads/{token}")
    async def local_upload(token: str, request: Request, owner: UUID = Depends(current_user)):
        claims = _token_claims(signer, token, "upload", owner)
        declared = claims["n"]
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) != declared):
            raise DomainError("UPLOAD_SIZE_MISMATCH", "O tamanho enviado difere do declarado.", 400)
        with sessions() as session:
            waiting = session.scalar(
                select(Video.id).join(Project).where(
                    Video.storage_key == claims["k"], Project.user_id == owner,
                    Video.status == "QUARANTINED", Video.checksum == EMPTY_CHECKSUM,
                )
            )
        if waiting is None:
            raise DomainError("UPLOAD_STATE_INVALID", "Este envio não está mais disponível.", 409)
        writer = await anyio.to_thread.run_sync(storage.writer, claims["k"], declared, declared)
        try:
            async for chunk in request.stream():
                if chunk:
                    await anyio.to_thread.run_sync(writer.write, chunk)
            stored = await anyio.to_thread.run_sync(writer.commit)
        except BaseException:
            await anyio.to_thread.run_sync(writer.abort)
            raise
        with sessions.begin() as session:
            video = session.scalar(select(Video).where(Video.storage_key == stored.key).with_for_update())
            if video is not None and video.checksum == EMPTY_CHECKSUM:
                # The local route hashes while writing; complete() only re-checks the size.
                video.checksum, video.bytes = stored.checksum, stored.size
        return {"size": stored.size}

    @app.post("/v1/uploads/{video_id}/complete")
    def complete(video_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            video = session.scalar(
                select(Video).join(Project).where(Video.id == video_id, Project.user_id == owner)
            )
            if video is None:
                raise DomainError("NOT_FOUND", "Vídeo não encontrado.", 404)
            if video.media_metadata.get("upload_complete"):
                return video_view(video)
            pending = video.media_metadata.get("direct_upload") or {}
            if video.status != "QUARANTINED" or not pending:
                raise DomainError("UPLOAD_STATE_INVALID", "Este vídeo não aguarda envio direto.", 409)
            key, declared, name, mime = video.storage_key, pending["declared_size"], video.original_name, video.mime_type
            known = video.checksum if video.checksum != EMPTY_CHECKSUM else None
        try:
            size = storage.size(key)
            if size is None:
                raise DomainError("UPLOAD_NOT_RECEIVED", "O arquivo ainda não chegou ao armazenamento.", 409)
            if size != declared:
                raise DomainError("UPLOAD_SIZE_MISMATCH", "O tamanho recebido difere do declarado.", 400)
            with storage.open(key) as stream:
                header = stream.read(4096)
            validate_upload_label(name, mime, header)
            checksum = known or storage.stat(key).checksum
        except DomainError as error:
            if error.code != "UPLOAD_NOT_RECEIVED":
                with sessions.begin() as session:
                    row = session.get(Video, video_id)
                    row.status, row.error_code = "FAILED", error.code
                storage.delete(key)
            raise
        with sessions.begin() as session:
            row = session.get(Video, video_id)
            row.checksum, row.bytes = checksum, size
            row.media_metadata = {"upload_complete": True, "authorization_declared": True}
            from backend.services.retention import register_new
            register_new(session, settings, row, owner, new_publication=True)
            return video_view(row)

    def _artifact(session, artifact_id, owner):
        artifact = session.scalar(
            select(MediaArtifact).join(Project, MediaArtifact.project_id == Project.id)
            .where(MediaArtifact.id == artifact_id, Project.user_id == owner)
        )
        if artifact is None:
            raise DomainError("NOT_FOUND", "Artefato não encontrado.", 404)
        from backend.services.retention import require_available
        require_available(session, settings, artifact.storage_key)
        return artifact

    @app.get("/v1/artifacts/{artifact_id}/download-url")
    def download_url(artifact_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            artifact = _artifact(session, artifact_id, owner)
            key, mime, kind = artifact.storage_key, artifact.mime_type, artifact.kind
        suffix = "." + key.rsplit(".", 1)[-1] if "." in key.rsplit("/", 1)[-1] else ""
        signed = storage.presign_download(key, filename=f"{kind.lower()}-{artifact_id}{suffix}",
                                          content_type=mime, ttl=ttl, owner=str(owner))
        return {"url": signed.url, "expires_at": signed.expires_at}

    @app.api_route("/v1/storage/downloads/{token}", methods=["GET", "HEAD"])
    def local_download(token: str, owner: UUID = Depends(current_user)):
        claims = _token_claims(signer, token, "download", owner)
        from backend.services.retention import require_available
        with sessions() as session:
            require_available(session, settings, claims["k"])
        path = storage.resolve(claims["k"])
        if not path.is_file():
            raise DomainError("ARTIFACT_MISSING", "Arquivo indisponível.", 404)
        return FileResponse(path, media_type=claims["t"], filename=claims["f"])
