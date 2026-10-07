"""Accounts and plan usage (docs/CLOUD_MODE.md).

Local mode keeps the operator token login; cloud mode logs in with email and password and can
optionally let people register. Sessions hold only the account id in a signed, HTTP-only cookie.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends, Request, Response

from backend.api.security import current_user
from backend.core.errors import DomainError
from backend.schemas.accounts import PasswordLogin, Registration
from backend.services import accounts, quotas


def register_account_routes(app, settings, sessions, *, redis_factory=None):
    def redis():
        factory = redis_factory or getattr(app.state, "redis_factory", None)  # tests inject a fake
        if factory is not None:
            return factory()
        from redis import Redis

        return Redis.from_url(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2)

    def start_session(request: Request, user_id) -> dict:
        request.session.clear()  # a fresh cookie: no state carried over from before login
        request.session["user_id"] = str(user_id)
        return {"authenticated": True, "expires_in": settings.session_max_age}

    @app.get("/v1/auth/config")
    def auth_config(response: Response):
        """What the login page should show; nothing about any account."""
        response.headers["Cache-Control"] = "no-store"
        return {"deployment_mode": settings.deployment_mode,
                "login": "password" if settings.is_cloud else "token",
                "registration": settings.is_cloud and settings.registration_mode == "open"}

    @app.post("/v1/auth/login")
    def password_login(body: PasswordLogin, request: Request):
        if not settings.is_cloud:
            raise DomainError("LOGIN_UNAVAILABLE", "Use o token local para entrar nesta instalação.", 404)
        client = redis()
        try:
            with sessions() as session:
                user = accounts.authenticate(session, settings, body.email, body.password.get_secret_value(),
                                             redis=client)
                identifier = user.id
        finally:
            client.close()
        return start_session(request, identifier)

    @app.post("/v1/auth/register", status_code=201)
    def register(body: Registration, request: Request):
        if not (settings.is_cloud and settings.registration_mode == "open"):
            raise DomainError("REGISTRATION_CLOSED", "O cadastro está fechado. Peça um convite ao administrador.", 403)
        with sessions.begin() as session:
            user = accounts.create_account(session, body.email, body.password.get_secret_value(),
                                           plan=settings.default_plan)
            identifier = user.id
        return start_session(request, identifier)

    @app.get("/v1/auth/me")
    def me(response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        from backend.models import User

        with sessions() as session:
            user = session.get(User, owner)
            return {"id": str(owner), "email": user.email if user else None,
                    "role": "admin" if not settings.is_cloud else (user.role if user else "user"),
                    "deployment_mode": settings.deployment_mode}

    @app.get("/v1/account/usage")
    def account_usage(response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        with sessions() as session:
            return quotas.summary(session, settings, owner)
