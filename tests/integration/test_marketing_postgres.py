"""Real PostgreSQL consent races, restricted to the guarded disposable test database.

All owners, email messages and provider responses are synthetic and remain local.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event, current_thread

import pytest
from sqlalchemy import event, select
from test_postgres import postgres_state as postgres_state
from test_postgres import seed

from backend.models import BillingAccount, MarketingPreference, ReengagementOffer, User, utcnow
from backend.schemas.administration import CampaignCommand, MarketingConsent, Unsubscribe
from backend.services import marketing

pytestmark = pytest.mark.postgres


@pytest.fixture
def campaign_state(postgres_state):
    engine, sessions, settings, _ = postgres_state
    owner, _, _ = seed(sessions)
    settings = settings.model_copy(update={"deployment_mode": "cloud", "commercial_enabled": True,
        "billing_enabled": True, "email_enabled": True, "marketing_enabled": True})
    with sessions.begin() as session:
        user = session.get(User, owner)
        user.email, user.email_verified_at = "fixture@example.invalid", utcnow()
        user.created_at = utcnow() - timedelta(days=20)
        marketing.set_preference(session, owner, MarketingConsent(email_consent=True, analytics_consent=True))
        campaign = marketing.save_campaign(session, CampaignCommand(title="Retorno fictício",
            enabled=True, reason="Teste de concorrência com consentimento fictício"))
        offer = ReengagementOffer(campaign_id=campaign.id, user_id=owner,
                                   expires_at=utcnow() + timedelta(days=7))
        session.add(offer)
        session.flush()
        identity = offer.id
        click = marketing.token(settings, offer, "click")
        unsubscribe = Unsubscribe(offer_id=identity, token=marketing.token(settings, offer, "unsubscribe"))
    return engine, sessions, settings, owner, identity, click, unsubscribe


class OfflineProvider:
    def __init__(self):
        self.calls = []

    def create_customer(self, owner_id):
        self.calls.append("customer")
        return {"id": f"cus_{owner_id.hex}"}

    def create_promotion_code(self, customer_id, percent_off, expires_at, command_id):
        self.calls.append("promotion")
        return {"id": f"promo_{command_id.replace('-', '')}", "code": "FICTITIOUS30"}


def owner_wait_observer(engine, prefix, waiting):
    def before_query(connection, cursor, statement, parameters, context, many):
        if current_thread().name.startswith(prefix) and "FROM users" in statement and "FOR UPDATE" in statement:
            waiting.set()
    event.listen(engine, "before_cursor_execute", before_query)
    return before_query


def test_unsubscribe_committed_while_queue_waits_prevents_coupon_and_email(campaign_state):
    engine, sessions, settings, owner, identity, _, unsubscribe = campaign_state
    provider, messages, waiting = OfflineProvider(), [], Event()
    observer = owner_wait_observer(engine, "queue-race", waiting)
    def queue():
        with sessions.begin() as session:
            return marketing.queue_offer(session, settings, provider,
                lambda *args, **kwargs: messages.append((args, kwargs)) or True, identity)
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="queue-race") as pool:
            with sessions.begin() as revoker:
                revoker.get(User, owner, with_for_update=True)
                pending = pool.submit(queue)
                assert waiting.wait(timeout=5)
                assert marketing.unsubscribe(revoker, settings, unsubscribe)["unsubscribed"]
            assert pending.result(timeout=10) is False
        assert provider.calls == messages == []
        with sessions() as session:
            assert session.get(ReengagementOffer, identity).status == "revoked"
            assert not session.get(MarketingPreference, owner).email_consent
    finally:
        event.remove(engine, "before_cursor_execute", observer)


def test_analytics_revocation_committed_while_click_waits_prevents_recording(campaign_state):
    engine, sessions, settings, owner, identity, click, _ = campaign_state
    with sessions.begin() as session:
        offer = session.get(ReengagementOffer, identity)
        offer.status, offer.promotion_id, offer.promotion_code = "queued", "promo_fixture", "FICTITIOUS30"
    waiting = Event()
    observer = owner_wait_observer(engine, "click-race", waiting)
    def click_offer():
        with sessions.begin() as session:
            return marketing.engage(session, settings, identity, click, "click")
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="click-race") as pool:
            with sessions.begin() as revoker:
                revoker.get(User, owner, with_for_update=True)
                pending = pool.submit(click_offer)
                assert waiting.wait(timeout=5)
                marketing.set_preference(revoker, owner,
                    MarketingConsent(email_consent=False, analytics_consent=False))
            assert pending.result(timeout=10)["recorded"] is False
        with sessions() as session:
            assert session.get(ReengagementOffer, identity).clicked_at is None
    finally:
        event.remove(engine, "before_cursor_execute", observer)


def test_concurrent_queue_replay_emits_only_one_coupon_and_one_email(campaign_state):
    _, sessions, settings, _, identity, _, _ = campaign_state
    provider, messages, start = OfflineProvider(), [], Barrier(2)
    def queue():
        start.wait(timeout=5)
        with sessions.begin() as session:
            return marketing.queue_offer(session, settings, provider,
                lambda *args, **kwargs: messages.append((args, kwargs)) or True, identity)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: queue(), range(2)))
    assert sorted(results) == [False, True]
    assert provider.calls.count("promotion") == len(messages) == 1
    with sessions() as session:
        offer = session.get(ReengagementOffer, identity)
        assert offer.status == "queued" and offer.queued_at is not None
        assert session.scalar(select(BillingAccount)) is not None
