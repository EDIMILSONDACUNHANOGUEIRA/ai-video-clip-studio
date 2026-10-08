"""Brand kit, owned brand images and the unified asset library view."""

import hashlib
import io
import re
import struct
from uuid import UUID, uuid5

from fastapi import Depends, File, Form, Header, UploadFile
from sqlalchemy import select
from starlette.responses import FileResponse

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models import MediaArtifact, MusicAsset, ProcessingJob, Project
from backend.schemas.brand import BrandKit
from backend.services import quotas
from storage.keys import object_key

BRAND_TYPES = {"logo", "watermark", "overlay"}
LICENSES = {"owned", "cc0", "cc_by", "licensed"}
MAX_BRAND_BYTES = 8 * 1024 * 1024
BUILTIN_FONTS = [
    {"name": "DejaVu Sans", "file": "DejaVuSans.ttf"},
    {"name": "DejaVu Sans Bold", "file": "DejaVuSans-Bold.ttf"},
    {"name": "Poppins", "file": "Poppins-Bold.ttf"},
    {"name": "Poppins Black", "file": "Poppins-Black.ttf"},
    {"name": "Anton", "file": "Anton-Regular.ttf"},
    {"name": "Bebas Neue", "file": "BebasNeue-Regular.ttf"},
]


def image_size(content: bytes):
    """Width/height from a PNG IHDR or JPEG SOF header; ``None`` if unrecognized."""
    if content.startswith(b"\x89PNG\r\n\x1a\n") and content[12:16] == b"IHDR":
        return struct.unpack(">II", content[16:24])
    if content.startswith(b"\xff\xd8"):
        index = 2
        while index + 9 < len(content):
            if content[index] != 0xFF:
                return None
            marker = content[index + 1]
            length = struct.unpack(">H", content[index + 2:index + 4])[0]
            if marker in {0xC0, 0xC1, 0xC2}:
                height, width = struct.unpack(">HH", content[index + 5:index + 9])
                return width, height
            index += 2 + length
    return None


def orientation(width, height):
    if not width or not height:
        return None
    return "portrait" if height > width else "landscape" if width > height else "square"


def owned_project(session, project_id, owner, lock=False):
    query = select(Project).where(Project.id == project_id, Project.user_id == owner)
    project = session.scalar(query.with_for_update() if lock else query)
    if project is None:
        raise DomainError("NOT_FOUND", "Projeto não encontrado.", 404)
    if lock and project.config.get("deletion_pending"):
        raise DomainError("DELETION_PENDING", "A exclusão deste projeto está em andamento.", 409)
    return project


def library_entry(row):
    meta = row.metadata_json or {}
    kind = meta.get("kind") if row.kind == "EXTERNAL_ASSET" else meta.get("asset_type")
    width, height = meta.get("width"), meta.get("height")
    return {
        "id": str(row.id),
        "type": {"video": "video", "image": "image", "sound": "sfx"}.get(kind, kind),
        "source": "project",
        "content_url": f"/v1/artifacts/{row.id}/content",
        "origin": meta.get("origin") or meta.get("provider"),
        "license": meta.get("license"),
        "author": meta.get("author"),
        "tags": meta.get("tags") or ([meta["topic"]] if meta.get("topic") else []),
        "duration_us": meta.get("duration_us"),
        "width": width,
        "height": height,
        "orientation": orientation(width, height),
        "sha256": row.checksum,
        "bytes": row.bytes,
        "authorization_declared": meta.get("authorization_declared") is True,
    }


