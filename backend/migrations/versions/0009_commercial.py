"""Optional commercial state; no historic media policy or prices are inserted."""

import sqlalchemy as sa
from alembic import op

revision = "0009_commercial"
down_revision = "0008_account_lifecycle"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "billing_accounts",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("customer_id", sa.String(100), unique=True),
        sa.Column("subscription_id", sa.String(100), unique=True),
        sa.Column("pending_checkout_id", sa.String(100)),
        sa.Column("pending_checkout_plan", sa.String(40)),
        sa.Column("plan_id", sa.String(40), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("current_period_start", sa.DateTime(timezone=True)),
        sa.Column("current_period_end", sa.DateTime(timezone=True)),
        sa.Column("cancel_at_period_end", sa.Boolean(), nullable=False),
        sa.Column("amount_cents", sa.BigInteger()),
        sa.Column("currency", sa.String(3)),
        sa.Column("billing_interval", sa.String(10)),
        sa.Column("interval_count", sa.BigInteger()),
        sa.Column("provider_updated_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "billing_events",
        sa.Column("event_id", sa.String(100), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("amount_cents", sa.BigInteger()),
        sa.Column("currency", sa.String(3)),
        sa.Column("outcome", sa.String(30), nullable=False),
        sa.Column("resource_id", sa.String(100)),
    )
    op.create_index("ix_billing_events_owner_id", "billing_events", ["owner_id"])
    op.create_index("ix_billing_events_resource_id", "billing_events", ["resource_id"])
    op.create_table(
        "retained_objects",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("storage_key", sa.String(512), unique=True, nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("mime_type", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("notified_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.CheckConstraint("kind IN ('source','edit','bundle')", name="ck_retained_objects_kind"),
        sa.CheckConstraint("bytes >= 0", name="ck_retained_objects_bytes"),
    )
    op.create_index("ix_retained_objects_owner_id", "retained_objects", ["owner_id"])
    op.create_index("ix_retained_objects_project_id", "retained_objects", ["project_id"])
    op.create_index(
        "ix_retained_objects_expiration", "retained_objects", ["deleted_at", "expires_at"]
    )


def downgrade():
    op.drop_table("retained_objects")
    op.drop_table("billing_events")
    op.drop_table("billing_accounts")
