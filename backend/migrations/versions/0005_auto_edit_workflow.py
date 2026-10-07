"""Track opt-in sequential AI edits without changing the generation job state."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_auto_edit_workflow"
down_revision = "0004_deletion_operations"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("processing_jobs", sa.Column("auto_edit_status", sa.String(24), nullable=True))
    op.add_column(
        "processing_jobs",
        sa.Column(
            "auto_edit_data",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
            server_default="{}",
        ),
    )
    op.create_index(
        "ix_jobs_auto_edit_status_updated", "processing_jobs", ["auto_edit_status", "updated_at"]
    )


def downgrade():
    op.drop_index("ix_jobs_auto_edit_status_updated", table_name="processing_jobs")
    op.drop_column("processing_jobs", "auto_edit_data")
    op.drop_column("processing_jobs", "auto_edit_status")
