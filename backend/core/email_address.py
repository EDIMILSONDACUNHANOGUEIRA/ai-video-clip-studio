"""The one definition of an acceptable email address (accounts and the mail worker share it).

Lowercase ASCII only, no quoted local parts, no IP literals, no whitespace or control characters,
so an address can never break an email header or a log line.
"""

import re

EMAIL = re.compile(
    r"[a-z0-9.!#$%&*+/=?^_`{|}~-]{1,64}@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+"
)
MAX_EMAIL = 320


def is_email(value: object) -> bool:
    return isinstance(value, str) and len(value) <= MAX_EMAIL and EMAIL.fullmatch(value) is not None


def mask(value: str) -> str:
    """``p***@exemplo.com``: enough to recognize an address in a notice, without exposing it."""
    local, _, domain = value.partition("@")
    return f"{local[:1]}***@{domain}"
