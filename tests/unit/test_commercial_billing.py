"""Fictitious provider contracts: no network calls, prices, credentials or actual charges."""

import hashlib
import hmac
import json
import time
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from backend.core.errors import DomainError
from backend.models import Plan, User, UserQuota, utcnow
from backend.models.commercial import BillingAccount, BillingEvent
from backend.schemas.commercial import CheckoutRequest
from backend.services import billing


@pytest.fixture
def commercial(application, settings):
    settings = settings.model_copy(
        update={
            "deployment_mode": "cloud",
            "commercial_enabled": True,
            "billing_enabled": True,
            "stripe_test_secret_key": SecretStr("sk_test_fictitious_not_a_real_key"),
            "stripe_webhook_secret": SecretStr("whsec_fictitious_not_a_real_key"),
            "stripe_pro_price_id": "price_pro",
            "stripe_studio_price_id": "price_studio",
            "public_base_url": "https://studio.example.invalid",
        }
    )
    owner = uuid4()
    sessions = application.state.session_factory
    with sessions.begin() as session:
        for plan in ("free", "pro", "studio"):
            session.add(Plan(id=plan, title=plan))
        session.add(User(id=owner, local_code=f"fixture-{owner}"))
        session.flush()
        session.add(UserQuota(user_id=owner, plan_id="free"))
        session.add(BillingAccount(user_id=owner, customer_id="cus_fixture"))
    return settings, sessions, owner


class Provider:
    def __init__(self, owner):
        self.calls = []
        now = int(time.time())
        self.subscription = {
            "id": "sub_fixture",
            "customer": "cus_fixture",
            "livemode": False,
            "metadata": {"owner_id": str(owner)},
            "status": "active",
            "cancel_at_period_end": False,
            "items": {
                "data": [
                    {
                        "id": "si_fixture",
                        "price": {
                            "id": "price_pro",
                            "unit_amount": 100,
                            "currency": "brl",
                            "recurring": {"interval": "month", "interval_count": 1},
                        },
                        "current_period_start": now - 100,
                        "current_period_end": now + 3600,
                    }
                ]
            },
            "latest_invoice": "in_fixture",
        }
        self.invoice = {"id": "in_fixture", "paid": True, "status": "paid", "charge": "ch_fixture"}
        self.charge = {"id": "ch_fixture", "refunded": False}

    def request(self, method, path, *, data=None, idempotency_key=None):
        self.calls.append((method, path, data, idempotency_key))
        if path == "/v1/subscriptions/sub_fixture":
            return self.subscription
        if path == "/v1/invoices/in_fixture":
            return self.invoice
        if path == "/v1/charges/ch_fixture":
            return self.charge
        if path == "/v1/checkout/sessions":
            return {
                "id": "cs_test_fixture",
                "url": "https://checkout.stripe.com/c/test",
                "livemode": False,
            }
        if path == "/v1/checkout/sessions/cs_test_fixture":
            return {
                "id": "cs_test_fixture",
                "url": "https://checkout.stripe.com/c/test",
                "status": "open",
            }
        if path.startswith("/v1/promotion_codes/"):
            return {"customer": "cus_someone_else", "active": True}
        raise AssertionError(path)


def event(kind="customer.subscription.updated", identity="evt_fixture", **fields):
    obj = {"id": "sub_fixture", "customer": "cus_fixture", **fields}
    return {
        "id": identity,
        "type": kind,
        "created": int(time.time()),
        "livemode": False,
        "data": {"object": obj},
    }


