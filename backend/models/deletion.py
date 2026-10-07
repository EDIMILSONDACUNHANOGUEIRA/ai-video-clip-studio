"""Durable ownership-scoped deletion manifests survive filesystem/DB failures."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from .entities import JSON_DOCUMENT, Base, UTCDateTime, utcnow


class DeletionOperation(Base):
    __tablename__ = "deletion_operations"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    project_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    target_id: Mapped[UUID] = mapped_column(Uuid)
    scope: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(24), default="PREVIEW")
    manifest: Mapped[dict] = mapped_column(JSON_DOCUMENT)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
