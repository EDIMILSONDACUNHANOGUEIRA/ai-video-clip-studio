import hmac
import re
import secrets
from uuid import UUID

from fastapi import Request
from sqlalchemy import select
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.core.errors import DomainError
from backend.core.settings import Settings

# Reachable without a session: logging in, registering, the login page's own configuration and the
# links sent by email (the single-use token in the body is the credential, docs/ACCOUNTS.md).
PUBLIC_ROUTES = {
    ("POST", "/v1/auth/session"), ("POST", "/v1/auth/login"), ("POST", "/v1/auth/register"),
    ("GET", "/v1/auth/config"), ("POST", "/v1/auth/password/forgot"), ("POST", "/v1/auth/password/reset"),
    ("POST", "/v1/auth/email/verify"), ("POST", "/v1/auth/email/confirm-change"),
    # A provider authenticates the exact webhook route by its signed body, not a browser cookie.
    ("POST", "/v1/billing/webhook"),
    # Unsubscribe uses its own purpose-bound capability; browser Origin is still mandatory.
    ("POST", "/v1/marketing/unsubscribe"),
}
MARKETING_CAPABILITY = re.compile(
    r"^/v1/marketing/offers/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/(?:open|click)$"
)
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Capability URLs: the signed token in the path is bound to its account, size and expiry.
CSRF_EXEMPT_PREFIXES = ("/v1/storage/uploads/", "/v1/storage/downloads/")
# What an account whose email is not confirmed yet may still change (docs/ACCOUNTS.md).
UNVERIFIED_ALLOWED = {
    ("DELETE", "/v1/auth/session"), ("POST", "/v1/auth/email/resend"), ("POST", "/v1/account/password"),
    ("POST", "/v1/account/email"), ("POST", "/v1/account/deletion"),
}
CSRF_HEADER = b"x-csrf-token"


def _is_uuid(value) -> bool:
    try:
        UUID(str(value))
    except (TypeError, ValueError):
        return False
    return isinstance(value, str)


def csrf_token(session: dict) -> str:
    """The session's CSRF token, created when missing (sessions issued before this existed)."""
    token = session.get("csrf")
    if not isinstance(token, str) or len(token) < 32:
        token = session["csrf"] = secrets.token_urlsafe(32)
    return token


class BodyLimitExceeded(HTTPException):
    def __init__(self):
        super().__init__(status_code=413, detail="UPLOAD_TOO_LARGE")


class RequestGuard:
    """Authenticate before parsing multipart and cap actual streamed request bytes."""

    def __init__(self, app: ASGIApp, settings: Settings):
        self.app = app
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        origin = headers.get(b"origin", b"").decode("utf-8", errors="replace")
        if origin and origin not in self.settings.allowed_origins:
            await JSONResponse({"error": {"code": "ORIGIN_DENIED"}}, 403)(scope, receive, send)
            return
        path = scope["path"]
        unsafe = scope["method"] not in SAFE_METHODS
        is_session_route = (scope["method"], path) in PUBLIC_ROUTES or (
            scope["method"] == "POST" and MARKETING_CAPABILITY.fullmatch(path) is not None
        )
        provider_webhook = (scope["method"], path) == ("POST", "/v1/billing/webhook")
        if self.settings.is_cloud and is_session_route and unsafe and not origin and not provider_webhook:
            # Login, registration and email links are form posts from the site only.
            await JSONResponse({"error": {"code": "CSRF_ORIGIN_REQUIRED"}}, 403)(scope, receive, send)
            return
        if path.startswith("/v1/") and not is_session_route:
            header = headers.get(b"authorization", b"").decode("utf-8", errors="replace")
            prefix, _, supplied = header.partition(" ")
            # Cloud mode has accounts only: the local operator token never authenticates there.
            by_token = not self.settings.is_cloud and prefix.lower() == "bearer" and hmac.compare_digest(
                supplied.encode("utf-8"),
                self.settings.local_api_token.get_secret_value().encode("utf-8"),
            )
            session = scope.get("session", {})
            session_user = session.get("user_id")
            if self.settings.is_cloud:
                by_session = _is_uuid(session_user)  # the account itself is checked by current_user
            else:
                by_session = session_user == str(self.settings.local_user_id)
            if not by_token and not by_session:
                await JSONResponse({"error": {"code": "AUTH_REQUIRED"}}, 401)(scope, receive, send)
                return
            if not by_token and unsafe and not origin:
                await JSONResponse({"error": {"code": "CSRF_ORIGIN_REQUIRED"}}, 403)(
                    scope, receive, send
                )
                return
            if (self.settings.is_cloud and unsafe and not path.startswith(CSRF_EXEMPT_PREFIXES)):
                # Cloud sessions also need the session's own token in a header (docs/SECURITY.md):
                # another site cannot read it, so it cannot forge a request even if a browser
                # ignored SameSite or the Origin check.
                expected = session.get("csrf")
                supplied_token = headers.get(CSRF_HEADER, b"").decode("ascii", errors="replace")
                if not (isinstance(expected, str) and expected and hmac.compare_digest(
                        supplied_token.encode("ascii", errors="replace"), expected.encode("ascii"))):
                    await JSONResponse({"error": {"code": "CSRF_INVALID"}}, 403)(scope, receive, send)
                    return
        limit = 65536
        if path.endswith("/videos") or path.startswith("/v1/storage/uploads/"):
            # The signed route also checks the exact size bound into its token.
            limit += self.settings.max_upload_bytes
        elif path.endswith("/music-assets"):
            from workers.rendering.music import MUSIC_MAX_BYTES

            limit += min(self.settings.max_upload_bytes, MUSIC_MAX_BYTES)
        elif path.endswith("/local-assets"):
            limit += self.settings.asset_max_bytes
        raw_length = headers.get(b"content-length")
        if raw_length is not None:
            try:
                declared_length = int(raw_length)
                if declared_length < 0:
                    raise ValueError
            except ValueError:
                await JSONResponse({"error": {"code": "INVALID_LENGTH"}}, 400)(scope, receive, send)
                return
            if declared_length > limit:
                await JSONResponse({"error": {"code": "UPLOAD_TOO_LARGE"}}, 413)(
                    scope, receive, send
                )
                return
        consumed = 0
        started = False

        async def bounded_receive() -> Message:
            nonlocal consumed
            message = await receive()
            if message["type"] == "http.request":
                consumed += len(message.get("body", b""))
                if consumed > limit:
                    raise BodyLimitExceeded
            return message

        async def tracked_send(message: Message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, bounded_receive, tracked_send)
        except BodyLimitExceeded:
            if not started:
                await JSONResponse({"error": {"code": "UPLOAD_TOO_LARGE"}}, 413)(
                    scope, receive, send
                )
            else:
                raise


