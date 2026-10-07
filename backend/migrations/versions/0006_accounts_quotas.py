"""Accounts (cloud mode), plans, per-account quotas and usage records.

Existing rows are untouched: the new user columns are empty for the local operator (no email, no
password, role "user", enabled). The two seeded plans are the only rows written; downgrade removes
exactly what upgrade added.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_accounts_quotas"
down_revision = "0005_auto_edit_workflow"
branch_labels = None
depends_on = None

GIB = 1024**3


def upgrade():
    # Batch mode: plain ALTERs on PostgreSQL, copy-and-move on SQLite (used by migration tests).
    with op.batch_alter_table("users") as users:
        users.add_column(sa.Column("email", sa.String(320), nullable=True))
        users.add_column(sa.Column("password_hash", sa.String(255), nullable=True))
        users.add_column(sa.Column("role", sa.String(16), nullable=False, server_default="user"))
        users.add_column(sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.false()))
        users.create_unique_constraint("uq_users_email", ["email"])
        users.create_check_constraint("ck_users_role", "role IN ('user', 'admin')")
    plans = op.create_table(
        "plans",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("storage_bytes", sa.BigInteger(), nullable=True),
        sa.Column("cpu_render_seconds", sa.BigInteger(), nullable=True),
        sa.Column("gpu_seconds", sa.BigInteger(), nullable=True),
        sa.Column("generative_jobs", sa.Integer(), nullable=True),
        sa.Column("period_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("period_days BETWEEN 1 AND 366", name="ck_plans_period"),
    )
    op.create_table(
        "user_quotas",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("plan_id", sa.String(40), sa.ForeignKey("plans.id"), nullable=False),
        sa.Column("storage_bytes", sa.BigInteger(), nullable=True),
        sa.Column("cpu_render_seconds", sa.BigInteger(), nullable=True),
        sa.Column("gpu_seconds", sa.BigInteger(), nullable=True),
        sa.Column("generative_jobs", sa.Integer(), nullable=True),
        sa.Column("period_started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "usage_records",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("unit", sa.String(10), nullable=False),
        sa.Column("details", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False,
                  server_default="{}"),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('cpu_render', 'gpu', 'generative')", name="ck_usage_records_kind"),
        sa.CheckConstraint("amount >= 0", name="ck_usage_records_amount"),
    )
    op.create_index("ix_usage_records_user_kind_time", "usage_records", ["user_id", "kind", "recorded_at"])
    # "local" never limits the operator; "free" is the example plan of the migration prompt.
    op.bulk_insert(plans, [
        {"id": "local", "title": "Local (sem limites)", "storage_bytes": None, "cpu_render_seconds": None,
         "gpu_seconds": None, "generative_jobs": None, "period_days": 30},
        {"id": "free", "title": "Gratuito", "storage_bytes": 5 * GIB, "cpu_render_seconds": 60 * 60,
         "gpu_seconds": 10 * 60, "generative_jobs": 3, "period_days": 30},
    ])


def downgrade():
    op.drop_index("ix_usage_records_user_kind_time", table_name="usage_records")
    op.drop_table("usage_records")
    op.drop_table("user_quotas")
    op.drop_table("plans")
    with op.batch_alter_table("users") as users:
        users.drop_constraint("ck_users_role", type_="check")
        users.drop_constraint("uq_users_email", type_="unique")
        users.drop_column("disabled")
        users.drop_column("role")
        users.drop_column("password_hash")
        users.drop_column("email")
