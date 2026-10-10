"""Audited administration and consent-based first-party campaign records."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.entities import JSON_DOCUMENT, Base, UTCDateTime, utcnow


class AdminAuditEvent(Base):
    __tablename__ = "admin_audit_events"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    actor_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    target_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("users.id"), nullable=True)
    project_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    action: Mapped[str] = mapped_column(String(60))
    reason: Mapped[str] = mapped_column(String(300))
    details: Mapped[dict] = mapped_column(JSON_DOCUMENT, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class AccountActivity(Base):
    __tablename__ = "account_activity"
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)


class SubscriptionHistory(Base):
    __tablename__ = "subscription_history"
    subscription_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), index=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(30))


class MarketingPreference(Base):
    __tablename__ = "marketing_preferences"
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    email_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    analytics_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    consented_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    unsubscribed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class MarketingCampaign(Base):
    __tablename__ = "marketing_campaigns"
    __table_args__ = (
        CheckConstraint("inactivity_days BETWEEN 1 AND 365", name="ck_campaign_inactivity"),
        CheckConstraint("discount_percent BETWEEN 1 AND 80", name="ck_campaign_discount"),
        CheckConstraint("validity_days BETWEEN 1 AND 30", name="ck_campaign_validity"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    title: Mapped[str] = mapped_column(String(100))
    subject: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(String(2000))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    inactivity_days: Mapped[int] = mapped_column(Integer, default=14)
    discount_percent: Mapped[int] = mapped_column(Integer, default=30)
    validity_days: Mapped[int] = mapped_column(Integer, default=7)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ReengagementOffer(Base):
    __tablename__ = "reengagement_offers"
    __table_args__ = (
        # One offer per account and campaign, including retries and simultaneous schedulers.
        Index("uq_offer_campaign_user", "campaign_id", "user_id", unique=True),
        CheckConstraint("status IN ('pending','queued','revoked','failed')", name="ck_offer_status"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    campaign_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("marketing_campaigns.id"), index=True)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    promotion_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    promotion_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    queued_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    opened_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    clicked_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    converted_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class VisitEvent(Base):
    __tablename__ = "visit_events"
    __table_args__ = (
        CheckConstraint("event IN ('visit','pricing','checkout')", name="ck_visit_event"),
        Index("uq_visit_day_event", "visitor_hash", "day", "event", unique=True),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    # A daily HMAC of a browser-generated random id: never IP, email or user-agent.
    visitor_hash: Mapped[str] = mapped_column(String(64))
    day: Mapped[str] = mapped_column(String(10))
    event: Mapped[str] = mapped_column(String(16))
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
