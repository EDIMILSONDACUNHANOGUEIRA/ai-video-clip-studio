"""Canonical public video URLs only; tracking parameters never reach persistence."""

import re
from urllib.parse import parse_qs, urlsplit

from backend.core.errors import DomainError


def canonical_video_url(value: str) -> str:
    invalid = DomainError(
        "INVALID_VIDEO_URL", "Use um link público de vídeo do YouTube ou Vimeo.", 422
    )
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 33 for c in value):
        raise invalid
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.username or url.password or url.port not in (None, 443):
            raise invalid
        host = (url.hostname or "").lower()
        if host == "youtu.be":
            identifier = url.path.lstrip("/")
        elif host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
            if url.path == "/watch":
                ids = parse_qs(url.query).get("v", [])
                identifier = ids[0] if len(ids) == 1 else ""
            elif url.path.startswith(("/shorts/", "/embed/", "/live/")):
                identifier = url.path.split("/")[-1]
            else:
                raise invalid
        elif host in {"vimeo.com", "www.vimeo.com", "player.vimeo.com"}:
            identifier = url.path.removeprefix("/video/").lstrip("/")
            if re.fullmatch(r"[0-9]{1,12}", identifier):
                return f"https://vimeo.com/{identifier}"
            raise invalid
        else:
            raise invalid
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", identifier):
            raise invalid
        return f"https://www.youtube.com/watch?v={identifier}"
    except (ValueError, UnicodeError):
        raise invalid from None
