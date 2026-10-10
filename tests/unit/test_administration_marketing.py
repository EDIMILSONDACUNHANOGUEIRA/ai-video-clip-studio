"""Fictitious accounts, no SMTP or provider network. Real database assertions and HTTP boundaries."""

from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from test_cloud_mode import ORIGIN, account, signed_in
from test_cloud_mode import cloud as cloud

from backend.core.errors import DomainError
from backend.models import (
    AdminAuditEvent,
    BillingAccount,
    BillingEvent,
    MarketingPreference,
    Plan,
    Project,
    ReengagementOffer,
    SubscriptionHistory,
    User,
    UserQuota,
    VisitEvent,
    utcnow,
)
from backend.schemas.administration import (
    CampaignCommand,
    MarketingConsent,
    Unsubscribe,
    Visit,
)
from backend.services import administration, marketing
from workers.mail.messages import MailRequest, compose


@pytest.fixture
def site(cloud):
    app, settings, redis = cloud
    settings.administration_enabled = True
    administrator = account(app, "admin@example.invalid", role="admin")
    person = account(app, "person@example.invalid")
    return app, settings, administrator, person


def test_normal_account_cannot_read_dashboard_users_audit_or_campaigns(site):
    app, _, _, _ = site
    with signed_in(app, "person@example.invalid") as client:
        for path in ("dashboard", "users", "audit", "campaigns", "plans"):
            response = client.get(f"/v1/admin/{path}")
            assert response.status_code == 403, response.text
    with app.state.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(AdminAuditEvent)) == 0


def test_cross_user_projects_require_admin_reason_and_leave_audit(site):
    app, _, actor, owner = site
    with app.state.session_factory.begin() as session:
        project = Project(user_id=owner, title="Projeto fictício da segunda conta")
        session.add(project)
    with signed_in(app, "admin@example.invalid") as client:
        normal = client.get(f"/v1/projects/{project.id}")
        assert normal.status_code == 404  # admin role never weakens the ordinary ownership boundary
        denied = client.post(f"/v1/admin/users/{owner}/projects", json={"reason": "x"}, headers=ORIGIN)
        assert denied.status_code == 422
        found = client.post(f"/v1/admin/users/{owner}/projects", json={"reason": "Suporte solicitado pela conta fictícia"}, headers=ORIGIN)
        assert found.status_code == 200 and found.json()[0]["id"] == str(project.id)
    with app.state.session_factory() as session:
        events = session.scalars(select(AdminAuditEvent)).all()
        assert len(events) == 1 and events[0].actor_id == actor and events[0].target_id == owner


def test_disable_invalidates_existing_cookie_and_audit_hides_password(site):
    app, _, _, owner = site
    user_client = signed_in(app, "person@example.invalid")
    with signed_in(app, "admin@example.invalid") as client:
        response = client.patch(f"/v1/admin/users/{owner}", json={"disabled": True, "reason": "Suspensão solicitada no teste"}, headers=ORIGIN)
        assert response.status_code == 200
        created = client.post("/v1/admin/users", json={"email": "created@example.invalid", "password": "long-fictitious-password-123", "reason": "Criar conta fictícia para teste"}, headers=ORIGIN)
        assert created.status_code == 201 and created.json()["email_verified"] is False
    assert user_client.get("/v1/auth/me").status_code == 401
    with app.state.session_factory() as session:
        rows = session.scalars(select(AdminAuditEvent)).all()
        assert "password" not in str([row.details for row in rows]).lower()


def test_last_admin_and_self_lockout_refused(site):
    app, _, actor, _ = site
    with signed_in(app, "admin@example.invalid") as client:
        response = client.patch(f"/v1/admin/users/{actor}", json={"role": "user", "reason": "Teste de proteção contra bloqueio"}, headers=ORIGIN)
        assert response.status_code == 409 and response.json()["error"]["code"] == "LAST_ADMIN_REQUIRED"
        account(app, "other-admin@example.invalid", role="admin")
        response = client.patch(f"/v1/admin/users/{actor}", json={"disabled": True, "reason": "Teste de proteção contra bloqueio"}, headers=ORIGIN)
        assert response.status_code == 409 and response.json()["error"]["code"] == "ADMIN_SELF_LOCKOUT"


def test_grant_plan_and_quota_overrides_but_not_provider_managed_subscription(site):
    app, _, _, owner = site
    with app.state.session_factory.begin() as session:
        session.add(Plan(id="pro", title="Plano fictício Pro", period_days=30))
    with signed_in(app, "admin@example.invalid") as client:
        response = client.post(f"/v1/admin/users/{owner}/grant", json={"plan": "pro", "storage_bytes": 1000, "reason": "Concessão fictícia aprovada para teste"}, headers=ORIGIN)
        assert response.status_code == 200 and response.json()["plan"] == "pro"
        with app.state.session_factory.begin() as session:
            assert session.get(UserQuota, owner).storage_bytes == 1000
            session.add(BillingAccount(user_id=owner, status="active", plan_id="pro"))
        blocked = client.post(f"/v1/admin/users/{owner}/grant", json={"plan": "free", "reason": "Não sobrescrever assinatura existente"}, headers=ORIGIN)
        assert blocked.status_code == 409


