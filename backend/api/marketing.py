"""Account preferences and purpose-bound capabilities; no arbitrary redirect or public email."""

from uuid import UUID

from fastapi import Depends

from backend.api.security import current_user
from backend.schemas.administration import MarketingConsent, OfferCapability, Unsubscribe, Visit
from backend.services import administration, marketing


def register_marketing_routes(app, settings, sessions):
    @app.get("/v1/account/marketing")
    def preferences(owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            return marketing.preference_view(marketing.preference(session, owner, lock=True))

    @app.put("/v1/account/marketing")
    def update(body: MarketingConsent, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            return marketing.set_preference(session, owner, body)

    @app.post("/v1/account/activity")
    def activity(owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            administration.note_activity(session, owner)
        return {"recorded": True}

    @app.post("/v1/account/visit")
    def visit(body: Visit, owner: UUID = Depends(current_user)):
        with sessions.begin() as session:
            return marketing.record_visit(session, settings, owner, body)

    @app.post("/v1/marketing/unsubscribe")
    def unsubscribe(body: Unsubscribe):
        with sessions.begin() as session:
            return marketing.unsubscribe(session, settings, body)

    @app.post("/v1/marketing/offers/{identifier}/open")
    def opened(identifier: UUID, body: OfferCapability):
        with sessions.begin() as session:
            return marketing.engage(session, settings, identifier, body.token, "open")

    @app.post("/v1/marketing/offers/{identifier}/click")
    def clicked(identifier: UUID, body: OfferCapability):
        with sessions.begin() as session:
            return marketing.engage(session, settings, identifier, body.token, "click")
