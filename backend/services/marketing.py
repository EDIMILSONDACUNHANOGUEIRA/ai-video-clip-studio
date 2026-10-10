"""Opt-in campaigns; test-provider coupons and bounded, idempotent preparation.

Marketing is independent of transactional account emails. No analytics event is stored without
explicit consent; random visitor identifiers are HMACed with a daily salt. Tokens live in email
fragments and POST bodies, never query strings or logs.
"""

import hashlib
import hmac
import re
from datetime import timedelta

from sqlalchemy import select

from backend.core.errors import DomainError
from backend.models import (
    AccountActivity,
    BillingAccount,
    MarketingCampaign,
    MarketingPreference,
    ReengagementOffer,
    User,
    VisitEvent,
    utcnow,
)
from backend.services import billing


def enabled(settings):
    return bool(settings.marketing_enabled and settings.email_enabled and billing.enabled(settings))


def preference(session, owner_id, *, lock=False):
    if lock:
        session.scalar(select(User).where(User.id == owner_id).with_for_update())
    row = session.get(MarketingPreference, owner_id)
    if row is None:
        row = MarketingPreference(user_id=owner_id, email_consent=False, analytics_consent=False)
        session.add(row)
        session.flush()
    return row


def preference_view(row):
    return {"email_consent": row.email_consent, "analytics_consent": row.analytics_consent,
            "consented_at": row.consented_at, "unsubscribed_at": row.unsubscribed_at}


def set_preference(session, owner_id, body, *, now=None):
    now = now or utcnow()
    row = preference(session, owner_id, lock=True)
    if body.email_consent and not row.email_consent:
        row.consented_at, row.unsubscribed_at = now, None
    elif not body.email_consent:
        row.unsubscribed_at = now
    row.email_consent, row.analytics_consent, row.updated_at = body.email_consent, body.analytics_consent, now
    return preference_view(row)


def campaign_view(row):
    return {name: getattr(row, name) for name in (
        "id", "title", "subject", "body", "enabled", "inactivity_days", "discount_percent",
        "validity_days", "created_at", "updated_at")}


def save_campaign(session, body, *, identifier=None):
    row = session.get(MarketingCampaign, identifier, with_for_update=True) if identifier else MarketingCampaign()
    if row is None:
        raise DomainError("NOT_FOUND", "Campanha não encontrada.", 404)
    for name in ("title", "subject", "body", "enabled", "inactivity_days", "discount_percent", "validity_days"):
        setattr(row, name, getattr(body, name))
    row.updated_at = utcnow()
    session.add(row)
    session.flush()
    return row


def token(settings, row, action):
    value = f"studio-marketing-v1:{action}:{row.id}:{row.user_id}"
    return hmac.new(settings.session_secret.get_secret_value().encode(), value.encode(), hashlib.sha256).hexdigest()


def capability(session, settings, offer_id, supplied, action, *, lock=False):
    row = session.get(ReengagementOffer, offer_id, with_for_update=lock)
    if row is None or not hmac.compare_digest(token(settings, row, action), supplied):
        raise DomainError("LINK_INVALID", "Este link não é válido.", 404)
    return row


def unsubscribe(session, settings, body):
    row = capability(session, settings, body.offer_id, body.token, "unsubscribe")
    session.scalar(select(User).where(User.id == row.user_id).with_for_update())
    # Re-check after acquiring the owner lock; deletion may have removed this offer while waiting.
    row = capability(session, settings, body.offer_id, body.token, "unsubscribe", lock=True)
    prefs = preference(session, row.user_id)
    prefs.email_consent, prefs.unsubscribed_at, prefs.updated_at = False, utcnow(), utcnow()
    # Even an old/expired message lets a person unsubscribe. Already queued mail can be in transit.
    pending = session.scalars(select(ReengagementOffer).where(ReengagementOffer.user_id == row.user_id,
                                ReengagementOffer.status == "pending").with_for_update())
    for offer in pending:
        offer.status = "revoked"
    return {"unsubscribed": True}


