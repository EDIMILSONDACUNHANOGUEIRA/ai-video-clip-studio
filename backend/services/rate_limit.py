"""Limits per account, per email and per network address (docs/SECURITY.md).

Fixed windows in Redis: the first hit creates the counter with its expiry (``SET NX EX``), the next ones
only increment it, so a crash between the two steps can never leave a counter without an expiry.
Keys hold a hash of the identity, never the address or the email. They apply in cloud mode only:
a local installation has a single operator.

Authentication flows fail closed (without Redis, refuse instead of allowing unlimited guessing);
the other limits fail open, because without Redis the work could not be queued anyway.
"""

from __future__ import annotations

import hashlib
import ipaddress

from backend.core.errors import DomainError

# name: (requests, window in seconds)
LIMITS = {
    "login_ip": (30, 900),
    "register_ip": (5, 3600),
    "forgot_email": (3, 3600),
    "forgot_ip": (10, 3600),
    "reset_ip": (20, 3600),
    "verify_ip": (30, 3600),
    "resend_account": (3, 3600),
    "resend_ip": (10, 3600),
    "password_change_account": (5, 900),
    "email_change_account": (5, 3600),
    "upload_account": (60, 3600),
    "import_account": (20, 3600),
    "import_ip": (40, 3600),
    "export_account": (3, 86400),
    "account_delete_account": (5, 3600),
    "billing_account": (10, 3600),
    "bundle_prepare_account": (6, 3600),
    "bundle_download_account": (6, 3600),
}
LIMITED = ("RATE_LIMITED", "Muitas tentativas em pouco tempo. Aguarde alguns minutos e tente novamente.", 429)
UNAVAILABLE = ("AUTH_UNAVAILABLE", "Entrada temporariamente indisponível.", 503)


def client_ip(request, settings) -> str:
    """The browser's address. The gateway and the web server overwrite ``X-Studio-Client-Ip``; it
    is trusted only where the API cannot be reached directly (``STUDIO_TRUST_PROXY_CLIENT_IP``)."""
    if settings.trust_proxy_client_ip:
        supplied = request.headers.get("x-studio-client-ip", "")
        try:
            return str(ipaddress.ip_address(supplied.strip()))
        except ValueError:
            pass
    return request.client.host if request.client else "unknown"


def request_limits(request, *checks: tuple[str, str], strict: bool = False) -> None:
    """Applies limits from a route (uploads, imports): one short Redis connection per request."""
    state = request.app.state
    settings = state.settings
    if not settings.is_cloud:
        return
    factory = getattr(state, "redis_factory", None)
    try:
        if factory is not None:
            client = factory()
        else:
            from redis import Redis

            client = Redis.from_url(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2)
    except Exception:  # noqa: BLE001
        if strict:
            raise DomainError(*UNAVAILABLE) from None
        return
    try:
        for name, identity in checks:
            hit(client, settings, name, identity, strict=strict)
    finally:
        client.close()


def hit(redis, settings, name: str, identity: str, *, strict: bool = True) -> None:
    if not settings.is_cloud:
        return
    limit, window = LIMITS[name]
    key = f"studio:rl:{name}:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:40]
    try:
        redis.set(key, 0, ex=window, nx=True)
        count = int(redis.incr(key))
    except Exception:  # noqa: BLE001
        if strict:
            raise DomainError(*UNAVAILABLE) from None
        return
    if count > limit:
        raise DomainError(*LIMITED)
