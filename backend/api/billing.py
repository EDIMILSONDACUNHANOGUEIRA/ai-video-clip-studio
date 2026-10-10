"""Account-scoped billing actions; a redirect never grants a paid plan."""

from uuid import UUID

from fastapi import Depends, Request, Response
from sqlalchemy.exc import IntegrityError

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.models.commercial import BillingAccount
from backend.schemas.commercial import BillingCommand, CheckoutRequest
from backend.services import billing
from backend.services.quotas import limits
from backend.services.rate_limit import request_limits


def register_billing_routes(app, settings, sessions):
    def provider():
        billing.require_enabled(settings)
        return getattr(app.state, "billing_provider", None) or billing.StripeTestProvider(settings)

    @app.get("/v1/billing")
    def overview(response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        with sessions() as session:
            row = session.get(BillingAccount, owner)
            return {
                "enabled": billing.enabled(settings),
                "test_mode": True,
                "plan": limits(session, settings, owner)["plan"]
                if billing.enabled(settings)
                else row.plan_id
                if row
                else "free",
                "status": row.status if row else "free",
                "cancel_at_period_end": row.cancel_at_period_end if row else False,
                "has_subscription": bool(
                    row
                    and row.subscription_id
                    and row.status not in {"free", "canceled", "incomplete_expired"}
                ),
                "period_end": row.current_period_end.isoformat()
                if row and row.current_period_end
                else None,
                "plans": [
                    {"id": name, "configured": bool(getattr(settings, f"stripe_{name}_price_id"))}
                    for name in ("pro", "studio")
                ],
            }

    @app.post("/v1/billing/checkout")
    def checkout(body: CheckoutRequest, request: Request, owner: UUID = Depends(current_user)):
        request_limits(request, ("billing_account", str(owner)), strict=True)
        service = provider()
        with sessions.begin() as session:
            return billing.checkout(session, settings, service, owner, body)

    @app.post("/v1/billing/portal")
    def portal(body: BillingCommand, request: Request, owner: UUID = Depends(current_user)):
        request_limits(request, ("billing_account", str(owner)), strict=True)
        service = provider()
        with sessions.begin() as session:
            row = billing.account(session, owner, lock=True)
            if not row.customer_id or not settings.public_base_url:
                raise DomainError(
                    "BILLING_UNAVAILABLE", "Nenhuma cobrança disponível para esta conta.", 409
                )
            result = service.request(
                "POST",
                "/v1/billing_portal/sessions",
                data={
                    "customer": row.customer_id,
                    "return_url": settings.public_base_url + "/planos",
                },
                idempotency_key=f"studio-portal-{owner}-{body.command_id}",
            )
            return {"url": billing.hosted_url(result, "billing.stripe.com"), "test_mode": True}

    @app.post("/v1/billing/cancel")
    def cancel(body: BillingCommand, request: Request, owner: UUID = Depends(current_user)):
        request_limits(request, ("billing_account", str(owner)), strict=True)
        service = provider()
        with sessions.begin() as session:
            row = billing.account(session, owner, lock=True)
            if not row.subscription_id:
                raise DomainError("BILLING_UNAVAILABLE", "Nenhuma assinatura ativa.", 409)
            service.request(
                "POST",
                f"/v1/subscriptions/{billing.provider_id(row.subscription_id, 'sub_')}",
                data={"cancel_at_period_end": "true"},
                idempotency_key=f"studio-cancel-{owner}-{body.command_id}",
            )
            billing.reconcile(session, settings, service, row, row.subscription_id)
            return {"cancel_at_period_end": row.cancel_at_period_end}

    @app.post("/v1/billing/change")
    def change(body: CheckoutRequest, request: Request, owner: UUID = Depends(current_user)):
        request_limits(request, ("billing_account", str(owner)), strict=True)
        service = provider()
        price = billing.price_for(settings, body.plan)
        with sessions.begin() as session:
            row = billing.account(session, owner, lock=True)
            if not row.subscription_id:
                raise DomainError("BILLING_UNAVAILABLE", "Nenhuma assinatura ativa.", 409)
            current = service.request(
                "GET", f"/v1/subscriptions/{billing.provider_id(row.subscription_id, 'sub_')}"
            )
            if current.get("customer") != row.customer_id or current.get("metadata", {}).get(
                "owner_id"
            ) != str(owner):
                raise DomainError("BILLING_OWNER_MISMATCH", "Assinatura indisponível.", 409)
            items = current.get("items", {}).get("data", [])
            if len(items) != 1:
                raise DomainError("BILLING_UNAVAILABLE", "Troca de plano indisponível.", 409)
            service.request(
                "POST",
                f"/v1/subscriptions/{row.subscription_id}",
                data={
                    "items[0][id]": billing.provider_id(items[0].get("id"), "si_"),
                    "items[0][price]": price,
                    "proration_behavior": "always_invoice",
                    "payment_behavior": "pending_if_incomplete",
                },
                idempotency_key=f"studio-change-{owner}-{body.command_id}",
            )
            billing.reconcile(session, settings, service, row, row.subscription_id)
            return {"plan": row.plan_id, "status": row.status}

    @app.post("/v1/billing/webhook")
    async def webhook(request: Request):
        billing.require_enabled(settings)
        body = await request.body()
        event = billing.verify_event(
            body,
            request.headers.get("Stripe-Signature", ""),
            settings.stripe_webhook_secret.get_secret_value(),
        )
        try:
            with sessions.begin() as session:
                return billing.process_event(session, settings, provider(), event)
        except IntegrityError:
            # Concurrent retries share a unique event id. A rolled-back failure remains retryable.
            from backend.models.commercial import BillingEvent

            with sessions() as session:
                if session.get(BillingEvent, event["id"]):
                    return {"received": True, "duplicate": True}
            raise