def test_metrics_money_preserves_native_currency_delta_ledger_and_unknown_prices(site):
    app, settings, actor, owner = site
    now = utcnow()
    with app.state.session_factory.begin() as session:
        session.add(BillingAccount(user_id=owner, status="active", plan_id="pro", amount_cents=1001,
                                  currency="brl", billing_interval="year", interval_count=1,
                                  current_period_end=now + timedelta(days=10)))
        session.add(BillingAccount(user_id=actor, status="active", plan_id="studio"))
        for identifier, kind, amount, currency in (("evt_paid1", "invoice.paid", 5000, "brl"),
                         ("evt_paid2", "invoice.paid", 300, "usd"), ("evt_refund1", "charge.refunded", 1000, "brl"),
                         ("evt_refund2", "charge.refunded", 500, "brl")):
            session.add(BillingEvent(event_id=identifier, owner_id=owner, event_type=kind, amount_cents=amount,
                        currency=currency, created_at=now, resource_id="ch_same" if "refund" in identifier else identifier))
    with signed_in(app, "admin@example.invalid") as client:
        response = client.get("/v1/admin/dashboard")
        assert response.status_code == 200, response.text
        value = response.json()
        assert value["paid_cents_by_currency"] == {"brl": 5000, "usd": 300}
        assert value["refunds_cents_by_currency"] == {"brl": 1500}
        assert value["mrr_unknown_subscriptions"] == 1
        assert value["mrr_cents_by_currency"]["brl"].startswith("83.4166")
        assert value["estimated_cost_cents"] == {"cpu_render": None, "gpu": None}


def test_visit_requires_separate_consent_and_daily_hash_not_raw_id(site):
    app, settings, _, owner = site
    body = Visit(visitor_id=uuid4(), event="visit")
    with app.state.session_factory.begin() as session:
        assert marketing.record_visit(session, settings, owner, body) == {"recorded": False}
        marketing.set_preference(session, owner, MarketingConsent(email_consent=False, analytics_consent=True))
        assert marketing.record_visit(session, settings, owner, body) == {"recorded": True}
        assert marketing.record_visit(session, settings, owner, body) == {"recorded": True}
    with app.state.session_factory() as session:
        rows = session.scalars(select(VisitEvent)).all()
        assert len(rows) == 1 and str(body.visitor_id) not in rows[0].visitor_hash


@pytest.mark.parametrize("value", ["{email}", "{discount.__class__}", "{code!r}", "<script>bad</script>", "https://evil.example/", "{code:>10000000}"])
def test_campaign_rejects_html_external_links_and_template_expressions(value):
    with pytest.raises(ValidationError):
        CampaignCommand(title="Campanha fictícia", body=f"Use o seu desconto: {value}", reason="Teste de validação da campanha")


class FakeProvider:
    def __init__(self):
        self.promotions = []

    def create_customer(self, owner_id):
        return {"id": f"cus_{owner_id.hex}"}

    def create_promotion_code(self, customer_id, percent_off, expires_at, command_id):
        self.promotions.append((customer_id, percent_off, expires_at, command_id))
        return {"id": f"promo_{command_id.replace('-', '')}", "code": "FICTITIOUS30"}

    def request(self, *args, **kwargs):
        return {"times_redeemed": 0}


def ready_campaign(site):
    app, settings, _, owner = site
    settings.commercial_enabled = settings.billing_enabled = settings.email_enabled = settings.marketing_enabled = True
    with app.state.session_factory.begin() as session:
        user = session.get(User, owner)
        user.created_at = utcnow() - timedelta(days=20)
        marketing.set_preference(session, owner, MarketingConsent(email_consent=True, analytics_consent=False))
        row = marketing.save_campaign(session, CampaignCommand(title="Retorno fictício", enabled=True, reason="Teste de campanha com consentimento"))
        return row.id


def test_campaign_only_consent_inactive_unique_coupon_retry_and_valid_mail(site):
    ready_campaign(site)
    app, settings, _, owner = site
    provider, messages = FakeProvider(), []
    def mail(kind, address, **fields):
        request = MailRequest(kind=kind, to=address, **fields)
        messages.append(compose(request, sender="studio@example.invalid", base_url="https://testserver"))
        return True
    first = marketing.run_campaigns(app.state.session_factory, settings, provider=provider, notify=mail)
    second = marketing.run_campaigns(app.state.session_factory, settings, provider=provider, notify=mail)
    assert first == {"prepared": 1, "queued": 1, "converted": 0}
    assert second == {"prepared": 0, "queued": 0, "converted": 0}
    assert len(provider.promotions) == len(messages) == 1
    customer, percent, expires, command = provider.promotions[0]
    assert percent == 30 and (expires - utcnow()).days == 6
    text = messages[0].get_body(preferencelist=("plain",)).get_content()
    assert "FICTITIOUS30" in text and "/descadastrar#offer=" in text
    assert messages[0]["List-Unsubscribe"].startswith("<https://testserver/descadastrar#")


