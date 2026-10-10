"""Stripe hosted subscriptions, exclusively in test mode; raw events never enter the database."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select

from backend.core.errors import DomainError
from backend.models import Plan, User, UserQuota, utcnow
from backend.models.commercial import BillingAccount, BillingEvent

API_VERSION = "2025-02-24.acacia"
RESOURCE = re.compile(r"^[A-Za-z0-9_]{1,100}$")
EVENT_TYPES = {
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "invoice.paid",
    "invoice.payment_failed",
    "charge.refunded",
    "refund.updated",
}


def enabled(settings) -> bool:
    return bool(settings.is_cloud and settings.commercial_enabled and settings.billing_enabled)


def require_enabled(settings):
    if not enabled(settings):
        raise DomainError("BILLING_DISABLED", "Os pagamentos ainda não estão ativados.", 409)


def provider_id(value, prefix):
    if isinstance(value, dict):
        value = value.get("id")
    if not isinstance(value, str) or not RESOURCE.fullmatch(value) or not value.startswith(prefix):
        raise DomainError(
            "BILLING_INVALID_RESOURCE", "O provedor respondeu com dados inválidos.", 502
        )
    return value


def timestamp(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 4102444800:
        return None
    return datetime.fromtimestamp(value, UTC)


class StripeTestProvider:
    """Fixed TLS endpoint, bounded responses, no redirects, no live keys and pinned API version."""

    def __init__(self, settings, *, transport=None):
        key = settings.stripe_test_secret_key.get_secret_value()
        if not key.startswith("sk_test_"):
            raise DomainError(
                "BILLING_TEST_KEY_REQUIRED", "Configure uma chave Stripe de teste.", 409
            )
        self.key, self.transport = key, transport

    def request(self, method, path, *, data=None, idempotency_key=None):
        if not re.fullmatch(r"/v1/[A-Za-z0-9_/]+", path):
            raise DomainError("BILLING_INVALID_RESOURCE", "Recurso de pagamento inválido.", 502)
        headers = {"Authorization": f"Bearer {self.key}", "Stripe-Version": API_VERSION}
        if idempotency_key:
            headers["Idempotency-Key"] = str(idempotency_key)
        try:
            with httpx.Client(
                timeout=10, transport=self.transport, follow_redirects=False, trust_env=False
            ) as client:
                with client.stream(
                    method, f"https://api.stripe.com{path}", headers=headers, data=data
                ) as response:
                    if response.status_code not in range(200, 300):
                        raise DomainError(
                            "BILLING_PROVIDER_UNAVAILABLE",
                            "O serviço de pagamento recusou a solicitação.",
                            503,
                        )
                    chunks, total = [], 0
                    for chunk in response.iter_bytes():
                        total += len(chunk)
                        if total > 256 * 1024:
                            raise DomainError(
                                "BILLING_INVALID_RESOURCE",
                                "Resposta do provedor excede o limite.",
                                502,
                            )
                        chunks.append(chunk)
                    value = json.loads(b"".join(chunks))
        except (httpx.HTTPError, ValueError):
            raise DomainError(
                "BILLING_PROVIDER_UNAVAILABLE", "O serviço de pagamento está indisponível.", 503
            ) from None
        if not isinstance(value, dict) or value.get("livemode") is True:
            raise DomainError(
                "BILLING_LIVE_DENIED", "Esta integração aceita somente pagamentos de teste.", 409
            )
        return value

    def create_customer(self, owner_id, email=None):
        # The opaque account id is enough; account email never leaves this application here.
        return self.request(
            "POST",
            "/v1/customers",
            data={"metadata[owner_id]": str(owner_id)},
            idempotency_key=f"studio-customer-{owner_id}",
        )

    def create_promotion_code(self, customer_id, percent_off, expires_at, command_id):
        customer_id = provider_id(customer_id, "cus_")
        if type(percent_off) is not int or not 1 <= percent_off <= 80:
            raise DomainError("BILLING_INVALID_DISCOUNT", "Desconto fora do limite permitido.", 422)
        expires = (
            int(expires_at.timestamp()) if isinstance(expires_at, datetime) else int(expires_at)
        )
        if not time.time() < expires <= time.time() + 31 * 86400:
            raise DomainError("BILLING_INVALID_DISCOUNT", "Validade do cupom inválida.", 422)
        coupon = self.request(
            "POST",
            "/v1/coupons",
            data={"duration": "once", "percent_off": str(percent_off)},
            idempotency_key=f"studio-coupon-{command_id}",
        )
        coupon_id = provider_id(coupon, "")
        # Legacy coupon parameter is deliberate: API_VERSION predates promotion[type].
        promotion = self.request(
            "POST",
            "/v1/promotion_codes",
            data={
                "coupon": coupon_id,
                "customer": customer_id,
                "max_redemptions": "1",
                "expires_at": str(expires),
            },
            idempotency_key=f"studio-promotion-{command_id}",
        )
        provider_id(promotion, "promo_")
        return promotion

    def deactivate_promotion_code(self, promotion_id, command_id):
        return self.request(
            "POST",
            f"/v1/promotion_codes/{provider_id(promotion_id, 'promo_')}",
            data={"active": "false"},
            idempotency_key=f"studio-revoke-{command_id}",
        )


def verify_event(body: bytes, signature: str, secret: str, *, now=None) -> dict:
    """HMAC the unmodified bytes; old/future signatures are refused, even if otherwise valid."""
    if not secret or not secret.startswith("whsec_") or len(body) > 65536 or len(signature) > 2048:
        raise DomainError("BILLING_SIGNATURE_INVALID", "Assinatura de pagamento inválida.", 400)
    try:
        parts = [item.split("=", 1) for item in signature.split(",")]
        times = [int(value) for key, value in parts if key == "t"]
        signatures = [value for key, value in parts if key == "v1"]
        if len(times) != 1 or abs((time.time() if now is None else now) - times[0]) > 300:
            raise ValueError
        expected = hmac.new(
            secret.encode(), str(times[0]).encode() + b"." + body, hashlib.sha256
        ).hexdigest()
        if not any(hmac.compare_digest(expected, value) for value in signatures):
            raise ValueError
        value = json.loads(body)
        if not isinstance(value, dict) or value.get("livemode") is not False:
            raise ValueError
        provider_id(value, "evt_")
        if not timestamp(value.get("created")) or not isinstance(value.get("type"), str):
            raise ValueError
        if not isinstance(value.get("data", {}).get("object"), dict):
            raise ValueError
        return value
    except (ValueError, TypeError, AttributeError, DomainError):
        raise DomainError(
            "BILLING_SIGNATURE_INVALID", "Assinatura de pagamento inválida.", 400
        ) from None


def account(session, owner_id, *, lock=False):
    user = (
        session.scalar(select(User).where(User.id == owner_id).with_for_update())
        if lock
        else session.get(User, owner_id)
    )
    if user is None or user.disabled:
        raise DomainError("NOT_FOUND", "Conta não encontrada.", 404)
    row = session.get(BillingAccount, owner_id)
    if row is None:
        row = BillingAccount(user_id=owner_id, plan_id="free", status="free")
        session.add(row)
        session.flush()
    return row


def ensure_customer(session, provider, owner_id):
    row = account(session, owner_id, lock=True)
    if not row.customer_id:
        row.customer_id = provider_id(provider.create_customer(owner_id), "cus_")
        session.flush()
    return row


def price_for(settings, plan):
    price = {"pro": settings.stripe_pro_price_id, "studio": settings.stripe_studio_price_id}.get(
        plan
    )
    if not price:
        raise DomainError(
            "BILLING_PRICE_UNDEFINED", "O preço deste plano ainda não foi definido.", 409
        )
    return provider_id(price, "price_")


def hosted_url(value, expected_host):
    url = value.get("url", "")
    if not isinstance(url, str) or not 1 <= len(url) <= 4096:
        raise DomainError("BILLING_INVALID_RESOURCE", "URL do provedor inválida.", 502)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise DomainError("BILLING_INVALID_RESOURCE", "URL do provedor inválida.", 502) from None
    if (
        parsed.scheme != "https"
        or parsed.hostname != expected_host
        or parsed.username
        or parsed.password
        or port not in (None, 443)
    ):
        raise DomainError("BILLING_INVALID_RESOURCE", "URL do provedor inválida.", 502)
    return url


def checkout(session, settings, provider, owner_id, body):
    require_enabled(settings)
    price = price_for(settings, body.plan)
    if session.get(Plan, body.plan) is None:
        raise DomainError(
            "PLAN_UNAVAILABLE", "Configure os limites do plano antes de ativá-lo.", 409
        )
    row = ensure_customer(session, provider, owner_id)
    if row.subscription_id and row.status not in {"canceled", "incomplete_expired", "free"}:
        raise DomainError(
            "BILLING_SUBSCRIPTION_EXISTS", "Use a troca de plano da assinatura existente.", 409
        )
    if row.pending_checkout_id:
        pending = provider.request(
            "GET", f"/v1/checkout/sessions/{provider_id(row.pending_checkout_id, 'cs_')}"
        )
        if pending.get("status") == "open":
            if row.pending_checkout_plan != body.plan:
                raise DomainError(
                    "BILLING_CHECKOUT_PENDING",
                    "Conclua ou deixe expirar o checkout aberto antes de trocar de plano.",
                    409,
                )
            return {"url": hosted_url(pending, "checkout.stripe.com"), "test_mode": True}
        row.pending_checkout_id = row.pending_checkout_plan = None
    if not settings.public_base_url:
        raise DomainError(
            "BILLING_ORIGIN_REQUIRED", "Configure o endereço oficial da aplicação.", 409
        )
    payload = {
        "customer": row.customer_id,
        "mode": "subscription",
        "line_items[0][price]": price,
        "line_items[0][quantity]": "1",
        "client_reference_id": str(owner_id),
        "subscription_data[metadata][owner_id]": str(owner_id),
        "success_url": settings.public_base_url + "/planos?resultado=aguardando",
        "cancel_url": settings.public_base_url + "/planos?resultado=cancelado",
        "payment_method_types[0]": "card",
    }
    if body.promotion_id:
        promotion = provider.request(
            "GET", f"/v1/promotion_codes/{provider_id(body.promotion_id, 'promo_')}"
        )
        if promotion.get("customer") != row.customer_id or not promotion.get("active"):
            raise DomainError(
                "BILLING_PROMOTION_INVALID", "Cupom indisponível para esta conta.", 409
            )
        payload["discounts[0][promotion_code]"] = body.promotion_id
    response = provider.request(
        "POST",
        "/v1/checkout/sessions",
        data=payload,
        idempotency_key=f"studio-checkout-{owner_id}-{body.command_id}",
    )
    row.pending_checkout_id, row.pending_checkout_plan = provider_id(response, "cs_"), body.plan
    return {"url": hosted_url(response, "checkout.stripe.com"), "test_mode": True}


def reconcile(session, settings, provider, row, subscription_id, *, event_time=None):
    """Always read provider truth under the account lock; delayed events cannot restore an old plan."""
    subscription = provider.request(
        "GET", f"/v1/subscriptions/{provider_id(subscription_id, 'sub_')}"
    )
    if (
        subscription.get("livemode") is not False
        or provider_id(subscription.get("customer"), "cus_") != row.customer_id
    ):
        raise DomainError("BILLING_OWNER_MISMATCH", "Assinatura não pertence à conta.", 409)
    if subscription.get("metadata", {}).get("owner_id") != str(row.user_id):
        raise DomainError("BILLING_OWNER_MISMATCH", "Assinatura não pertence à conta.", 409)
    items = subscription.get("items", {}).get("data", [])
    if len(items) != 1:
        raise DomainError("BILLING_INVALID_RESOURCE", "Assinatura com itens não reconhecidos.", 502)
    price = items[0].get("price", {}).get("id")
    known_prices = {
        value: name
        for name, value in (
            ("pro", settings.stripe_pro_price_id),
            ("studio", settings.stripe_studio_price_id),
        )
        if value
    }
    plan = known_prices.get(price, "free")
    start = timestamp(
        items[0].get("current_period_start", subscription.get("current_period_start"))
    )
    end = timestamp(items[0].get("current_period_end", subscription.get("current_period_end")))
    status = subscription.get("status")
    # Trials/unpaid/past_due/refunded cycles do not confer paid entitlement.
    invoice = subscription.get("latest_invoice")
    paid = False
    if invoice:
        invoice = provider.request("GET", f"/v1/invoices/{provider_id(invoice, 'in_')}")
        paid = invoice.get("paid") is True and invoice.get("status") == "paid"
        charge = invoice.get("charge")
        if charge:
            charge = provider.request("GET", f"/v1/charges/{provider_id(charge, 'ch_')}")
            paid = paid and not bool(charge.get("refunded"))
    effective = plan if status == "active" and paid and end and end > utcnow() else "free"
    if session.get(Plan, effective) is None:
        raise DomainError("PLAN_UNAVAILABLE", "O plano recebido ainda não está configurado.", 503)
    row.subscription_id, row.status, row.plan_id = subscription_id, str(status), effective
    row.current_period_start, row.current_period_end = start, end
    price_info = items[0].get("price", {})
    recurring = price_info.get("recurring") or {}
    row.amount_cents = (
        price_info.get("unit_amount") if type(price_info.get("unit_amount")) is int else None
    )
    row.currency = (
        price_info.get("currency")
        if re.fullmatch(r"[a-z]{3}", str(price_info.get("currency", "")))
        else None
    )
    row.billing_interval = (
        recurring.get("interval")
        if recurring.get("interval") in {"day", "week", "month", "year"}
        else None
    )
    row.interval_count = (
        recurring.get("interval_count") if type(recurring.get("interval_count")) is int else None
    )
    row.cancel_at_period_end = bool(
        subscription.get("cancel_at_period_end") or subscription.get("cancel_at")
    )
    row.provider_updated_at, row.updated_at = event_time or utcnow(), utcnow()
    quota = session.get(UserQuota, row.user_id)
    if quota is None:
        quota = UserQuota(
            user_id=row.user_id, plan_id=effective, period_started_at=start or utcnow()
        )
        session.add(quota)
    quota.plan_id = effective
    if start:
        quota.period_started_at = start
    quota.updated_at = utcnow()
    from backend.services.administration import record_subscription_lifecycle

    record_subscription_lifecycle(session, row, subscription)
    return row


def process_event(session, settings, provider, event):
    event_id = provider_id(event, "evt_")
    if session.get(BillingEvent, event_id):
        return {"received": True, "duplicate": True}
    kind, obj = event["type"], event["data"]["object"]
    customer = obj.get("customer")
    if isinstance(customer, dict):
        customer = customer.get("id")
    row = (
        session.scalar(select(BillingAccount).where(BillingAccount.customer_id == customer))
        if customer
        else None
    )
    record = BillingEvent(
        event_id=event_id,
        event_type=kind[:100],
        created_at=timestamp(event["created"]),
        owner_id=row.user_id if row else None,
        outcome="ignored",
    )
    if isinstance(obj.get("id"), str) and RESOURCE.fullmatch(obj["id"]):
        record.resource_id = obj["id"]
    if row and kind in EVENT_TYPES:
        # Account ownership precedes every subscription read. Never bind client_reference_id from payload alone.
        user = session.scalar(select(User).where(User.id == row.user_id).with_for_update())
        if user and not user.disabled:
            if session.get(BillingEvent, event_id):
                return {"received": True, "duplicate": True}
            session.refresh(
                row, with_for_update=True
            )  # lock order is owner -> billing row everywhere
            subscription = (
                obj.get("id")
                if kind.startswith("customer.subscription.")
                else obj.get("subscription")
            )
            if not subscription:
                subscription = (
                    obj.get("parent", {}).get("subscription_details", {}).get("subscription")
                )
            subscription = subscription or row.subscription_id
            checkout_valid = False
            if kind.startswith("checkout.session."):
                if obj.get("id") == row.pending_checkout_id:
                    fresh = provider.request(
                        "GET", f"/v1/checkout/sessions/{provider_id(obj.get('id'), 'cs_')}"
                    )
                    checkout_valid = (
                        fresh.get("customer") == row.customer_id
                        and fresh.get("client_reference_id") == str(row.user_id)
                        and fresh.get("payment_status") == "paid"
                        and fresh.get("mode") == "subscription"
                    )
                    if checkout_valid:
                        subscription = fresh.get("subscription")
                if not checkout_valid:
                    subscription = None
            if subscription:
                if (
                    row.subscription_id
                    and provider_id(subscription, "sub_") != row.subscription_id
                    and not checkout_valid
                ):
                    # A stale event for a replaced/canceled subscription must not replace the current one.
                    record.outcome = "stale_subscription"
                else:
                    reconcile(
                        session,
                        settings,
                        provider,
                        row,
                        provider_id(subscription, "sub_"),
                        event_time=timestamp(event["created"]),
                    )
                    record.outcome = "reconciled"
                    if checkout_valid:
                        row.pending_checkout_id = row.pending_checkout_plan = None
            amount = (
                obj.get("amount_paid")
                if kind == "invoice.paid"
                else obj.get("amount_refunded")
                if kind == "charge.refunded"
                else None
            )
            if (
                type(amount) is int
                and amount >= 0
                and isinstance(obj.get("currency"), str)
                and re.fullmatch(r"[a-z]{3}", obj["currency"])
            ):
                record.resource_id = provider_id(
                    obj.get("id"), "in_" if kind == "invoice.paid" else "ch_"
                )
                recorded = (
                    session.scalar(
                        select(func.coalesce(func.sum(BillingEvent.amount_cents), 0)).where(
                            BillingEvent.event_type == kind,
                            BillingEvent.resource_id == record.resource_id,
                        )
                    )
                    or 0
                )
                record.amount_cents, record.currency = max(0, amount - recorded), obj["currency"]
    session.add(record)
    session.flush()
    return {"received": True, "duplicate": False}


def cancel_for_deletion(session, settings, provider, owner_id):
    """Fence an open checkout and cancel subscriptions before removing their ownership mapping.

    The account-deletion transaction already holds the owner lock. A checkout completed while
    expiration is attempted makes the command fail safely; retry reads the completed checkout
    and cancels its verified subscription before the account can be disabled.
    """
    row = session.get(BillingAccount, owner_id)
    if row is None:
        return
    if not enabled(settings):
        if row.pending_checkout_id or (
            row.subscription_id and row.status not in {"canceled", "incomplete_expired"}
        ):
            raise DomainError(
                "BILLING_CANCELLATION_REQUIRED",
                "A cobrança precisa ser reativada pelo administrador para confirmar o cancelamento antes de excluir a conta.",
                409,
            )
        return
    user = session.get(User, owner_id)
    if user is None:
        raise DomainError("NOT_FOUND", "Conta não encontrada.", 404)
    subscriptions = set()
    if row.subscription_id and row.status not in {"canceled", "incomplete_expired"}:
        subscriptions.add(provider_id(row.subscription_id, "sub_"))
    # A Free account with no pending provider action can be deleted even before test keys exist.
    if subscriptions or row.pending_checkout_id:
        provider = provider or StripeTestProvider(settings)
    if row.pending_checkout_id:
        checkout_id = provider_id(row.pending_checkout_id, "cs_")
        checkout = provider.request("GET", f"/v1/checkout/sessions/{checkout_id}")
        if (
            checkout.get("id") != checkout_id
            or checkout.get("customer") != row.customer_id
            or checkout.get("client_reference_id") != str(owner_id)
            or checkout.get("mode") != "subscription"
            or checkout.get("livemode") is not False
        ):
            raise DomainError("BILLING_OWNER_MISMATCH", "Checkout não pertence à conta.", 409)
        if checkout.get("status") == "open":
            checkout = provider.request(
                "POST", f"/v1/checkout/sessions/{checkout_id}/expire",
                idempotency_key=f"studio-expire-account-{owner_id}-{checkout_id}",
            )
            if checkout.get("id") != checkout_id or checkout.get("status") != "expired":
                raise DomainError(
                    "BILLING_CANCEL_UNCONFIRMED",
                    "Não foi possível encerrar o checkout. Tente novamente.", 503,
                )
        elif checkout.get("status") == "complete":
            subscriptions.add(provider_id(checkout.get("subscription"), "sub_"))
        elif checkout.get("status") != "expired":
            raise DomainError(
                "BILLING_CANCEL_UNCONFIRMED", "Checkout ainda não confirmado. Tente novamente.", 503,
            )
        row.pending_checkout_id = row.pending_checkout_plan = None
    for subscription_id in sorted(subscriptions):
        result = provider.request(
            "DELETE", f"/v1/subscriptions/{subscription_id}",
            idempotency_key=f"studio-delete-account-{owner_id}-{subscription_id}-{user.session_epoch}",
        )
        if (
            result.get("id") != subscription_id
            or result.get("customer") != row.customer_id
            or result.get("status") != "canceled"
            or result.get("livemode") is not False
        ):
            raise DomainError(
                "BILLING_CANCEL_UNCONFIRMED",
                "Não foi possível confirmar o cancelamento da assinatura. Tente novamente.", 503,
            )
        row.subscription_id, row.status, row.plan_id = subscription_id, "canceled", "free"
        from backend.services.administration import record_subscription_lifecycle

        record_subscription_lifecycle(session, row, result)
    if subscriptions:
        row.status, row.plan_id = "canceled", "free"
