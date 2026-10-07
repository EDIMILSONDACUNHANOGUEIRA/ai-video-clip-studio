"""Add project-scoped music without altering previous revisions or media."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_music_assets"
down_revision = "0002_editorial"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "music_assets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("original_name", sa.String(180), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("duration_us", sa.BigInteger(), nullable=True),
        sa.Column(
            "media_metadata",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("bytes >= 0", name="ck_music_bytes"),
        sa.CheckConstraint("length(checksum) = 64", name="ck_music_checksum"),
        sa.CheckConstraint(
            "duration_us IS NULL OR (duration_us > 0 AND duration_us <= 600000000)",
            name="ck_music_duration",
        ),
        sa.CheckConstraint("status IN ('QUARANTINED','READY','FAILED')", name="ck_music_status"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("storage_key"),
    )
    op.create_index("ix_music_assets_project_id", "music_assets", ["project_id"])


def downgrade():
    raise RuntimeError("Destructive downgrade requires an explicit data preservation plan")