@pytest.mark.parametrize("delta", [-301, 301])
def test_signature_refuses_old_and_future(delta):
    body, secret, stamp = (
        json.dumps(event()).encode(),
        "whsec_fictitious_not_a_real_key",
        1700000000,
    )
    signature = hmac.new(
        secret.encode(), str(stamp).encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    with pytest.raises(DomainError, match="BILLING_SIGNATURE_INVALID"):
        billing.verify_event(body, f"t={stamp},v1={signature}", secret, now=stamp + delta)


@pytest.mark.parametrize("mutation", ["body", "live", "missing", "duplicate_t", "malformed"])
def test_signature_adversarial(mutation):
    value, secret, stamp = event(), "whsec_fictitious_not_a_real_key", 1700000000
    if mutation == "live":
        value["livemode"] = True
    body = json.dumps(value).encode()
    signature = hmac.new(
        secret.encode(), str(stamp).encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    header = f"t={stamp},v1={signature}"
    if mutation == "body":
        body += b" "
    if mutation == "missing":
        header = f"t={stamp}"
    if mutation == "duplicate_t":
        header += f",t={stamp}"
    if mutation == "malformed":
        header = "not-a-signature"
    with pytest.raises(DomainError):
        billing.verify_event(body, header, secret, now=stamp)


def test_signature_rotation_accepts_one_matching_v1():
    body, secret, stamp = (
        json.dumps(event()).encode(),
        "whsec_fictitious_not_a_real_key",
        1700000000,
    )
    signature = hmac.new(
        secret.encode(), str(stamp).encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    assert (
        billing.verify_event(body, f"t={stamp},v1={'0' * 64},v1={signature}", secret, now=stamp)[
            "id"
        ]
        == "evt_fixture"
    )


def test_live_key_denied_before_network(commercial):
    settings, _, _ = commercial
    with pytest.raises(DomainError):
        billing.StripeTestProvider(
            settings.model_copy(update={"stripe_test_secret_key": SecretStr("sk_live_fictitious")})
        )


def test_provider_transport_is_fixed_test_only(commercial):
    settings, _, owner = commercial

    def respond(request):
        assert request.url.host == "api.stripe.com"
        assert request.headers["Stripe-Version"] == billing.API_VERSION
        assert str(owner).encode() in request.content and b"email" not in request.content
        return httpx.Response(200, json={"id": "cus_fictitious", "livemode": False})

    provider = billing.StripeTestProvider(settings, transport=httpx.MockTransport(respond))
    assert provider.create_customer(owner, "private@example.invalid")["id"] == "cus_fictitious"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302, headers={"Location": "http://127.0.0.1"}),
        httpx.Response(200, json={"livemode": True}),
        httpx.Response(200, content=b"x" * (256 * 1024 + 1)),
    ],
)
def test_provider_rejects_redirect_live_and_large(commercial, response):
    settings, _, _ = commercial
    provider = billing.StripeTestProvider(
        settings, transport=httpx.MockTransport(lambda _: response)
    )
    with pytest.raises(DomainError):
        provider.request("GET", "/v1/customers/cus_fixture")


@pytest.mark.parametrize("url", [None, {}, "https://billing.stripe.com/other",
    "https://checkout.stripe.com:8443/test", "https://username@checkout.stripe.com/test",
    "https://checkout.stripe.com:broken/test", "https://checkout.stripe.com/" + "x" * 4096])
def test_hosted_checkout_url_refuses_credentials_shape_and_nonstandard_port(url):
    with pytest.raises(DomainError, match="BILLING_INVALID_RESOURCE"):
        billing.hosted_url({"url": url}, "checkout.stripe.com")


def test_checkout_has_server_owned_price_and_no_entitlement_until_webhook(commercial):
    settings, sessions, owner = commercial
    provider = Provider(owner)
    with sessions.begin() as session:
        result = billing.checkout(
            session, settings, provider, owner, CheckoutRequest(plan="pro", command_id=uuid4())
        )
        assert result["test_mode"] and result["url"].startswith("https://checkout.stripe.com/")
        assert session.get(UserQuota, owner).plan_id == "free"
        payload = provider.calls[-1][2]
        assert payload["line_items[0][price]"] == "price_pro"
        assert payload["customer"] == "cus_fixture"
        assert payload["subscription_data[metadata][owner_id]"] == str(owner)
    with sessions.begin() as session:
        billing.checkout(
            session, settings, provider, owner, CheckoutRequest(plan="pro", command_id=uuid4())
        )
    assert sum(path == "/v1/checkout/sessions" for _, path, _, _ in provider.calls) == 1


def test_checkout_other_customer_coupon_refused(commercial):
    settings, sessions, owner = commercial
    with sessions.begin() as session, pytest.raises(DomainError):
        billing.checkout(
            session,
            settings,
            Provider(owner),
            owner,
            CheckoutRequest(plan="pro", command_id=uuid4(), promotion_id="promo_fixture"),
        )


