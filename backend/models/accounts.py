"""Plans, per-account quotas and usage records (docs/CLOUD_MODE.md). There is no billing here: the
limits are checked before work is queued and the records say what each account used."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.entities import JSON_DOCUMENT, Base, UTCDateTime, utcnow

USAGE_KINDS = ("cpu_render", "gpu", "generative")


class Plan(Base):
    """Limits per period; ``None`` means unlimited."""

    __tablename__ = "plans"
    __table_args__ = (CheckConstraint("period_days BETWEEN 1 AND 366", name="ck_plans_period"),)
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    title: Mapped[str] = mapped_column(String(80))
    storage_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cpu_render_seconds: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    gpu_seconds: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    generative_jobs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    period_days: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, server_default=func.now())


class UserQuota(Base):
    """The plan of one account, optional per-account overrides and the start of its period."""

    __tablename__ = "user_quotas"
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"), primary_key=True)
    plan_id: Mapped[str] = mapped_column(String(40), ForeignKey("plans.id"))
    storage_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cpu_render_seconds: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    gpu_seconds: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    generative_jobs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    period_started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, server_default=func.now())


class UsageRecord(Base):
    """One measured use. Project and job ids are kept as plain values so the audit trail survives
    the deletion of the project."""

    __tablename__ = "usage_records"
    __table_args__ = (
        CheckConstraint("kind IN ('cpu_render', 'gpu', 'generative')", name="ck_usage_records_kind"),
        CheckConstraint("amount >= 0", name="ck_usage_records_amount"),
        Index("ix_usage_records_user_kind_time", "user_id", "kind", "recorded_at"),
    )
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("users.id"))
    project_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    job_id: Mapped[UUID | None] = mapped_column(Uuid, nullable=True)
    kind: Mapped[str] = mapped_column(String(20))
    amount: Mapped[int] = mapped_column(BigInteger)
    unit: Mapped[str] = mapped_column(String(10))
    details: Mapped[dict[str, Any]] = mapped_column(JSON_DOCUMENT, default=dict, server_default="{}")
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, server_default=func.now())
