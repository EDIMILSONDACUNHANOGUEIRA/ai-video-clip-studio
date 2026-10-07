"""Accounts for cloud mode (docs/CLOUD_MODE.md).

Passwords are stored only as salted scrypt hashes (standard library, memory-hard). Login answers
the same way for an unknown email, a wrong password and a disabled account, spends the same
hashing work in all three cases, and counts failed attempts per account in Redis.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.core.errors import DomainError
from backend.models import Plan, User, UserQuota

SCRYPT_N, SCRYPT_R, SCRYPT_P, KEY_BYTES = 2**15, 8, 1, 32
SCRYPT_MAXMEM = 64 * 1024 * 1024
MIN_PASSWORD, MAX_PASSWORD = 12, 256
EMAIL = re.compile(r"[a-z0-9.!#$%&*+/=?^_`{|}~-]{1,64}@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+")
ROLES = ("user", "admin")
INVALID = ("AUTH_INVALID", "E-mail ou senha incorretos.", 401)


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def normalize_email(value: str) -> str:
    email = (value or "").strip().lower()
    if len(email) > 320 or not EMAIL.fullmatch(email):
        raise DomainError("EMAIL_INVALID", "Informe um e-mail válido.", 422)
    return email


def check_password(password: str, email: str | None = None) -> None:
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD or not password.strip():
        raise DomainError("PASSWORD_WEAK", f"Use uma senha com {MIN_PASSWORD} a {MAX_PASSWORD} caracteres.", 422)
    if len(set(password)) < 4 or (email and password.lower() == email.lower()):
        raise DomainError("PASSWORD_WEAK", "Escolha uma senha menos previsível.", 422)


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                            maxmem=SCRYPT_MAXMEM, dklen=KEY_BYTES)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    try:
        scheme, n, r, p, salt, digest = (stored or "").split("$")
        n, r, p = int(n), int(r), int(p)
        if scheme != "scrypt" or n > 2**17 or r > 16 or p > 4:
            raise ValueError
        expected = _unb64(digest)
        candidate = hashlib.scrypt(password.encode("utf-8"), salt=_unb64(salt), n=n, r=r, p=p,
                                   maxmem=SCRYPT_MAXMEM, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate, expected)


# Spent when the email is unknown, so timing does not tell which accounts exist.
_DUMMY = hash_password("dummy-password-for-equal-timing", salt=b"\x00" * 16)


def create_account(session, email: str, password: str, *, role: str = "user", plan: str = "free") -> User:
    email = normalize_email(email)
    check_password(password, email)
    if role not in ROLES:
        raise DomainError("ROLE_INVALID", "Papel inválido.", 422)
    if session.get(Plan, plan) is None:
        raise DomainError("PLAN_UNAVAILABLE", "O plano informado não existe.", 422)
    if session.scalar(select(User.id).where(User.email == email)) is not None:
        raise DomainError("EMAIL_TAKEN", "Já existe uma conta com este e-mail.", 409)
    identifier = uuid4()
    user = User(id=identifier, local_code=f"account:{identifier}", email=email,
                password_hash=hash_password(password), role=role, disabled=False)
    session.add(user)
    try:
        session.flush()
    except IntegrityError:
        raise DomainError("EMAIL_TAKEN", "Já existe uma conta com este e-mail.", 409) from None
    session.add(UserQuota(user_id=identifier, plan_id=plan))
    session.flush()
    return user


def _attempt_key(email: str) -> str:
    return "studio:auth:failures:" + hashlib.sha256(email.encode("utf-8")).hexdigest()[:40]


def authenticate(session, settings, email: str, password: str, *, redis) -> User:
    """The account, or ``AUTH_INVALID`` (401) / ``LOGIN_RATE_LIMITED`` (429)."""
    try:
        email = normalize_email(email)
    except DomainError:
        verify_password(password or "", _DUMMY)
        raise DomainError(*INVALID) from None
    key = _attempt_key(email)
    try:
        failures = int(redis.get(key) or 0)
    except Exception:  # noqa: BLE001 - without the counter, refuse instead of allowing guessing
        raise DomainError("AUTH_UNAVAILABLE", "Entrada temporariamente indisponível.", 503) from None
    if failures >= settings.login_max_attempts:
        raise DomainError("LOGIN_RATE_LIMITED", "Muitas tentativas. Aguarde alguns minutos.", 429)
    user = session.scalar(select(User).where(User.email == email))
    valid = verify_password(password or "", user.password_hash if user is not None and user.password_hash else _DUMMY)
    if user is None or not valid or user.disabled:
        try:
            redis.incr(key)
            redis.expire(key, settings.login_window_seconds)
        except Exception:  # noqa: BLE001
            pass
        raise DomainError(*INVALID)
    try:
        redis.delete(key)
    except Exception:  # noqa: BLE001
        pass
    return user


def session_user(session, user_id) -> User | None:
    """The enabled account behind a session cookie, or ``None``."""
    try:
        identifier = UUID(str(user_id))
    except (TypeError, ValueError):
        return None
    user = session.get(User, identifier)
    return user if user is not None and not user.disabled and user.email else None