@pytest.mark.parametrize("mutate", ["owner", "customer", "multiple_items", "live"])
def test_reconciliation_refuses_ownership_and_shape(commercial, mutate):
    settings, sessions, owner = commercial
    provider = Provider(owner)
    if mutate == "owner":
        provider.subscription["metadata"]["owner_id"] = str(uuid4())
    if mutate == "customer":
        provider.subscription["customer"] = "cus_other"
    if mutate == "multiple_items":
        provider.subscription["items"]["data"] *= 2
    if mutate == "live":
        provider.subscription["livemode"] = True
    with sessions.begin() as session, pytest.raises(DomainError):
        billing.reconcile(
            session, settings, provider, session.get(BillingAccount, owner), "sub_fixture"
        )
    with sessions() as session:
        assert session.get(UserQuota, owner).plan_id == "free"


def test_webhook_duplicate_and_out_of_order_use_provider_truth(commercial):
    settings, sessions, owner = commercial
    provider = Provider(owner)
    with sessions.begin() as session:
        assert not billing.process_event(session, settings, provider, event())["duplicate"]
        assert session.get(UserQuota, owner).plan_id == "pro"
    with sessions.begin() as session:
        assert billing.process_event(session, settings, provider, event())["duplicate"]
    provider.subscription["status"] = "canceled"
    older = event(identity="evt_old")
    older["created"] -= 3600
    with sessions.begin() as session:
        billing.process_event(session, settings, provider, older)
        assert session.get(UserQuota, owner).plan_id == "free"
        assert session.get(BillingAccount, owner).status == "canceled"


@pytest.mark.parametrize("cause", ["failed", "refunded", "unpaid", "expired", "trial"])
def test_paid_entitlement_is_revoked_conservatively(commercial, cause):
    settings, sessions, owner = commercial
    provider = Provider(owner)
    if cause == "failed":
        provider.subscription["status"] = "past_due"
    if cause == "unpaid":
        provider.invoice["paid"] = False
    if cause == "refunded":
        provider.charge["refunded"] = True
    if cause == "trial":
        provider.subscription["status"] = "trialing"
    if cause == "expired":
        provider.subscription["items"]["data"][0]["current_period_end"] = int(time.time()) - 1
    with sessions.begin() as session:
        billing.process_event(session, settings, provider, event())
        assert session.get(UserQuota, owner).plan_id == "free"


def test_unknown_customer_does_not_bind_by_forged_owner_metadata(commercial):
    settings, sessions, owner = commercial
    with sessions.begin() as session:
        billing.process_event(
            session,
            settings,
            Provider(owner),
            event(customer="cus_unknown", metadata={"owner_id": str(owner)}),
        )
        assert session.get(UserQuota, owner).plan_id == "free"
        assert session.get(BillingEvent, "evt_fixture").owner_id is None


def test_invoice_and_refund_ledger_do_not_count_cumulative_twice(commercial):
    settings, sessions, owner = commercial
    provider = Provider(owner)
    with sessions.begin() as session:
        for identity in ("evt_invoice1", "evt_invoice2"):
            billing.process_event(
                session,
                settings,
                provider,
                event(
                    "invoice.paid",
                    identity,
                    id="in_fixture",
                    subscription="sub_fixture",
                    amount_paid=100,
                    currency="brl",
                ),
            )
        for identity, refunded in (("evt_refund1", 20), ("evt_refund2", 50)):
            billing.process_event(
                session,
                settings,
                provider,
                event(
                    "charge.refunded",
                    identity,
                    id="ch_fixture",
                    amount_refunded=refunded,
                    currency="brl",
                ),
            )
        assert session.get(BillingEvent, "evt_invoice2").amount_cents == 0
        assert session.get(BillingEvent, "evt_refund2").amount_cents == 30


def test_undefined_prices_disabled_local_and_manual_plan_preserved(commercial):
    settings, sessions, owner = commercial
    provider = Provider(owner)
    with sessions.begin() as session, pytest.raises(DomainError):
        billing.checkout(
            session,
            settings.model_copy(update={"stripe_pro_price_id": None}),
            provider,
            owner,
            CheckoutRequest(plan="pro", command_id=uuid4()),
        )
    assert not provider.calls
    assert not billing.enabled(settings.model_copy(update={"deployment_mode": "local"}))