def register_brand_routes(app, sessions):
    storage = app.state.storage
    settings = app.state.settings

    @app.get("/v1/editor/fonts/{font_id}")
    def font_content(font_id: str, owner: UUID = Depends(current_user)):
        from workers.captions.renderer import FONT_DIRECTORY, CaptionRenderer

        name = next((item["file"] for item in BUILTIN_FONTS if item["file"].removesuffix(".ttf") == font_id), None)
        if name is None:
            raise DomainError("NOT_FOUND", "Fonte não encontrada.", 404)
        CaptionRenderer().verify_fonts()
        return FileResponse(FONT_DIRECTORY / name, media_type="font/ttf",
                            headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/v1/projects/{project_id}/brand-kit")
    def get_brand_kit(project_id: UUID, owner: UUID = Depends(current_user)):
        with sessions() as session:
            project = owned_project(session, project_id, owner)
            return {"brand_kit": project.config.get("brand_kit")}

    @app.put("/v1/projects/{project_id}/brand-kit")
    def put_brand_kit(project_id: UUID, body: BrandKit, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            project = owned_project(session, project_id, owner, lock=True)
            images = [body.logo_asset_id, body.watermark.asset_id if body.watermark else None]
            for identifier in filter(None, images):
                row = session.get(MediaArtifact, UUID(identifier))
                if not row or row.project_id != project.id or not row.kind.startswith("BRAND_ASSET_"):
                    raise DomainError("NOT_FOUND", "Imagem da marca não encontrada.", 404)
            for identifier in filter(None, [body.intro_asset_id, body.outro_asset_id]):
                row = session.get(MediaArtifact, UUID(identifier))
                if (
                    not row or row.project_id != project.id or row.kind != "EXTERNAL_ASSET"
                    or row.metadata_json.get("kind") != "video"
                    or not 500_000 <= (row.metadata_json.get("duration_us") or 0) <= 10_000_000
                ):
                    raise DomainError(
                        "BRAND_CLIP_INVALID",
                        "Intro e outro devem ser vídeos autorizados deste projeto, de até 10 s.", 422,
                    )
            project.config = {**project.config, "brand_kit": body.model_dump(mode="json")}
            return {"brand_kit": project.config["brand_kit"]}

    @app.delete("/v1/projects/{project_id}/brand-kit", status_code=204)
    def delete_brand_kit(project_id: UUID, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            project = owned_project(session, project_id, owner, lock=True)
            project.config = {k: v for k, v in project.config.items() if k != "brand_kit"}

    @app.post("/v1/projects/{project_id}/brand-assets", status_code=201)
    def upload_brand_asset(
        project_id: UUID,
        file: UploadFile = File(...),
        asset_type: str = Form(...),
        license: str = Form(...),
        author: str = Form(...),
        origin: str = Form(...),
        tags: str = Form(""),
        authorized: bool = Form(...),
        key: str = Header(..., alias="Idempotency-Key"),
        owner: UUID = Depends(current_user),
    ):
        if not authorized:
            raise DomainError("AUTHORIZATION_REQUIRED", "Confirme os direitos da imagem.", 422)
        if asset_type not in BRAND_TYPES or license not in LICENSES:
            raise DomainError("BRAND_ASSET_INVALID", "Tipo ou licença inválidos.", 422)
        labels = [author.strip(), origin.strip()]
        if any(not 1 <= len(v) <= 120 or re.search(r"[\x00-\x1f<>{}\\]", v) for v in labels):
            raise DomainError("LICENSE_DETAILS_REQUIRED", "Informe autor e origem da imagem.", 422)
        tag_list = [t.strip().casefold() for t in tags.split(",") if t.strip()][:8]
        if any(not re.fullmatch(r"[\w -]{1,32}", t) for t in tag_list):
            raise DomainError("BRAND_ASSET_INVALID", "Etiquetas inválidas.", 422)
        if not re.fullmatch(r"[!-~]{1,128}", key):
            raise DomainError("INVALID_IDEMPOTENCY_KEY", "Informe uma chave válida.", 422)
        content = file.file.read(MAX_BRAND_BYTES + 1)
        size = image_size(content) if 0 < len(content) <= MAX_BRAND_BYTES else None
        if size is None or not (16 <= size[0] <= 4096 and 16 <= size[1] <= 4096):
            raise DomainError("BRAND_ASSET_INVALID", "Use PNG ou JPEG de até 8 MB e 4096 px.", 422)
        identifier = uuid5(project_id, f"{owner}:brand-asset:{key}")
        digest = hashlib.sha256(content).hexdigest()
        with sessions.begin() as session:
            project = owned_project(session, project_id, owner, lock=True)
            existing = session.get(MediaArtifact, identifier)
            if existing:
                if existing.checksum != digest or existing.project_id != project.id:
                    raise DomainError(
                        "IDEMPOTENCY_CONFLICT", "A chave já foi usada com outra imagem.", 409
                    )
                return library_entry(existing)
            job = session.scalar(
                select(ProcessingJob).where(ProcessingJob.project_id == project.id)
                .order_by(ProcessingJob.created_at).limit(1)
            )
            if job is None:
                raise DomainError(
                    "BRAND_ASSET_NEEDS_VIDEO", "Envie um vídeo ao projeto antes de adicionar marcas.", 409
                )
            count = len(session.scalars(
                select(MediaArtifact.id).where(MediaArtifact.project_id == project.id,
                                               MediaArtifact.kind.like("BRAND_ASSET_%"))
            ).all())
            if count >= 20:
                raise DomainError("BRAND_ASSET_QUOTA", "Limite de 20 imagens de marca.", 429)
            settings = app.state.settings
            quotas.require(session, settings, owner, "storage_bytes", len(content))
            stored = storage.put(object_key(settings.key_layout, f"brand-assets/{identifier.hex}.img",
                                            user_id=owner, project_id=project.id),
                                 io.BytesIO(content), MAX_BRAND_BYTES)
            row = MediaArtifact(
                id=identifier, job_id=job.id, project_id=project.id,
                kind="BRAND_ASSET_" + identifier.hex[:24], storage_key=stored.key,
                checksum=stored.checksum, bytes=stored.size,
                mime_type="image/png" if content.startswith(b"\x89PNG") else "image/jpeg",
                metadata_json={
                    "asset_type": asset_type, "license": license, "author": labels[0],
                    "origin": labels[1], "tags": tag_list, "width": size[0], "height": size[1],
                    "authorization_declared": True, "provider": "local",
                },
            )
            session.add(row)
            session.flush()
            return library_entry(row)

    @app.get("/v1/projects/{project_id}/asset-library")
    def asset_library(project_id: UUID, owner: UUID = Depends(current_user)):
        from workers.ai_editor.sounds import LocalSoundLibrary
        from workers.ai_editor.templates import describe_templates

        with sessions() as session:
            project = owned_project(session, project_id, owner)
            entries = [
                library_entry(row)
                for row in session.scalars(
                    select(MediaArtifact).where(
                        MediaArtifact.project_id == project.id,
                        (MediaArtifact.kind == "EXTERNAL_ASSET")
                        | MediaArtifact.kind.like("BRAND_ASSET_%"),
                    ).order_by(MediaArtifact.created_at.desc()).limit(200)
                )
            ]
            for music in session.scalars(
                select(MusicAsset).where(MusicAsset.project_id == project.id).limit(50)
            ):
                meta = music.media_metadata or {}
                entries.append({
                    "id": str(music.id), "type": "music", "source": "project",
                    "content_url": f"/v1/music-assets/{music.id}/content",
                    "origin": meta.get("origin", "upload local"),
                    "license": meta.get("license", "declared_authorized"),
                    "author": meta.get("author"), "tags": sorted(
                        str(v) for v in (meta.get("tags") or {}).values() if isinstance(v, str)
                    )[:8] if isinstance(meta.get("tags"), dict) else [],
                    "duration_us": music.duration_us, "width": None, "height": None,
                    "orientation": None, "sha256": music.checksum, "bytes": music.bytes,
                    "authorization_declared": meta.get("authorization_declared") is True,
                })
        builtin = []
        library = LocalSoundLibrary(settings.sfx_library_root)
        for name in ("soft_impact", "click", "whoosh"):
            sound = library.resolve(name)  # Verifies license, hash and WAV bounds.
            if sound is not None:
                builtin.append({**sound.attribution, "id": f"sfx:{name}", "type": "sfx",
                                "source": "builtin", "name": name})
        builtin.extend({"id": f"font:{f['file']}", "type": "font", "source": "builtin",
                        "name": f["name"], "license": "Bitstream Vera / DejaVu (livre)" if f["file"].startswith("DejaVu") else "SIL Open Font License 1.1",
                        "origin": "fonte empacotada e verificada por SHA-256"}
                       for f in BUILTIN_FONTS)
        builtin.extend({"id": f"template:{t['category']}", "type": "template",
                        "source": "builtin", "name": t["label"], "license": "owned",
                        "origin": "templates editoriais do Studio"}
                       for t in describe_templates()["templates"])
        from workers.advanced.color import _GAINS

        builtin.extend({"id": f"lut:{name}", "type": "lut", "source": "builtin", "name": name,
                        "license": "owned", "origin": "LUT gerada localmente via OCIO"}
                       for name in _GAINS)
        missing = [e["id"] for e in entries if not e.get("license")]
        return {"version": "asset-library-v1", "assets": entries, "builtin": builtin,
                "missing_license": missing}

