"""Validation of uploaded music on the ``cpu-light`` worker: integrity, probe, full decode and a
rhythm sample. Moved out of the API so the internet-facing service never parses media."""

import hashlib
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from backend.core.database import make_engine, make_session_factory
from backend.core.errors import DomainError
from backend.models import MusicAsset, Project
from backend.services.music_validation import signal_validated
from storage import create_storage
from workers.rendering.media import FFmpegRunner, MediaError
from workers.rendering.music import inspect_music

KEPT_METADATA = {"authorization_declared", "upload_complete", "editorial_tags"}


class MusicValidationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    asset_id: UUID


def _sha256(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_music_asset(
    asset_id, settings, *, session_factory=None, storage=None, runner=None, notify=signal_validated
):
    """Decide READY or FAILED once; anything already decided, deleted or still uploading is left
    untouched, so a redelivered message is harmless."""
    engine = None
    identifier = UUID(str(asset_id))
    try:
        if session_factory is None:
            engine = make_engine(settings.database_url.get_secret_value())
            session_factory = make_session_factory(engine, settings=settings)
        with session_factory() as session:
            asset = session.get(MusicAsset, identifier)
            if (
                asset is None
                or asset.status != "QUARANTINED"
                or not asset.media_metadata.get("upload_complete")
            ):
                return None
            key, checksum = asset.storage_key, asset.checksum
        storage = storage or create_storage(settings)
        runner = runner or FFmpegRunner(
            settings.ffmpeg_path, settings.ffprobe_path, min(30, settings.media_timeout_seconds)
        )
        metadata, failure = None, None
        try:
            with runner.total_budget():
                with storage.stage(key) as staged:
                    if _sha256(staged) != checksum:
                        raise MediaError("MUSIC_INTEGRITY", "O arquivo da música mudou depois do envio.")
                    metadata = inspect_music(staged, runner)
        except MediaError as exc:
            failure = (exc.code, exc.message)
        except (FileNotFoundError, DomainError):
            failure = ("MUSIC_MISSING", "A música enviada não foi encontrada.")
        except Exception:  # noqa: BLE001 - recorded as a failed validation, never as READY
            failure = ("MUSIC_VALIDATION_FAILED", "Não foi possível validar a música.")
        with session_factory.begin() as session:
            asset = session.scalar(
                select(MusicAsset).where(MusicAsset.id == identifier).with_for_update()
            )
            if asset is None or asset.status != "QUARANTINED":
                return None
            project = session.get(Project, asset.project_id)
            if project is None or project.config.get("deletion_pending"):
                return None
            kept = {k: v for k, v in asset.media_metadata.items() if k in KEPT_METADATA}
            if failure is None:
                asset.duration_us, asset.status = metadata["duration_us"], "READY"
                asset.media_metadata = metadata | kept
            else:
                asset.status, asset.error_code = "FAILED", failure[0]
                asset.media_metadata = kept | {"validation_error": failure[1][:200]}
            status = asset.status
        notify(settings, identifier)
        return status
    finally:
        if engine is not None:
            engine.dispose()
