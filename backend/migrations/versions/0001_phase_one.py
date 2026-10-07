"""Initial phase-one tables, integrity constraints and queue indexes.

Revision ID: 0001_phase_one
Revises: None
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_phase_one"
down_revision = None
branch_labels = None
depends_on = None

JSON_DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def audit(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("local_code", sa.String(100), nullable=False),
        audit("created_at"),
        sa.UniqueConstraint("local_code"),
    )
    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("platform", sa.String(40), nullable=False),
        sa.Column("duration_preset", sa.String(40), nullable=False),
        sa.Column("style", sa.String(40), nullable=False),
        sa.Column("config", JSON_DOCUMENT, nullable=False),
        audit("created_at"),
        sa.CheckConstraint("length(title) > 0", name="ck_projects_title"),
    )
    op.create_index("ix_projects_user_id", "projects", ["user_id"])
    op.create_table(
        "videos",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("original_name", sa.String(255), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("duration_us", sa.BigInteger(), nullable=True),
        sa.Column("media_metadata", JSON_DOCUMENT, nullable=False),
        sa.Column("error_code", sa.String(80), nullable=True),
        audit("created_at"),
        sa.UniqueConstraint("storage_key"),
        sa.UniqueConstraint("id", "project_id", name="uq_videos_id_project"),
        sa.CheckConstraint("bytes >= 0", name="ck_videos_bytes"),
        sa.CheckConstraint("length(checksum) = 64", name="ck_videos_checksum"),
        sa.CheckConstraint("duration_us IS NULL OR duration_us > 0", name="ck_videos_duration"),
        sa.CheckConstraint("status IN ('QUARANTINED','READY','FAILED')", name="ck_videos_status"),
    )
    op.create_index("ix_videos_project_id", "videos", ["project_id"])
    op.create_table(
        "processing_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("video_id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("idempotency_route", sa.String(80), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("stage", sa.String(80), nullable=False),
        sa.Column("progress", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("event_sequence", sa.Integer(), nullable=False),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("error_message", sa.String(512), nullable=True),
        audit("available_at"),
        audit("created_at"),
        audit("updated_at"),
        sa.UniqueConstraint("id", "project_id", name="uq_jobs_id_project"),
        sa.UniqueConstraint(
            "owner_id", "idempotency_route", "idempotency_key", name="uq_jobs_idempotency"
        ),
        sa.ForeignKeyConstraint(
            ["video_id", "project_id"],
            ["videos.id", "videos.project_id"],
            name="fk_jobs_video_project",
        ),
        sa.CheckConstraint("progress >= 0 AND progress <= 100", name="ck_jobs_progress"),
        sa.CheckConstraint("attempts >= 0", name="ck_jobs_attempts"),
        sa.CheckConstraint("event_sequence >= 0", name="ck_jobs_event_sequence"),
        sa.CheckConstraint(
            "status IN ('PENDING','DOWNLOADING','TRANSCRIBING','ANALYZING','SELECTING','EDITING','RENDERING','COMPLETED','FAILED')",
            name="ck_jobs_status",
        ),
    )
    for column in ("project_id", "video_id", "owner_id"):
        op.create_index(f"ix_processing_jobs_{column}", "processing_jobs", [column])
    op.create_index("ix_jobs_status_updated", "processing_jobs", ["status", "updated_at"])
    op.create_table(
        "job_steps",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("processing_jobs.id"), nullable=False),
        sa.Column("stage", sa.String(80), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("checkpoint", JSON_DOCUMENT, nullable=False),
        sa.UniqueConstraint("job_id", "stage", name="uq_job_steps_job_stage"),
        sa.CheckConstraint("attempts >= 0", name="ck_job_steps_attempts"),
        sa.CheckConstraint(
            "status IN ('PENDING','RUNNING','COMPLETED','FAILED')", name="ck_job_steps_status"
        ),
        sa.CheckConstraint(
            "(status = 'RUNNING' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status <> 'RUNNING' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_job_steps_lease",
        ),
    )
    op.create_index("ix_job_steps_job_id", "job_steps", ["job_id"])
    op.create_index("ix_job_steps_status_lease", "job_steps", ["status", "lease_expires_at"])
    op.create_table(
        "job_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("processing_jobs.id"), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(80), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("stage", sa.String(80), nullable=False),
        sa.Column("payload", JSON_DOCUMENT, nullable=False),
        audit("created_at"),
        sa.UniqueConstraint("job_id", "sequence", name="uq_job_events_sequence"),
    )
    op.create_index("ix_job_events_job_id", "job_events", ["job_id"])
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("processing_jobs.id"), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("claim_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        audit("next_attempt_at"),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(80), nullable=True),
        audit("created_at"),
        sa.UniqueConstraint("idempotency_key"),
        sa.CheckConstraint("attempts >= 0", name="ck_outbox_attempts"),
        sa.CheckConstraint("status IN ('PENDING','CLAIMED','PUBLISHED')", name="ck_outbox_status"),
        sa.CheckConstraint(
            "(status = 'CLAIMED' AND claim_token IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status <> 'CLAIMED' AND claim_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_outbox_lease",
        ),
    )
    op.create_index("ix_outbox_events_job_id", "outbox_events", ["job_id"])
    op.create_index("ix_outbox_status_next", "outbox_events", ["status", "next_attempt_at"])
    op.create_index("ix_outbox_status_lease", "outbox_events", ["status", "lease_expires_at"])
    op.create_table(
        "media_artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("metadata_json", JSON_DOCUMENT, nullable=False),
        audit("created_at"),
        sa.UniqueConstraint("storage_key"),
        sa.UniqueConstraint("job_id", "kind", name="uq_artifacts_job_kind"),
        sa.ForeignKeyConstraint(
            ["job_id", "project_id"],
            ["processing_jobs.id", "processing_jobs.project_id"],
            name="fk_artifacts_job_project",
        ),
        sa.CheckConstraint("bytes > 0", name="ck_artifacts_bytes"),
        sa.CheckConstraint("length(checksum) = 64", name="ck_artifacts_checksum"),
    )
    op.create_index("ix_media_artifacts_job_id", "media_artifacts", ["job_id"])
    op.create_index("ix_media_artifacts_project_id", "media_artifacts", ["project_id"])


def downgrade() -> None:
    # Executed only by an explicit Alembic downgrade command, never by the app.
    for table in (
        "media_artifacts",
        "outbox_events",
        "job_events",
        "job_steps",
        "processing_jobs",
        "videos",
        "projects",
        "users",
    ):
        op.drop_table(table)
