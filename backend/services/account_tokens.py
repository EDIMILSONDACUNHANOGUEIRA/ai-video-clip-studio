"""Single-use links sent by email (docs/ACCOUNTS.md).

A token is 32 random bytes (43 URL-safe characters). Only an HMAC of it, keyed by a value derived from
the session secret, is stored, so a copy of the database cannot be used to build a working link.
Issuing a new link of a purpose cancels the earlier ones; a link works once, until it expires, only
while the account is enabled and only under the session epoch it was issued with (a new password or
a new email cancels every link sent before). Every refusal has the same answer, so a link does not
tell whether it was wrong, used, expired or cancelled.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import timedelta

from sqlalchemy import select, update

from backend.core.errors import DomainError
from backend.models import AccountToken, User, utcnow

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
INVALID = ("TOKEN_INVALID", "Este link é inválido, já foi usado ou expirou. Peça um novo.", 400)


def lifetime(settings, purpose: str) -> timedelta:
    return {
        "verify_email": timedelta(hours=settings.email_verification_hours),
        "reset_password": timedelta(minutes=settings.password_reset_minutes),
        "change_email": timedelta(hours=settings.email_change_hours),
    }[purpose]


def digest(settings, token: str) -> str:
    key = hmac.new(settings.session_secret.get_secret_value().encode("utf-8"), b"studio-account-token-v1",
                   hashlib.sha256).digest()
    return hmac.new(key, token.encode("ascii"), hashlib.sha256).hexdigest()


def issue(session, settings, user: User, purpose: str, *, new_email: str | None = None) -> str:
    """A new link for ``purpose``; the earlier unused ones of the same purpose stop working."""
    now = utcnow()
    session.execute(
        update(AccountToken)
        .where(AccountToken.user_id == user.id, AccountToken.purpose == purpose, AccountToken.used_at.is_(None))
        .values(used_at=now)
    )
    token = secrets.token_urlsafe(32)
    session.add(AccountToken(user_id=user.id, purpose=purpose, token_hash=digest(settings, token),
                             new_email=new_email, session_epoch=user.session_epoch, created_at=now,
                             expires_at=now + lifetime(settings, purpose)))
    session.flush()
    return token


def consume(session, settings, purpose: str, token: object) -> tuple[User, AccountToken]:
    """The account and the link, marked as used; ``TOKEN_INVALID`` (400) otherwise."""
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise DomainError(*INVALID)
    row = session.scalar(
        select(AccountToken).where(AccountToken.token_hash == digest(settings, token)).with_for_update()
    )
    now = utcnow()
    if row is None or row.purpose != purpose or row.used_at is not None or row.expires_at <= now:
        raise DomainError(*INVALID)
    user = session.get(User, row.user_id, with_for_update=True)
    if user is None or user.disabled or not user.email or user.session_epoch != row.session_epoch:
        raise DomainError(*INVALID)
    if purpose == "change_email" and not row.new_email:
        raise DomainError(*INVALID)
    row.used_at = now
    return user, row
