"""Immutable project-scoped music uploads; authorization is a declaration."""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from .entities import JSON_DOCUMENT, Base, UTCDateTime


class MusicAsset(Base):
    __tablename__ = "music_assets"
    __table_args__ = (
        CheckConstraint("bytes >= 0", name="ck_music_bytes"),
        CheckConstraint("length(checksum) = 64", name="ck_music_checksum"),
        CheckConstraint(
            "duration_us IS NULL OR (duration_us > 0 AND duration_us <= 600000000)",
            name="ck_music_duration",
        ),
        CheckConstraint("status IN ('QUARANTINED','READY','FAILED')", name="ck_music_status"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("projects.id"), index=True)
    storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    checksum: Mapped[str] = mapped_column(String(64))
    bytes: Mapped[int] = mapped_column(BigInteger)
    mime_type: Mapped[str] = mapped_column(String(100))
    original_name: Mapped[str] = mapped_column(String(180))
    status: Mapped[str] = mapped_column(String(24), default="QUARANTINED")
    duration_us: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    media_metadata: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[Any] = mapped_column(UTCDateTime, server_default=func.now())
