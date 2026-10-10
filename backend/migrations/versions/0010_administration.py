"""Audited administration and explicit marketing consent; no campaigns are enabled or seeded."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010_administration"
down_revision = "0009_commercial"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("subscription_history",
        sa.Column("subscription_id", sa.String(100), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(30), nullable=False))
    op.create_index("ix_subscription_history_user_id", "subscription_history", ["user_id"])
    op.create_table("admin_audit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("target_id", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("project_id", sa.Uuid()),
        sa.Column("action", sa.String(60), nullable=False),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("details", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_admin_audit_events_actor_id", "admin_audit_events", ["actor_id"])
    op.create_index("ix_admin_audit_events_occurred_at", "admin_audit_events", ["occurred_at"])
    op.create_table("account_activity",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_account_activity_last_seen_at", "account_activity", ["last_seen_at"])
    op.create_table("marketing_preferences",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("email_consent", sa.Boolean(), nullable=False),
        sa.Column("analytics_consent", sa.Boolean(), nullable=False),
        sa.Column("consented_at", sa.DateTime(timezone=True)),
        sa.Column("unsubscribed_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))
    op.create_table("marketing_campaigns",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(100), nullable=False),
        sa.Column("subject", sa.String(120), nullable=False),
        sa.Column("body", sa.String(2000), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("inactivity_days", sa.Integer(), nullable=False),
        sa.Column("discount_percent", sa.Integer(), nullable=False),
        sa.Column("validity_days", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("inactivity_days BETWEEN 1 AND 365", name="ck_campaign_inactivity"),
        sa.CheckConstraint("discount_percent BETWEEN 1 AND 80", name="ck_campaign_discount"),
        sa.CheckConstraint("validity_days BETWEEN 1 AND 30", name="ck_campaign_validity"))
    op.create_table("reengagement_offers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("campaign_id", sa.Uuid(), sa.ForeignKey("marketing_campaigns.id"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("promotion_id", sa.String(100)),
        sa.Column("promotion_code", sa.String(100)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("queued_at", sa.DateTime(timezone=True)),
        sa.Column("opened_at", sa.DateTime(timezone=True)),
        sa.Column("clicked_at", sa.DateTime(timezone=True)),
        sa.Column("converted_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('pending','queued','revoked','failed')", name="ck_offer_status"))
    op.create_index("uq_offer_campaign_user", "reengagement_offers", ["campaign_id", "user_id"], unique=True)
    op.create_index("ix_reengagement_offers_campaign_id", "reengagement_offers", ["campaign_id"])
    op.create_index("ix_reengagement_offers_user_id", "reengagement_offers", ["user_id"])
    op.create_table("visit_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("visitor_hash", sa.String(64), nullable=False),
        sa.Column("day", sa.String(10), nullable=False),
        sa.Column("event", sa.String(16), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("event IN ('visit','pricing','checkout')", name="ck_visit_event"))
    op.create_index("uq_visit_day_event", "visit_events", ["visitor_hash", "day", "event"], unique=True)
    op.create_index("ix_visit_events_occurred_at", "visit_events", ["occurred_at"])


def downgrade():
    for name in ("visit_events", "reengagement_offers", "marketing_campaigns", "marketing_preferences", "account_activity", "admin_audit_events", "subscription_history"):
        op.drop_table(name)
