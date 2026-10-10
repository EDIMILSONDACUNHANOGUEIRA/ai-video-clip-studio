"""Administrative actions have explicit reasons and commit an audit before data leaves the API."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from backend.core.errors import DomainError
from backend.models import (
    AccountActivity,
    AdminAuditEvent,
    BillingAccount,
    BillingEvent,
    Clip,
    MarketingCampaign,
    Plan,
    ProcessingJob,
    Project,
    ReengagementOffer,
    SubscriptionHistory,
    UsageRecord,
    User,
    UserQuota,
    Video,
    VisitEvent,
    utcnow,
)
from backend.services.accounts import create_account


def require_admin(session, settings, actor_id):
    if not settings.administration_enabled or not settings.is_cloud:
        raise DomainError("ADMINISTRATION_DISABLED", "A administração não está ativada.", 404)
    actor = session.get(User, actor_id)
    if actor is None or actor.disabled or actor.role != "admin" or not actor.email_verified_at:
        raise DomainError("ADMIN_REQUIRED", "Esta função exige uma conta administradora.", 403)
    return actor


def audit(session, actor_id, action, reason, *, target_id=None, project_id=None, details=None):
    # Only the caller's closed command fields enter details; passwords and provider bodies never do.
    row = AdminAuditEvent(actor_id=actor_id, action=action, reason=reason,
                          target_id=target_id, project_id=project_id, details=details or {})
    session.add(row)
    session.flush()
    return row


def user_view(session, user):
    quota = session.get(UserQuota, user.id)
    activity = session.get(AccountActivity, user.id)
    return {"id": user.id, "email": user.email, "role": user.role, "disabled": user.disabled,
            "email_verified": user.email_verified_at is not None, "created_at": user.created_at,
            "plan": quota.plan_id if quota else None,
            "last_seen_at": activity.last_seen_at if activity else None,
            "unlimited": user.role == "admin"}


def create_user(session, actor, body):
    # Administrative creation does not impersonate consent or email ownership: user verifies it.
    user = create_account(session, body.email, body.password.get_secret_value(), role=body.role,
                          plan=body.plan, verified=False)
    audit(session, actor.id, "user.create", body.reason, target_id=user.id,
          details={"role": body.role, "plan": body.plan})
    return user_view(session, user)


def update_user(session, actor, identifier, body):
    # Serialize mutations of every administrator, so two concurrent demotions cannot remove both.
    admins = list(session.scalars(select(User).where(User.role == "admin").order_by(User.id).with_for_update()))
    session.refresh(actor)
    if actor.disabled or actor.role != "admin" or not actor.email_verified_at:
        raise DomainError("ADMIN_REQUIRED", "Esta função exige uma conta administradora.", 403)
    user = session.scalar(select(User).where(User.id == identifier).with_for_update())
    if user is None or user.deletion_requested_at:
        raise DomainError("NOT_FOUND", "Conta não encontrada.", 404)
    if body.disabled is None and body.role is None:
        raise DomainError("ADMIN_CHANGE_EMPTY", "Informe a alteração desejada.", 422)
    disabling = body.disabled is True or body.role == "user"
    if user.role == "admin" and not user.disabled and disabling:
        others = [row for row in admins if row.id != user.id and not row.disabled and row.email_verified_at]
        if not others:
            raise DomainError("LAST_ADMIN_REQUIRED", "Mantenha ao menos um administrador confirmado e ativo.", 409)
    if user.id == actor.id and disabling:
        raise DomainError("ADMIN_SELF_LOCKOUT", "Use outro administrador para alterar seu próprio acesso.", 409)
    changes = {}
    for key in ("disabled", "role"):
        value = getattr(body, key)
        if value is not None and value != getattr(user, key):
            changes[key] = value
            setattr(user, key, value)
    if changes:
        user.session_epoch += 1
    audit(session, actor.id, "user.update", body.reason, target_id=user.id, details=changes)
    return user_view(session, user)


def grant_plan(session, actor, identifier, body):
    user = session.scalar(select(User).where(User.id == identifier).with_for_update())
    if user is None or user.disabled:
        raise DomainError("NOT_FOUND", "Conta não encontrada.", 404)
    if session.get(Plan, body.plan) is None:
        raise DomainError("PLAN_UNAVAILABLE", "O plano não está configurado.", 409)
    subscription = session.get(BillingAccount, identifier)
    if subscription and subscription.status in {"active", "trialing", "past_due"}:
        raise DomainError("BILLING_MANAGED_PLAN", "Altere a assinatura pelo fluxo de cobrança para manter a conciliação.", 409)
    quota = session.get(UserQuota, identifier)
    if quota is None:
        quota = UserQuota(user_id=identifier, plan_id=body.plan)
        session.add(quota)
    quota.plan_id = body.plan
    changes = {"plan": body.plan}
    for name in ("storage_bytes", "cpu_render_seconds", "gpu_seconds", "generative_jobs"):
        if name in body.model_fields_set:
            setattr(quota, name, getattr(body, name))
            changes[name] = getattr(body, name)
    audit(session, actor.id, "user.grant", body.reason, target_id=identifier, details=changes)
    return user_view(session, user)


def note_activity(session, identifier, *, now=None):
    now = now or utcnow()
    # Locking the user is portable and protects the insert from concurrent browser requests.
    user = session.scalar(select(User).where(User.id == identifier).with_for_update())
    if user is None or user.disabled:
        return
    row = session.get(AccountActivity, identifier)
    if row is None:
        session.add(AccountActivity(user_id=identifier, last_seen_at=now))
    elif row.last_seen_at <= now - timedelta(minutes=5):
        row.last_seen_at = now


def record_subscription_lifecycle(session, account, provider_subscription):
    def timestamp(value):
        return datetime.fromtimestamp(value, UTC) if type(value) is int and 0 < value < 4102444800 else None
    identifier = provider_subscription.get("id")
    if identifier != account.subscription_id:
        raise DomainError("BILLING_INVALID_RESOURCE", "Assinatura divergente do histórico.", 502)
    row = session.get(SubscriptionHistory, identifier)
    if row is None:
        row = SubscriptionHistory(subscription_id=identifier, user_id=account.user_id,
                                  started_at=timestamp(provider_subscription.get("created")))
        session.add(row)
    elif row.user_id != account.user_id:
        raise DomainError("BILLING_INVALID_RESOURCE", "Assinatura divergente da conta.", 502)
    row.status = account.status
    if not row.started_at:
        row.started_at = timestamp(provider_subscription.get("created"))
    # scheduled cancellation is still active: only provider-confirmed ended_at closes the cohort.
    if account.status == "canceled":
        row.ended_at = timestamp(provider_subscription.get("ended_at")) or timestamp(provider_subscription.get("canceled_at"))
    return row


def dashboard(session, settings, *, now=None):
    now = now or utcnow()
    month = datetime(now.year, now.month, 1, tzinfo=UTC)
    def count(model, *filters):
        return int(session.scalar(select(func.count()).select_from(model).where(*filters)) or 0)
    active = list(session.scalars(select(BillingAccount).where(BillingAccount.status.in_(["active", "trialing"]))))
    mrr, missing = {}, 0
    for row in active:
        if row.status != "active" or row.plan_id not in {"pro", "studio"}:
            continue
        if row.current_period_end is not None and row.current_period_end <= now:
            continue
        if (row.current_period_end is None or row.amount_cents is None
                or not row.currency or not row.interval_count):
            missing += 1
            continue
        divisor = {"month": row.interval_count, "year": row.interval_count * 12}.get(row.billing_interval)
        if not divisor:
            missing += 1
            continue
        mrr[row.currency] = mrr.get(row.currency, Decimal(0)) + Decimal(row.amount_cents) / divisor
    # Billing stores only the delta of cumulative provider totals; summing avoids double counting.
    revenue, refunds = {}, {}
    events = session.execute(select(BillingEvent.event_type, BillingEvent.currency, func.sum(BillingEvent.amount_cents))
                             .where(BillingEvent.created_at >= month, BillingEvent.amount_cents.is_not(None))
                             .group_by(BillingEvent.event_type, BillingEvent.currency))
    for kind, currency, amount in events:
        if not currency:
            continue
        if kind == "invoice.paid":
            revenue[currency] = revenue.get(currency, 0) + amount
        elif kind == "charge.refunded":
            refunds[currency] = refunds.get(currency, 0) + amount
    usage = {kind: int(amount) for kind, amount in session.execute(
        select(UsageRecord.kind, func.sum(UsageRecord.amount)).where(UsageRecord.recorded_at >= month)
        .group_by(UsageRecord.kind))}
    costs = {}
    for kind, rate in (("cpu_render", settings.estimated_cpu_cost_cents_per_hour),
                       ("gpu", settings.estimated_gpu_cost_cents_per_hour)):
        costs[kind] = str(Decimal(usage.get(kind, 0)) * rate / 3600) if rate is not None else None
    projects_users = int(session.scalar(select(func.count(func.distinct(Project.user_id)))) or 0)
    importing_users = int(session.scalar(select(func.count(func.distinct(Project.user_id))).join(Video)) or 0)
    unknown_history = count(SubscriptionHistory, SubscriptionHistory.started_at.is_(None) |
                            ((SubscriptionHistory.status == "canceled") & SubscriptionHistory.ended_at.is_(None)))
    linked_active = set(session.scalars(select(SubscriptionHistory.subscription_id)))
    unknown_history += sum(1 for row in active if row.subscription_id not in linked_active)
    opening = count(SubscriptionHistory, SubscriptionHistory.started_at < month,
                    (SubscriptionHistory.ended_at.is_(None) | (SubscriptionHistory.ended_at >= month)))
    lost = count(SubscriptionHistory, SubscriptionHistory.started_at < month,
                 SubscriptionHistory.ended_at >= month, SubscriptionHistory.ended_at <= now)
    return {"period_start": month, "users": count(User, User.email.is_not(None)),
            "active_users": count(User, User.email.is_not(None), User.disabled.is_(False)),
            "active_subscribers": len(active), "mrr_cents_by_currency": {k: str(v) for k, v in mrr.items()},
            "trial_subscribers": sum(row.status == "trialing" for row in active),
            "mrr_unknown_subscriptions": missing, "paid_cents_by_currency": revenue,
            "refunds_cents_by_currency": refunds,
            "failed_payments": count(BillingEvent, BillingEvent.created_at >= month,
                                      BillingEvent.event_type == "invoice.payment_failed"),
            "cancellations": int(session.scalar(select(func.count(func.distinct(BillingEvent.resource_id)))
                .where(BillingEvent.created_at >= month, BillingEvent.event_type == "customer.subscription.deleted",
                       BillingEvent.outcome == "reconciled")) or 0),
            "churn_rate": str(Decimal(lost) * 100 / opening) if opening and not unknown_history else None,
            "churn_opening_subscriptions": opening, "churn_lost_subscriptions": lost,
            "churn_unknown_history": unknown_history,
            "churn_note": "Percentual de assinaturas da base inicial encerradas no mês; sem histórico suficiente, indisponível.",
            "projects": count(Project), "videos": count(Video), "clips": count(Clip),
            "jobs_failed": count(ProcessingJob, ProcessingJob.status == "FAILED", ProcessingJob.updated_at >= month),
            "usage": usage, "estimated_cost_cents": costs,
            "cost_note": "Estimativas configuradas pelo operador; não são faturas de infraestrutura.",
            "funnel": {"accounts": count(User, User.email.is_not(None)), "project_owners": projects_users,
                       "video_owners": importing_users, "subscribers": len(active)},
            "consented_daily_visits": count(VisitEvent, VisitEvent.occurred_at >= month, VisitEvent.event == "visit"),
            "campaigns": {"total": count(MarketingCampaign), "queued": count(ReengagementOffer, ReengagementOffer.queued_at.is_not(None)),
                          "opened": count(ReengagementOffer, ReengagementOffer.opened_at.is_not(None)),
                          "clicked": count(ReengagementOffer, ReengagementOffer.clicked_at.is_not(None)),
                          "converted": count(ReengagementOffer, ReengagementOffer.converted_at.is_not(None))}}
