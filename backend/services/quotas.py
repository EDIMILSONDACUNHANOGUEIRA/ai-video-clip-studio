"""Plan limits and usage (docs/CLOUD_MODE.md).

Local mode is never limited. In cloud mode each limit is checked inside the transaction that
admits the work, after the caller locked the owner's row, so two requests cannot both take the
last unit. Usage is recorded when work completes, in the same transaction as the result, so a
retried attempt is never counted twice. There is no billing here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select

from backend.core.errors import DomainError
from backend.models import (
    MediaArtifact,
    MusicAsset,
    Plan,
    Project,
    UsageRecord,
    User,
    UserQuota,
    Video,
    utcnow,
)

LIMITS = ("storage_bytes", "cpu_render_seconds", "gpu_seconds", "generative_jobs")
KIND_OF = {"cpu_render_seconds": "cpu_render", "gpu_seconds": "gpu", "generative_jobs": "generative"}
UNITS = {"cpu_render": "seconds", "gpu": "seconds", "generative": "jobs"}
MESSAGES = {
    "storage_bytes": "O armazenamento do seu plano está cheio. Exclua projetos ou fale com o administrador.",
    "cpu_render_seconds": "Os minutos de renderização do seu plano acabaram neste período.",
    "gpu_seconds": "Os minutos de GPU do seu plano acabaram neste período.",
    "generative_jobs": "As gerações com IA do seu plano acabaram neste período.",
}
LOCAL_PLAN = {"plan": "local", "title": "Local (sem limites)", **dict.fromkeys(LIMITS)}


def _period(anchor: datetime, days: int, now: datetime) -> tuple[datetime, datetime]:
    length = timedelta(days=days)
    start = anchor + length * max(0, (now - anchor) // length)
    return start, start + length


def limits(session, settings, user_id: UUID, *, now: datetime | None = None) -> dict:
    """The account's plan with overrides applied and the current period (``None`` = unlimited)."""
    if not settings.is_cloud:
        return {**LOCAL_PLAN, "period_start": None, "period_end": None}
    owner = session.get(User, user_id)
    if owner is not None and owner.role == "admin":
        return {**LOCAL_PLAN, "plan": "admin", "title": "Administrador (sem limites)",
                "period_start": None, "period_end": None}
    quota = session.get(UserQuota, user_id)
    plan_id = quota.plan_id if quota else settings.default_plan
    if getattr(settings, "commercial_enabled", False):
        from backend.models.commercial import BillingAccount

        account = session.get(BillingAccount, user_id)
        if account and account.subscription_id and account.status not in {"free", "canceled", "incomplete_expired"}:
            # A missing webhook cannot extend a paid period forever. Administrative grants are
            # independent when there is no active provider-managed subscription.
            plan_id = account.plan_id if (account.status == "active" and account.current_period_end
                       and account.current_period_end > (now or utcnow())) else "free"
    plan = session.get(Plan, plan_id)
    if plan is None:
        raise DomainError("PLAN_UNAVAILABLE", "O plano desta conta não está configurado.", 503)
    values = {field: getattr(quota, field) if quota is not None and getattr(quota, field) is not None
              else getattr(plan, field) for field in LIMITS}
    anchor = quota.period_started_at if quota is not None else session.get(User, user_id).created_at
    start, end = _period(anchor, plan.period_days, now or utcnow())
    return {"plan": plan.id, "title": plan.title, **values, "period_start": start, "period_end": end}


def storage_bytes(session, user_id: UUID) -> int:
    from backend.models.commercial import RetainedObject

    total = 0
    for model in (Video, MusicAsset, MediaArtifact):
        total += session.scalar(
            select(func.coalesce(func.sum(model.bytes), 0)).join(Project, model.project_id == Project.id)
            .outerjoin(RetainedObject, model.storage_key == RetainedObject.storage_key)
            .where(Project.user_id == user_id, RetainedObject.deleted_at.is_(None))) or 0
    return int(total)


def usage(session, user_id: UUID, since: datetime | None) -> dict:
    used = {"storage_bytes": storage_bytes(session, user_id)}
    for field, kind in KIND_OF.items():
        query = select(func.coalesce(func.sum(UsageRecord.amount), 0)).where(
            UsageRecord.user_id == user_id, UsageRecord.kind == kind)
        if since is not None:
            query = query.where(UsageRecord.recorded_at >= since)
        used[field] = int(session.scalar(query) or 0)
    return used


def require(session, settings, user_id: UUID, field: str, amount: int = 1) -> None:
    """Raise ``QUOTA_EXCEEDED`` when ``amount`` more would pass the limit (no-op in local mode)."""
    if field not in LIMITS:
        raise ValueError("Unknown quota")
    if not settings.is_cloud:
        return
    current = limits(session, settings, user_id)
    limit = current[field]
    if limit is None:
        return
    used = usage(session, user_id, current["period_start"])[field]
    if used + max(0, int(amount)) > limit:
        raise DomainError("QUOTA_EXCEEDED", MESSAGES[field], 429)


def free_watermark(session, settings, user_id):
    """Commercial behavior never changes the local renderer or an administrator's exports."""
    if not settings.is_cloud or not getattr(settings, "commercial_enabled", False):
        return False
    return limits(session, settings, user_id)["plan"] == "free"


def require_video_admission(session, settings, user_id, video_id, *, now=None):
    """Three distinct sources first admitted to clip generation in a rolling 30-day window.

    The caller holds the owner lock. Retries and additional edits of that same admitted source do
    not consume another slot; failures still count as admitted work to bound free-tier abuse.
    """
    if not free_watermark(session, settings, user_id):
        return
    from backend.models import ProcessingJob

    since = (now or utcnow()) - timedelta(days=30)
    rows = session.execute(select(ProcessingJob.video_id, ProcessingJob.configuration).where(
        ProcessingJob.owner_id == user_id, ProcessingJob.created_at >= since))
    videos = {identity for identity, configuration in rows if (configuration or {}).get("pipeline") == "clips"}
    if video_id not in videos and len(videos) >= 3:
        raise DomainError("FREE_VIDEO_QUOTA", "O plano Free permite 3 vídeos a cada 30 dias. Edite uma fonte já admitida ou escolha um plano pago.", 429)


def allows(session_factory, settings, user_id: UUID, field: str) -> bool:
    """Whether one more unit fits; used by workers to choose an engine, never raises."""
    if not settings.is_cloud:
        return True
    try:
        with session_factory() as session:
            require(session, settings, user_id, field)
        return True
    except DomainError:
        return False


def record(session, user_id: UUID, kind: str, amount: float, *, project_id=None, job_id=None,
           details: dict | None = None) -> None:
    """Add one usage record (both modes; local mode only shows it, never limits it)."""
    if kind not in UNITS:
        raise ValueError("Unknown usage kind")
    value = int(round(amount))
    if value <= 0:
        return
    session.add(UsageRecord(user_id=user_id, project_id=project_id, job_id=job_id, kind=kind, amount=value,
                            unit=UNITS[kind], details=dict(details or {})))


def summary(session, settings, user_id: UUID) -> dict:
    current = limits(session, settings, user_id)
    used = usage(session, user_id, current["period_start"])
    return {
        "plan": {"id": current["plan"], "title": current["title"]},
        "period": {key: value.isoformat() if value else None
                   for key, value in (("start", current["period_start"]), ("end", current["period_end"]))},
        "limits": {field: current[field] for field in LIMITS},
        "used": used,
        "enforced": settings.is_cloud,
    }
