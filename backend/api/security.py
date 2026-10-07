import hmac
from uuid import UUID

from fastapi import Request
from sqlalchemy import select
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.core.errors import DomainError
from backend.core.settings import Settings

# Reachable without a session: logging in and the login page's own configuration.
PUBLIC_ROUTES = {("POST", "/v1/auth/session"), ("POST", "/v1/auth/login"), ("POST", "/v1/auth/register"),
                 ("GET", "/v1/auth/config")}


def _is_uuid(value) -> bool:
    try:
        UUID(str(value))
    except (TypeError, ValueError):
        return False
    return isinstance(value, str)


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
        is_session_route = (scope["method"], path) in PUBLIC_ROUTES
        if path.startswith("/v1/") and not is_session_route:
            header = headers.get(b"authorization", b"").decode("utf-8", errors="replace")
            prefix, _, supplied = header.partition(" ")
            # Cloud mode has accounts only: the local operator token never authenticates there.
            by_token = not self.settings.is_cloud and prefix.lower() == "bearer" and hmac.compare_digest(
                supplied.encode("utf-8"),
                self.settings.local_api_token.get_secret_value().encode("utf-8"),
            )
            session_user = scope.get("session", {}).get("user_id")
            if self.settings.is_cloud:
                by_session = _is_uuid(session_user)  # the account itself is checked by current_user
            else:
                by_session = session_user == str(self.settings.local_user_id)
            if not by_token and not by_session:
                await JSONResponse({"error": {"code": "AUTH_REQUIRED"}}, 401)(scope, receive, send)
                return
            if not by_token and scope["method"] not in {"GET", "HEAD", "OPTIONS"} and not origin:
                await JSONResponse({"error": {"code": "CSRF_ORIGIN_REQUIRED"}}, 403)(
                    scope, receive, send
                )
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


def current_user(request: Request) -> UUID:
    """The local operator, or in cloud mode the enabled account behind the session cookie.

    Every route still filters by this owner in the database."""
    settings = request.app.state.settings
    if not settings.is_cloud:
        return settings.local_user_id
    from backend.services.accounts import session_user

    with request.app.state.session_factory() as session:
        user = session_user(session, request.session.get("user_id"))
        identifier = user.id if user is not None else None
    if identifier is None:
        request.session.clear()
        raise DomainError("AUTH_REQUIRED", "Entre novamente.", 401)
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