def engage(session, settings, offer_id, supplied, action):
    row = capability(session, settings, offer_id, supplied, action)
    user = session.scalar(select(User).where(User.id == row.user_id).with_for_update())
    row = capability(session, settings, offer_id, supplied, action, lock=True)
    if row.status != "queued" or row.expires_at <= utcnow() or user is None or user.disabled:
        raise DomainError("OFFER_EXPIRED", "Esta oferta já encerrou.", 410)
    prefs = session.get(MarketingPreference, row.user_id)
    if prefs and prefs.email_consent and prefs.analytics_consent:
        name = {"open": "opened_at", "click": "clicked_at"}[action]
        if getattr(row, name) is None:
            setattr(row, name, utcnow())
    return {"recorded": bool(prefs and prefs.email_consent and prefs.analytics_consent),
            "coupon": row.promotion_code if action == "click" else None,
            "promotion_id": row.promotion_id if action == "click" else None,
            "destination": "/planos" if action == "click" else None}


def record_visit(session, settings, owner_id, body, *, now=None):
    # Read consent under the same owner lock used by revocation: a concurrent opt-out wins serially.
    session.scalar(select(User).where(User.id == owner_id).with_for_update())
    prefs = session.get(MarketingPreference, owner_id)
    if not prefs or not prefs.analytics_consent:
        return {"recorded": False}
    now = now or utcnow()
    day = now.date().isoformat()
    value = f"studio-visit:{day}:{body.visitor_id}"
    digest = hmac.new(settings.session_secret.get_secret_value().encode(), value.encode(), hashlib.sha256).hexdigest()
    exists = session.scalar(select(VisitEvent.id).where(VisitEvent.visitor_hash == digest,
                                VisitEvent.day == day, VisitEvent.event == body.event))
    if exists is None:
        session.add(VisitEvent(visitor_hash=digest, day=day, event=body.event, occurred_at=now))
    return {"recorded": True}


def eligible(session, user, campaign, now):
    prefs = session.get(MarketingPreference, user.id)
    account = session.get(BillingAccount, user.id)
    activity = session.get(AccountActivity, user.id)
    last = activity.last_seen_at if activity else user.created_at
    return bool(not user.disabled and user.role != "admin" and user.email and user.email_verified_at
                and prefs and prefs.email_consent and last <= now - timedelta(days=campaign.inactivity_days)
                and (account is None or account.status not in {"active", "trialing", "past_due"}))


def prepare_offers(sessions, settings, *, now=None):
    if not enabled(settings):
        return []
    now = now or utcnow()
    identifiers = []
    with sessions.begin() as session:
        campaigns = list(session.scalars(select(MarketingCampaign).where(MarketingCampaign.enabled.is_(True))
                                         .order_by(MarketingCampaign.created_at).limit(10)))
        for campaign in campaigns:
            # Consent and inactivity are filtered in SQL; bounded batches do not load all users.
            users = session.scalars(select(User).join(MarketingPreference)
                .outerjoin(AccountActivity).where(MarketingPreference.email_consent.is_(True),
                    User.disabled.is_(False), User.role != "admin", User.email_verified_at.is_not(None),
                    ((AccountActivity.last_seen_at <= now - timedelta(days=campaign.inactivity_days)) |
                     (AccountActivity.user_id.is_(None) & (User.created_at <= now - timedelta(days=campaign.inactivity_days)))))
                .where(~select(ReengagementOffer.id).where(ReengagementOffer.user_id == User.id,
                        ReengagementOffer.campaign_id == campaign.id).exists())
                .order_by(User.id).with_for_update(of=User, skip_locked=True).limit(settings.marketing_batch_size))
            for user in users:
                if not eligible(session, user, campaign, now):
                    continue
                row = ReengagementOffer(campaign_id=campaign.id, user_id=user.id,
                                         expires_at=now + timedelta(days=campaign.validity_days))
                session.add(row)
                session.flush()
                identifiers.append(row.id)
    # Offers are durable before contacting Stripe: retries reuse exactly the same idempotency keys.
    return identifiers


