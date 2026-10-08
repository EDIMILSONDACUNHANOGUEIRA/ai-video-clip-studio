"""Durable phase-one state. No media or credentials are stored in these rows."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Keep aware UTC timestamps, including SQLite's timezone-free test values."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Audit timestamps must include a timezone")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


JSON_DOCUMENT = JSON().with_variant(JSONB(), "postgresql")


class User(Base):
    """The local operator, or an account in cloud mode (docs/CLOUD_MODE.md). Only a salted scrypt
    hash of the password is kept; the local operator has neither email nor password."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint("role IN ('user', 'admin')", name="ck_users_role"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    local_code: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    role: Mapped[str] = mapped_column(String(16), default="user", server_default="user")
    disabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # docs/ACCOUNTS.md: an account registered on the site processes videos only after the email is
    # confirmed. Raising session_epoch (new password, new email) ends every session issued before.
    email_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    session_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Which version of the Terms and Privacy Policy the person accepted at registration, and when the
    # person asked for the account to be deleted (the account is disabled at once, then purged).
    terms_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    terms_accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    deletion_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (CheckConstraint("length(title) > 0", name="ck_projects_title"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    platform: Mapped[str] = mapped_column(String(40), default="REELS")
    duration_preset: Mapped[str] = mapped_column(String(40), default="AUTO")
    style: Mapped[str] = mapped_column(String(40), default="MINIMAL")
    config: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )


class Video(Base):
    __tablename__ = "videos"
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="uq_videos_id_project"),
        CheckConstraint("bytes >= 0", name="ck_videos_bytes"),
        CheckConstraint("length(checksum) = 64", name="ck_videos_checksum"),
        CheckConstraint("duration_us IS NULL OR duration_us > 0", name="ck_videos_duration"),
        CheckConstraint("status IN ('QUARANTINED','READY','FAILED')", name="ck_videos_status"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("projects.id"), index=True)
    storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    checksum: Mapped[str] = mapped_column(String(64))
    bytes: Mapped[int] = mapped_column(BigInteger)
    mime_type: Mapped[str] = mapped_column(String(100))
    original_name: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(24), default="QUARANTINED")
    duration_us: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    media_metadata: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )


class ProcessingJob(Base):
    __tablename__ = "processing_jobs"
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="uq_jobs_id_project"),
        UniqueConstraint(
            "owner_id", "idempotency_route", "idempotency_key", name="uq_jobs_idempotency"
        ),
        ForeignKeyConstraint(
            ["video_id", "project_id"],
            ["videos.id", "videos.project_id"],
            name="fk_jobs_video_project",
        ),
        CheckConstraint("progress >= 0 AND progress <= 100", name="ck_jobs_progress"),
        CheckConstraint("attempts >= 0", name="ck_jobs_attempts"),
        CheckConstraint("event_sequence >= 0", name="ck_jobs_event_sequence"),
        CheckConstraint(
            "status IN ('PENDING','DOWNLOADING','TRANSCRIBING','ANALYZING','SELECTING','EDITING','RENDERING','COMPLETED','FAILED')",
            name="ck_jobs_status",
        ),
        Index("ix_jobs_status_updated", "status", "updated_at"),
        Index("ix_jobs_auto_edit_status_updated", "auto_edit_status", "updated_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("projects.id"), index=True)
    video_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    owner_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    idempotency_route: Mapped[str] = mapped_column(String(80), default="CREATE_PROCESSING_JOB")
    idempotency_key: Mapped[str] = mapped_column(String(128))
    payload_hash: Mapped[str] = mapped_column(String(64))
    configuration: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT, default=dict, server_default="{}"
    )
    auto_edit_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    auto_edit_data: Mapped[dict[str, Any]] = mapped_column(
        JSON_DOCUMENT, default=dict, server_default="{}"
    )
    status: Mapped[str] = mapped_column(String(24), default="PENDING")
    stage: Mapped[str] = mapped_column(String(80), default="MEDIA_PROCESSING")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    event_sequence: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(512), nullable=True)
    available_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )


class JobStep(Base):
    __tablename__ = "job_steps"
    __table_args__ = (
        UniqueConstraint("job_id", "stage", name="uq_job_steps_job_stage"),
        CheckConstraint("attempts >= 0", name="ck_job_steps_attempts"),
        CheckConstraint(
            "status IN ('PENDING','RUNNING','COMPLETED','FAILED')", name="ck_job_steps_status"
        ),
        CheckConstraint(
            "(status = 'RUNNING' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status <> 'RUNNING' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_job_steps_lease",
        ),
        Index("ix_job_steps_status_lease", "status", "lease_expires_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("processing_jobs.id"), index=True)
    stage: Mapped[str] = mapped_column(String(80), default="MEDIA_PROCESSING")
    status: Mapped[str] = mapped_column(String(24), default="PENDING")
    lease_token: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    checkpoint: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    workspace_keys: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT, default=list, server_default="[]"
    )
    active_tokens: Mapped[list[str]] = mapped_column(
        JSON_DOCUMENT, default=list, server_default="[]"
    )


class JobEvent(Base):
    __tablename__ = "job_events"
    __table_args__ = (UniqueConstraint("job_id", "sequence", name="uq_job_events_sequence"),)
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("processing_jobs.id"), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(24))
    stage: Mapped[str] = mapped_column(String(80))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_outbox_attempts"),
        CheckConstraint("status IN ('PENDING','CLAIMED','PUBLISHED')", name="ck_outbox_status"),
        CheckConstraint(
            "(status = 'CLAIMED' AND claim_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status <> 'CLAIMED' AND claim_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_outbox_lease",
        ),
        Index("ix_outbox_status_next", "status", "next_attempt_at"),
        Index("ix_outbox_status_lease", "status", "lease_expires_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("processing_jobs.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40), default="PROCESS_JOB")
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    status: Mapped[str] = mapped_column(String(24), default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    claim_token: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )


class MediaArtifact(Base):
    __tablename__ = "media_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "project_id"],
            ["processing_jobs.id", "processing_jobs.project_id"],
            name="fk_artifacts_job_project",
        ),
        UniqueConstraint("job_id", "kind", name="uq_artifacts_job_kind"),
        CheckConstraint("bytes > 0", name="ck_artifacts_bytes"),
        CheckConstraint("length(checksum) = 64", name="ck_artifacts_checksum"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(Uuid, index=True)
    project_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    storage_key: Mapped[str] = mapped_column(String(512), unique=True)
    checksum: Mapped[str] = mapped_column(String(64))
    bytes: Mapped[int] = mapped_column(BigInteger)
    mime_type: Mapped[str] = mapped_column(String(100))
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, server_default=func.now()
    )