def test_public_capability_bound_to_action_tracking_consent_and_unsubscribe_even_expired(site):
    ready_campaign(site)
    app, settings, _, owner = site
    marketing.run_campaigns(app.state.session_factory, settings, provider=FakeProvider(), notify=lambda *args, **kwargs: True)
    with app.state.session_factory.begin() as session:
        row = session.scalar(select(ReengagementOffer))
        assert marketing.engage(session, settings, row.id, marketing.token(settings, row, "click"), "click")["recorded"] is False
        with pytest.raises(DomainError, match="LINK_INVALID"):
            marketing.engage(session, settings, row.id, marketing.token(settings, row, "unsubscribe"), "click")
        prefs = session.get(MarketingPreference, owner)
        prefs.analytics_consent = True
        assert marketing.engage(session, settings, row.id, marketing.token(settings, row, "click"), "click")["recorded"] is True
        row.expires_at = utcnow() - timedelta(days=1)
        body = Unsubscribe(offer_id=row.id, token=marketing.token(settings, row, "unsubscribe"))
        assert marketing.unsubscribe(session, settings, body) == {"unsubscribed": True}
        assert not session.get(MarketingPreference, owner).email_consent


def test_activity_prevents_campaign_after_login(site):
    ready_campaign(site)
    app, settings, _, owner = site
    with app.state.session_factory.begin() as session:
        administration.note_activity(session, owner)
    assert marketing.prepare_offers(app.state.session_factory, settings) == []


def test_unsubscribe_http_forged_token_changes_nothing(site):
    ready_campaign(site)
    app, settings, _, owner = site
    marketing.run_campaigns(app.state.session_factory, settings, provider=FakeProvider(), notify=lambda *args, **kwargs: True)
    from fastapi.testclient import TestClient
    with app.state.session_factory() as session:
        row = session.scalar(select(ReengagementOffer))
        offer_id = str(row.id)
    with TestClient(app, base_url="https://testserver") as client:
        result = client.post("/v1/marketing/unsubscribe", json={"offer_id": offer_id, "token": "0" * 64}, headers=ORIGIN)
        assert result.status_code == 404
    with app.state.session_factory() as session:
        assert session.get(MarketingPreference, owner).email_consent is True


def test_churn_uses_opening_cohort_and_refuses_unknown_ended_time(site):
    app, settings, actor, owner = site
    from datetime import UTC, datetime
    now = datetime(2026, 10, 20, tzinfo=UTC)
    with app.state.session_factory.begin() as session:
        for identifier, user_id, ended in (("sub_survivor", actor, None),
                                           ("sub_ended", owner, datetime(2026, 10, 3, tzinfo=UTC))):
            session.add(SubscriptionHistory(subscription_id=identifier, user_id=user_id,
                started_at=datetime(2026, 9, 1, tzinfo=UTC), ended_at=ended,
                status="canceled" if ended else "active"))
        session.flush()
        result = administration.dashboard(session, settings, now=now)
        assert result["churn_rate"] == "50" and result["churn_opening_subscriptions"] == 2
        session.get(SubscriptionHistory, "sub_ended").ended_at = None
        session.flush()
        result = administration.dashboard(session, settings, now=now)
        assert result["churn_rate"] is None and result["churn_unknown_history"] == 1


def test_plan_configuration_round_trip_preserves_period_and_audit(site):
    app, _, _, _ = site
    with signed_in(app, "admin@example.invalid") as client:
        body = {"title": "Plano fictício anual", "period_days": 365, "storage_bytes": 4096,
                "reason": "Configuração fictícia autorizada no teste"}
        assert client.put("/v1/admin/plans/custom", json=body, headers=ORIGIN).status_code == 200
        plan = next(p for p in client.get("/v1/admin/plans").json() if p["id"] == "custom")
        assert plan["period_days"] == 365 and plan["storage_bytes"] == 4096
        body["period_days"] = 367
        assert client.put("/v1/admin/plans/custom", json=body, headers=ORIGIN).status_code == 422


@pytest.mark.parametrize("analytics,customer,redeemed,expected", [
    (False, "same", 1, 0), (True, "wrong", 1, 0), (True, "same", True, 0),
    (True, "same", 1, 1)])
def test_campaign_conversion_requires_consent_and_verified_customer(site, analytics, customer, redeemed, expected):
    ready_campaign(site)
    app, settings, _, owner = site
    class RedemptionProvider(FakeProvider):
        def request(self, *args, **kwargs):
            return {"times_redeemed": redeemed,
                    "customer": f"cus_{owner.hex}" if customer == "same" else "cus_other"}
    provider = RedemptionProvider()
    marketing.run_campaigns(app.state.session_factory, settings, provider=provider, notify=lambda *args, **kw: True)
    with app.state.session_factory.begin() as session:
        marketing.set_preference(session, owner, MarketingConsent(email_consent=True, analytics_consent=analytics))
    result = marketing.run_campaigns(app.state.session_factory, settings, provider=provider, notify=lambda *args, **kw: True)
    assert result["converted"] == expected
    with app.state.session_factory() as session:
        assert bool(session.scalar(select(ReengagementOffer)).converted_at) is bool(expected)
