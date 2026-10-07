"""Persist confirmed deletion manifests without cascading personal media."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_deletion_operations"
down_revision = "0003_music_assets"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "job_steps",
        sa.Column(
            "active_tokens",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
            server_default="[]",
        ),
    )
    op.add_column(
        "job_steps",
        sa.Column(
            "workspace_keys",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
            server_default="[]",
        ),
    )
    op.create_table(
        "deletion_operations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column(
            "manifest", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_deletion_operations_owner_id", "deletion_operations", ["owner_id"])
    op.create_index("ix_deletion_operations_project_id", "deletion_operations", ["project_id"])


def downgrade():
    # Schema rollback deliberately does not delete media files.
    op.drop_table("deletion_operations")
    op.drop_column("job_steps", "workspace_keys")
    op.drop_column("job_steps", "active_tokens")