API_CSP = b"default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


class SecurityHeaders:
    """Headers on every API answer (docs/SECURITY.md). The API never serves pages: JSON answers get a
    policy that forbids rendering anything, every answer is ``nosniff`` and cannot be framed, and
    JSON is never cached. HSTS is sent where cookies are HTTPS-only (cloud)."""

    def __init__(self, app: ASGIApp, settings: Settings):
        self.app, self.settings = app, settings
        self.hsts = (f"max-age={settings.hsts_max_age}; includeSubDomains".encode()
                     if settings.cookie_secure and settings.hsts_max_age else None)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                content_type = next((value for name, value in headers if name.lower() == b"content-type"), b"")
                additions = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                             (b"referrer-policy", b"no-referrer"),
                             (b"cross-origin-resource-policy", b"same-site")]
                if content_type.startswith(b"application/json"):
                    additions.append((b"content-security-policy", API_CSP))
                    additions.append((b"cache-control", b"no-store"))
                if self.hsts:
                    additions.append((b"strict-transport-security", self.hsts))
                headers += [(name, value) for name, value in additions if name not in present]
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, with_headers)


def current_user(request: Request) -> UUID:
    """The local operator, or in cloud mode the enabled account behind the session cookie.

    In cloud mode the session must carry the account's current epoch (a new password or email ends
    older sessions), and an account whose email is not confirmed may read but not change anything
    except its own account (docs/ACCOUNTS.md). Every route still filters by this owner in the
    database."""
    settings = request.app.state.settings
    if not settings.is_cloud:
        return settings.local_user_id
    from backend.services.accounts import session_user

    with request.app.state.session_factory() as session:
        user = session_user(session, request.session.get("user_id"), request.session.get("epoch", 0))
        identifier = user.id if user is not None else None
        verified = user is not None and user.email_verified_at is not None
    if identifier is None:
        request.session.clear()
        raise DomainError("AUTH_REQUIRED", "Entre novamente.", 401)
    if (not verified and request.method not in SAFE_METHODS
            and (request.method, request.url.path) not in UNVERIFIED_ALLOWED):
        raise DomainError("EMAIL_NOT_VERIFIED", "Confirme seu e-mail para começar. Enviamos um link para a sua caixa de entrada.", 403)
    return identifier


def admin_user(request: Request) -> UUID:
    """Installation-wide actions (models, caches): the local operator, or an admin account."""
    owner = current_user(request)
    settings = request.app.state.settings
    if settings.is_cloud:
        from backend.models import User

        with request.app.state.session_factory() as session:
            if session.scalar(select(User.role).where(User.id == owner)) != "admin":
                raise DomainError("ADMIN_REQUIRED", "Apenas administradores podem fazer isso.", 403)
    return owner


def authenticate_session(token: str, settings: Settings):
    if not hmac.compare_digest(
        token.encode("utf-8"), settings.local_api_token.get_secret_value().encode("utf-8")
    ):
        raise DomainError("AUTH_INVALID", "Credencial inválida.", 401)