def test_coupon_is_test_only_once_customer_scoped_expiring_and_revocable(commercial):
    settings, _, _ = commercial
    calls = []

    def respond(request):
        calls.append(request)
        if request.url.path == "/v1/coupons":
            assert b"duration=once" in request.content and b"percent_off=30" in request.content
            return httpx.Response(200, json={"id": "coupon_fixture", "livemode": False})
        if request.url.path == "/v1/promotion_codes":
            assert (
                b"customer=cus_fixture" in request.content
                and b"max_redemptions=1" in request.content
            )
            assert b"expires_at=" in request.content and b"coupon=coupon_fixture" in request.content
            return httpx.Response(
                200, json={"id": "promo_fixture", "code": "TESTONCE", "livemode": False}
            )
        assert (
            request.url.path == "/v1/promotion_codes/promo_fixture"
            and request.content == b"active=false"
        )
        return httpx.Response(200, json={"id": "promo_fixture", "active": False, "livemode": False})

    provider = billing.StripeTestProvider(settings, transport=httpx.MockTransport(respond))
    code = provider.create_promotion_code("cus_fixture", 30, utcnow() + timedelta(days=7), uuid4())
    assert code["code"] == "TESTONCE"
    assert provider.deactivate_promotion_code(code["id"], uuid4())["active"] is False
    assert all(request.headers.get("Idempotency-Key") for request in calls)


def test_account_deletion_cancels_before_mapping_is_lost(commercial):
    settings, sessions, owner = commercial

    class CancelProvider:
        def request(self, method, path, **kwargs):
            assert method == "DELETE" and path == "/v1/subscriptions/sub_fixture"
            assert kwargs["idempotency_key"].startswith("studio-delete-account-")
            return {"id": "sub_fixture", "customer": "cus_fixture", "status": "canceled", "livemode": False,
                    "created": int(time.time()) - 1000, "ended_at": int(time.time())}

    with sessions.begin() as session:
        row = session.get(BillingAccount, owner)
        row.subscription_id, row.status = "sub_fixture", "active"
        billing.cancel_for_deletion(session, settings, CancelProvider(), owner)
        assert row.status == "canceled"


def test_missing_webhook_cannot_extend_paid_entitlement_past_period(commercial):
    from backend.services import quotas

    settings, sessions, owner = commercial
    with sessions.begin() as session:
        billing.process_event(session, settings, Provider(owner), event())
        assert quotas.limits(session, settings, owner)["plan"] == "pro"
        assert (
            quotas.limits(session, settings, owner, now=utcnow() + timedelta(days=3))["plan"]
            == "free"
        )


@pytest.mark.parametrize("state", ["open", "complete", "expired"])
def test_account_deletion_fences_checkout_even_before_webhook(commercial, state):
    settings, sessions, owner = commercial
    calls = []

    class DeletionProvider:
        def request(self, method, path, **kwargs):
            calls.append((method, path))
            if method == "GET":
                assert path == "/v1/checkout/sessions/cs_test_pending"
                return {"id": "cs_test_pending", "customer": "cus_fixture",
                        "client_reference_id": str(owner), "livemode": False,
                        "mode": "subscription", "status": state, "subscription": "sub_pending"}
            if method == "POST":
                assert path == "/v1/checkout/sessions/cs_test_pending/expire"
                assert kwargs["idempotency_key"].startswith("studio-expire-account-")
                return {"id": "cs_test_pending", "status": "expired", "livemode": False}
            assert method == "DELETE" and path == "/v1/subscriptions/sub_pending"
            return {"id": "sub_pending", "customer": "cus_fixture", "status": "canceled",
                    "livemode": False, "created": int(time.time()) - 1000,
                    "ended_at": int(time.time())}

    with sessions.begin() as session:
        row = session.get(BillingAccount, owner)
        row.pending_checkout_id, row.pending_checkout_plan = "cs_test_pending", "pro"
        billing.cancel_for_deletion(session, settings, DeletionProvider(), owner)
        assert row.pending_checkout_id is None
        if state == "complete":
            assert row.status == "canceled" and row.subscription_id == "sub_pending"
    assert len(calls) == (1 if state == "expired" else 2)


