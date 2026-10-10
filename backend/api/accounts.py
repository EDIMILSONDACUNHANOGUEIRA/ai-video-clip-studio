"""Accounts and plan usage (docs/CLOUD_MODE.md, docs/ACCOUNTS.md).

Local mode keeps the operator token login; cloud mode logs in with email and password and can
optionally let people register. Sessions hold only the account id, its session epoch and a CSRF token
in a signed, HTTP-only cookie.

Email links (confirmation, password reset, new address) are single-use tokens (backend/services/
account_tokens.py) sent by the mail worker. The answer to "forgot my password" is the same whether an
account exists or not, and the work happens after the answer, so timing does not tell either.
"""

from __future__ import annotations

from contextlib import contextmanager
from uuid import UUID

from fastapi import BackgroundTasks, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.api.security import csrf_token, current_user
from backend.core.errors import DomainError
from backend.models import User, utcnow
from backend.schemas.accounts import (
    AccountDeletion,
    EmailChange,
    ForgotPassword,
    LinkToken,
    PasswordChange,
    PasswordLogin,
    PasswordReset,
    Registration,
)
from backend.services import account_lifecycle, account_tokens, accounts, quotas, rate_limit
from backend.services.captcha import TurnstileVerifier
from backend.services.mail import MailQueue

ACCOUNTS_ONLY = ("LOGIN_UNAVAILABLE", "Use o token local para entrar nesta instalação.", 404)
EMAIL_UNAVAILABLE = ("EMAIL_UNAVAILABLE", "O envio de e-mails não está configurado. Fale com o administrador.", 409)
FORGOT_ANSWER = "Se houver uma conta com este e-mail, enviamos um link para redefinir a senha. Confira a caixa de entrada e o spam."


