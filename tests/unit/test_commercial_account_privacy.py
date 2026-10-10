"""Fictional account exports/deletion and payment failure fences; no external service calls."""

from datetime import timedelta

from sqlalchemy import select
from test_account_data import site as site
from test_account_flows import PASSWORD, login, verified_account
from test_cloud_mode import ORIGIN

from backend.core.errors import DomainError
from backend.models import (
    AccountActivity,
    BillingAccount,
    BillingEvent,
    MarketingCampaign,
    MarketingPreference,
    ReengagementOffer,
    User,
    utcnow,
)


def seed_private_records(app, owner):
    with app.state.session_factory.begin() as session:
        campaign = MarketingCampaign(title="Campanha fictícia", subject="Retorno fictício", body="Cupom {code}")
        session.add(campaign)
        session.flush()
        session.add(MarketingPreference(user_id=owner, email_consent=True, analytics_consent=False))
        session.add(AccountActivity(user_id=owner))
        session.add(ReengagementOffer(user_id=owner, campaign_id=campaign.id, expires_at=utcnow() + timedelta(days=7)))
        session.add(BillingAccount(user_id=owner, customer_id="cus_private_fixture", status="canceled", plan_id="free"))
        session.add(BillingEvent(event_id="evt_private_fixture", owner_id=owner, event_type="invoice.paid",
                                 amount_cents=1234, currency="brl", created_at=utcnow()))


def test_export_includes_consents_activity_and_owned_offer_without_capabilities(site):
    app, _, _, _ = site
    owner = verified_account(app, "privacy@example.invalid")
    seed_private_records(app, owner)
    response = login(app, "privacy@example.invalid").get("/v1/account/export")
    assert response.status_code == 200
    data = response.json()
    assert data["marketing"]["email_consent"] is True
    assert data["marketing"]["analytics_consent"] is False
    assert len(data["marketing"]["offers"]) == 1
    assert data["last_seen_at"] and data["billing"]["status"] == "canceled"
    assert "token" not in response.text and "cus_private_fixture" not in response.text


def test_requested_purge_removes_marketing_and_provider_mapping_preserves_financial_delta(site):
    app, _, _, _ = site
    owner = verified_account(app, "purge@example.invalid")
    seed_private_records(app, owner)
    response = login(app, "purge@example.invalid").post("/v1/account/deletion", headers=ORIGIN,
        json={"current_password": PASSWORD, "confirmation": "EXCLUIR"})
    assert response.status_code == 202
    assert app.state.account_purger.tick(force=True) == 1
    with app.state.session_factory() as session:
        assert session.get(User, owner).email is None
        for model in (MarketingPreference, AccountActivity, BillingAccount):
            assert session.get(model, owner) is None
        assert session.scalar(select(ReengagementOffer).where(ReengagementOffer.user_id == owner)) is None
        event = session.get(BillingEvent, "evt_private_fixture")
        assert event.owner_id is None and event.amount_cents == 1234


def test_provider_failure_leaves_account_enabled_and_subscription_mapping_intact(site):
    app, settings, _, mail = site
    owner = verified_account(app, "paying@example.invalid")
    settings.commercial_enabled = settings.billing_enabled = True
    with app.state.session_factory.begin() as session:
        session.add(BillingAccount(user_id=owner, customer_id="cus_fixture", subscription_id="sub_fixture", status="active"))
    class UnavailableProvider:
        def request(self, *args, **kwargs):
            raise DomainError("BILLING_UNAVAILABLE", "Provedor fictício indisponível.", 503)
    app.state.billing_provider = UnavailableProvider()
    client = login(app, "paying@example.invalid")
    response = client.post("/v1/account/deletion", headers=ORIGIN,
        json={"current_password": PASSWORD, "confirmation": "EXCLUIR"})
    assert response.status_code == 503
    assert client.get("/v1/auth/me").status_code == 200
    with app.state.session_factory() as session:
        assert session.get(User, owner).deletion_requested_at is None
        assert session.get(BillingAccount, owner).subscription_id == "sub_fixture"
    assert not mail.sent