def queue_offer(session, settings, provider, notify, identifier, *, now=None):
    now = now or utcnow()
    offer = session.get(ReengagementOffer, identifier)
    if offer is None or offer.status != "pending":
        return False
    user = session.scalar(select(User).where(User.id == offer.user_id).with_for_update())
    # Always owner -> offer, matching unsubscribe and account deletion; refresh after lock wait.
    offer = session.scalar(select(ReengagementOffer).where(ReengagementOffer.id == identifier)
                           .with_for_update().execution_options(populate_existing=True))
    if offer is None or offer.status != "pending":
        return False
    campaign = session.get(MarketingCampaign, offer.campaign_id)
    if offer.expires_at <= now or user is None or not campaign.enabled or not eligible(session, user, campaign, now):
        offer.status = "revoked"
        return False
    customer = billing.ensure_customer(session, provider, user.id)
    if not offer.promotion_id:
        promo = provider.create_promotion_code(customer.customer_id, campaign.discount_percent,
                                               offer.expires_at, str(offer.id))
        offer.promotion_id = billing.provider_id(promo, "promo_")
        code = promo.get("code")
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", code):
            raise DomainError("BILLING_INVALID_RESOURCE", "O provedor respondeu com um cupom inválido.", 502)
        offer.promotion_code = code
    # The campaign body is validated at the API boundary and escaped by the isolated mail worker.
    text = campaign.body.format(discount=campaign.discount_percent, code=offer.promotion_code,
                                expires=offer.expires_at.date().isoformat())
    if notify("reengagement", user.email, offer_id=str(offer.id), campaign_subject=campaign.subject,
              campaign_body=text, offer_token=token(settings, offer, "click"),
              open_token=token(settings, offer, "open"),
              unsubscribe_token=token(settings, offer, "unsubscribe")):
        offer.status, offer.queued_at = "queued", now
        return True
    return False


def run_campaigns(sessions, settings, *, provider=None, notify=None):
    if not enabled(settings):
        return {"prepared": 0, "queued": 0, "converted": 0}
    from backend.services.mail import MailQueue
    provider = provider or billing.StripeTestProvider(settings)
    notify = notify or MailQueue(settings)
    prepared = prepare_offers(sessions, settings)
    with sessions() as session:
        pending = list(session.scalars(select(ReengagementOffer.id).where(ReengagementOffer.status == "pending")
                                      .order_by(ReengagementOffer.created_at).limit(settings.marketing_batch_size)))
    queued = converted = 0
    for identifier in pending:
        try:
            with sessions.begin() as session:
                queued += int(queue_offer(session, settings, provider, notify, identifier))
        except DomainError:
            break  # provider circuit breaker: avoid spending a timeout for every pending offer
    with sessions() as session:
        candidates = list(session.scalars(select(ReengagementOffer.id).where(ReengagementOffer.status == "queued",
            ReengagementOffer.converted_at.is_(None), ReengagementOffer.promotion_id.is_not(None))
            .order_by(ReengagementOffer.created_at).limit(settings.marketing_batch_size)))
    for identifier in candidates:
        with sessions.begin() as session:
            row = session.get(ReengagementOffer, identifier)
            if row is None:
                continue
            user = session.scalar(select(User).where(User.id == row.user_id).with_for_update(skip_locked=True))
            if user is None or user.disabled:
                continue
            row = session.scalar(select(ReengagementOffer).where(ReengagementOffer.id == identifier)
                                 .with_for_update().execution_options(populate_existing=True))
            prefs = session.get(MarketingPreference, user.id)
            customer = session.get(BillingAccount, user.id)
            if (row is None or row.converted_at is not None or not prefs or not prefs.email_consent
                    or not prefs.analytics_consent or not customer or not customer.customer_id):
                continue
            try:
                value = provider.request("GET", f"/v1/promotion_codes/{billing.provider_id(row.promotion_id, 'promo_')}")
                # An actual, customer-bound provider redemption, not merely a click or invoice.
                if (type(value.get("times_redeemed")) is int and value["times_redeemed"] == 1
                        and value.get("customer") == customer.customer_id):
                    row.converted_at = utcnow()
                    converted += 1
            except DomainError:
                break
    return {"prepared": len(prepared), "queued": queued, "converted": converted}