def _minutes(settings, purpose: str) -> int:
    return int(account_tokens.lifetime(settings, purpose).total_seconds() // 60)


def register_account_routes(app, settings, sessions, *, redis_factory=None):
    def redis():
        factory = redis_factory or getattr(app.state, "redis_factory", None)  # tests inject a fake
        if factory is not None:
            return factory()
        from redis import Redis

        return Redis.from_url(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2)

    @contextmanager
    def broker():
        client = redis()
        try:
            yield client
        finally:
            client.close()

    def limit(*checks: tuple[str, str], strict: bool = True):
        with broker() as client:
            for name, identity in checks:
                rate_limit.hit(client, settings, name, identity, strict=strict)

    def ip(request: Request) -> str:
        return rate_limit.client_ip(request, settings)

    def mail():
        if getattr(app.state, "mail", None) is None:
            app.state.mail = MailQueue(settings)
        return app.state.mail

    def captcha():
        if getattr(app.state, "captcha", None) is None:
            app.state.captcha = TurnstileVerifier(settings)
        return app.state.captcha

    def start_session(request: Request, user: User) -> dict:
        request.session.clear()  # a fresh cookie: no state carried over from before login
        request.session["user_id"] = str(user.id)
        request.session["epoch"] = user.session_epoch
        return {"authenticated": True, "expires_in": settings.session_max_age,
                "csrf_token": csrf_token(request.session), "email_verified": user.email_verified_at is not None}

    def accounts_only():
        if not settings.is_cloud:
            raise DomainError(*ACCOUNTS_ONLY)

    def send_verification(user_id: UUID) -> bool:
        with sessions.begin() as session:
            user = session.get(User, user_id)
            if user is None or user.email_verified_at is not None or user.disabled:
                return False
            token, email = account_tokens.issue(session, settings, user, "verify_email"), user.email
        return mail()("verify_email", email, token=token, expires_minutes=_minutes(settings, "verify_email"))

    @app.get("/v1/auth/config")
    def auth_config(response: Response):
        """What the login page should show; nothing about any account."""
        response.headers["Cache-Control"] = "no-store"
        captcha_config = ({"provider": "turnstile", "site_key": settings.turnstile_site_key}
                          if settings.is_cloud and settings.captcha_enabled and settings.turnstile_site_key else None)
        return {"deployment_mode": settings.deployment_mode,
                "login": "password" if settings.is_cloud else "token",
                "registration": settings.is_cloud and settings.registration_mode == "open",
                "password_reset": settings.email_flows, "email_verification": settings.email_flows,
                "captcha": captcha_config, "terms_version": account_lifecycle.TERMS_VERSION}

    @app.post("/v1/auth/login")
    def password_login(body: PasswordLogin, request: Request):
        accounts_only()
        limit(("login_ip", ip(request)))
        with broker() as client, sessions() as session:
            user = accounts.authenticate(session, settings, body.email, body.password.get_secret_value(), redis=client)
            return start_session(request, user)

    @app.post("/v1/auth/register", status_code=201)
    def register(body: Registration, request: Request):
        if not (settings.is_cloud and settings.registration_mode == "open"):
            raise DomainError("REGISTRATION_CLOSED", "O cadastro está fechado. Peça um convite ao administrador.", 403)
        if not body.accept_terms:
            raise DomainError("TERMS_REQUIRED", "Para criar a conta, aceite os Termos de Uso e a Política de Privacidade.", 422)
        limit(("register_ip", ip(request)))
        captcha().require(body.captcha, ip(request), "register")
        with sessions.begin() as session:
            user = accounts.create_account(session, body.email, body.password.get_secret_value(),
                                           plan=settings.default_plan)
            user.terms_version, user.terms_accepted_at = account_lifecycle.TERMS_VERSION, utcnow()
            token = account_tokens.issue(session, settings, user, "verify_email") if settings.email_flows else None
            result = start_session(request, user)
            email = user.email
        sent = token is not None and mail()("verify_email", email, token=token,
                                            expires_minutes=_minutes(settings, "verify_email"))
        return {**result, "verification_email": "sent" if sent else "not_sent"}

    @app.post("/v1/auth/email/verify")
    def verify_email(body: LinkToken, request: Request):
        accounts_only()
        limit(("verify_ip", ip(request)))
        with sessions.begin() as session:
            user, _ = account_tokens.consume(session, settings, "verify_email", body.token)
            if user.email_verified_at is None:
                user.email_verified_at = utcnow()
        return {"verified": True}

    @app.post("/v1/auth/email/resend", status_code=202)
    def resend_verification(request: Request, owner: UUID = Depends(current_user)):
        if not settings.email_flows:
            raise DomainError(*EMAIL_UNAVAILABLE)
        with sessions() as session:
            if session.get(User, owner).email_verified_at is not None:
                return {"verified": True, "queued": False}
        limit(("resend_account", str(owner)), ("resend_ip", ip(request)))
        return {"verified": False, "queued": send_verification(owner)}

    def send_reset(email: str) -> None:
        """Runs after the answer was sent; nothing here changes what the requester sees."""
        with sessions.begin() as session:
            user = session.scalar(select(User).where(User.email == email))
            if user is None or user.disabled or not user.password_hash:
                return
            token = account_tokens.issue(session, settings, user, "reset_password")
        mail()("reset_password", email, token=token, expires_minutes=_minutes(settings, "reset_password"))

    @app.post("/v1/auth/password/forgot", status_code=202)
    def forgot_password(body: ForgotPassword, request: Request, background: BackgroundTasks):
        accounts_only()
        if not settings.email_flows:
            raise DomainError("PASSWORD_RESET_UNAVAILABLE",
                              "A redefinição por e-mail não está disponível. Fale com o administrador.", 409)
        limit(("forgot_ip", ip(request)))
        captcha().require(body.captcha, ip(request), "password_reset")
        email = accounts.normalize_email(body.email)
        limit(("forgot_email", email))
        background.add_task(send_reset, email)
        return {"queued": True, "message": FORGOT_ANSWER}

    @app.post("/v1/auth/password/reset")
    def reset_password(body: PasswordReset, request: Request):
        accounts_only()
        limit(("reset_ip", ip(request)))
        with sessions.begin() as session:
            user, _ = account_tokens.consume(session, settings, "reset_password", body.token)
            accounts.set_password(user, body.password.get_secret_value())  # a weak password keeps the link
            email = user.email
        request.session.clear()  # this browser signs in again with the new password
        with broker() as client:
            try:
                client.delete(accounts._attempt_key(email))  # noqa: SLF001 - the owner proved access
            except Exception:  # noqa: BLE001
                pass
        mail()("password_changed", email)
        return {"reset": True}

    @app.post("/v1/auth/email/confirm-change")
    def confirm_email_change(body: LinkToken, request: Request):
        accounts_only()
        limit(("verify_ip", ip(request)))
        try:
            with sessions.begin() as session:
                user, row = account_tokens.consume(session, settings, "change_email", body.token)
                if session.scalar(select(User.id).where(User.email == row.new_email, User.id != user.id)):
                    raise DomainError("EMAIL_TAKEN", "Este e-mail já está em uso em outra conta.", 409)
                previous = user.email
                user.email, user.email_verified_at = row.new_email, utcnow()
                user.session_epoch += 1  # every session ends; sign in with the new address
                session.flush()
                new_email = user.email
        except IntegrityError:
            raise DomainError("EMAIL_TAKEN", "Este e-mail já está em uso em outra conta.", 409) from None
        request.session.clear()
        mail()("email_changed", previous, new_email=new_email)
        return {"changed": True}

    @app.get("/v1/auth/csrf")
    def csrf(request: Request, response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        return {"csrf_token": csrf_token(request.session)}

    @app.get("/v1/auth/me")
    def me(request: Request, response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        with sessions() as session:
            user = session.get(User, owner)
            result = {"id": str(owner), "email": user.email if user else None,
                      "role": "admin" if not settings.is_cloud else (user.role if user else "user"),
                      "deployment_mode": settings.deployment_mode,
                      "email_verified": (not settings.is_cloud) or bool(user and user.email_verified_at)}
        if request.session.get("user_id"):
            result["csrf_token"] = csrf_token(request.session)
        return result

    @app.post("/v1/account/password")
    def change_password(body: PasswordChange, request: Request, owner: UUID = Depends(current_user)):
        accounts_only()
        limit(("password_change_account", str(owner)))
        with sessions.begin() as session:
            user = session.get(User, owner, with_for_update=True)
            accounts.change_password(user, body.current_password.get_secret_value(),
                                     body.new_password.get_secret_value())
            result = start_session(request, user)  # this browser stays signed in, the others do not
            email = user.email
        mail()("password_changed", email)
        return {**result, "changed": True}

    @app.post("/v1/account/email", status_code=202)
    def change_email(body: EmailChange, request: Request, owner: UUID = Depends(current_user)):
        accounts_only()
        if not settings.email_flows:
            raise DomainError(*EMAIL_UNAVAILABLE)
        limit(("email_change_account", str(owner)))
        new_email = accounts.normalize_email(body.new_email)
        token = None
        with sessions.begin() as session:
            user = session.get(User, owner, with_for_update=True)
            if not accounts.password_matches(user, body.current_password.get_secret_value()):
                raise DomainError(*accounts.WRONG_PASSWORD)
            if new_email == user.email:
                raise DomainError("EMAIL_UNCHANGED", "Este já é o e-mail da sua conta.", 422)
            # The same answer whether the address is free or not: no account lookup by email.
            if session.scalar(select(User.id).where(User.email == new_email)) is None:
                token = account_tokens.issue(session, settings, user, "change_email", new_email=new_email)
        if token is not None:
            mail()("change_email", new_email, token=token, expires_minutes=_minutes(settings, "change_email"))
        return {"queued": True,
                "message": "Se o endereço puder ser usado, enviamos um link de confirmação para ele. O e-mail da conta só muda depois da confirmação."}

    @app.get("/v1/account/export")
    def export_data(request: Request, owner: UUID = Depends(current_user)):
        """Everything kept about the account, as one JSON file (LGPD portability)."""
        accounts_only()
        limit(("export_account", str(owner)))
        with sessions() as session:
            document = account_lifecycle.export_account(session, settings, owner)
        filename = f"clipstudio-dados-{utcnow().date().isoformat()}.json"
        return JSONResponse(document, headers={"Content-Disposition": f'attachment; filename="{filename}"',
                                               "Cache-Control": "no-store"})

    @app.post("/v1/account/deletion", status_code=202)
    def delete_account(body: AccountDeletion, request: Request, owner: UUID = Depends(current_user)):
        """Disables the account at once; the background purge deletes the projects and the data."""
        accounts_only()
        limit(("account_delete_account", str(owner)))
        with sessions.begin() as session:
            user = session.get(User, owner, with_for_update=True)
            account_lifecycle.require_deletion_confirmation(user, body.current_password.get_secret_value(),
                                                            body.confirmation)
            from backend.services import billing
            # Do not disable a paying account while a confirmed or pending checkout can still charge it.
            provider = getattr(app.state, "billing_provider", None)
            billing.cancel_for_deletion(session, settings, provider, owner)
            email = user.email
            active = account_lifecycle.request_deletion(session, user, app.state.jobs)
        for job_id in active:
            try:
                app.state.jobs.request_cancel(job_id, owner, reason="deletion")
            except DomainError:
                pass  # finished meanwhile
        request.session.clear()
        mail()("account_deleted", email)
        return {"scheduled": True, "message": "Sua conta foi desativada e os seus projetos estão sendo apagados. Enviamos uma confirmação por e-mail."}

    @app.get("/v1/account/usage")
    def account_usage(response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        with sessions() as session:
            return quotas.summary(session, settings, owner)