@pytest.mark.parametrize("failure", ["different_owner", "raced_completion", "provider_error"])
def test_unconfirmed_checkout_blocks_account_deletion_and_preserves_mapping(commercial, failure):
    settings, sessions, owner = commercial

    class DeletionProvider:
        def request(self, method, path, **kwargs):
            if method == "GET":
                return {"id": "cs_test_pending", "customer": "cus_fixture",
                        "client_reference_id": str(uuid4()) if failure == "different_owner" else str(owner),
                        "livemode": False, "mode": "subscription", "status": "open"}
            assert method == "POST" and path.endswith("/expire")
            if failure == "provider_error":
                raise DomainError("BILLING_PROVIDER_UNAVAILABLE", "Indisponível", 503)
            return {"id": "cs_test_pending", "status": "complete", "livemode": False}

    with sessions.begin() as session:
        row = session.get(BillingAccount, owner)
        row.pending_checkout_id, row.pending_checkout_plan = "cs_test_pending", "pro"
    with pytest.raises(DomainError), sessions.begin() as session:
        billing.cancel_for_deletion(session, settings, DeletionProvider(), owner)
    with sessions() as session:
        assert session.get(BillingAccount, owner).pending_checkout_id == "cs_test_pending"
        assert not session.get(User, owner).disabled


def test_deletion_also_cancels_a_free_entitlement_with_an_active_subscription(commercial):
    settings, sessions, owner = commercial

    class DeletionProvider:
        def request(self, method, path, **kwargs):
            assert method == "DELETE" and path == "/v1/subscriptions/sub_fixture"
            return {"id": "sub_fixture", "customer": "cus_fixture", "status": "canceled",
                    "livemode": False, "created": int(time.time()) - 1000,
                    "ended_at": int(time.time())}

    with sessions.begin() as session:
        row = session.get(BillingAccount, owner)
        row.subscription_id, row.status = "sub_fixture", "free"
        billing.cancel_for_deletion(session, settings, DeletionProvider(), owner)
        assert row.status == "canceled"


@pytest.mark.parametrize("flag", ["billing_enabled", "commercial_enabled"])
@pytest.mark.parametrize("pending", [False, True])
def test_disabled_billing_blocks_deletion_when_an_orphaned_checkout_or_subscription_would_remain(commercial, flag, pending):
    settings, sessions, owner = commercial
    settings = settings.model_copy(update={flag: False})
    with sessions.begin() as session:
        row = session.get(BillingAccount, owner)
        if pending:
            row.pending_checkout_id = "cs_test_pending"
        else:
            row.subscription_id, row.status = "sub_fixture", "active"
    with pytest.raises(DomainError, match="BILLING_CANCELLATION_REQUIRED"), sessions.begin() as session:
        billing.cancel_for_deletion(session, settings, None, owner)
    with sessions() as session:
        assert not session.get(User, owner).disabled


def test_free_account_deletion_does_not_need_a_configured_payment_key(commercial):
    settings, sessions, owner = commercial
    settings = settings.model_copy(update={"stripe_test_secret_key": SecretStr("")})
    with sessions.begin() as session:
        billing.cancel_for_deletion(session, settings, None, owner)
        assert session.get(BillingAccount, owner).subscription_id is None


def test_billing_actions_are_rate_limited_and_fail_closed_without_redis(commercial):
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient
    from test_cloud_mode import FakeRedis

    from backend.api.billing import register_billing_routes
    from backend.api.security import current_user

    settings, sessions, owner = commercial
    app, redis, provider = FastAPI(), FakeRedis(), Provider(owner)
    app.state.settings, app.state.billing_provider = settings, provider
    app.state.redis_factory = lambda: redis
    app.dependency_overrides[current_user] = lambda: owner

    @app.exception_handler(DomainError)
    async def domain_error(_, exc):
        return JSONResponse({"error": {"code": exc.code}}, exc.status_code)

    register_billing_routes(app, settings, sessions)
    with TestClient(app) as client:
        for _ in range(10):
            response = client.post("/v1/billing/checkout", json={"plan": "pro", "command_id": str(uuid4())})
            assert response.status_code == 200
        calls = len(provider.calls)
        assert client.post("/v1/billing/checkout", json={"plan": "pro", "command_id": str(uuid4())}).status_code == 429
        assert len(provider.calls) == calls
        redis.fail = True
        assert client.post("/v1/billing/checkout", json={"plan": "pro", "command_id": str(uuid4())}).status_code == 503
