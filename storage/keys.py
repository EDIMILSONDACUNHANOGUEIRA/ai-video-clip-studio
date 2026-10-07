"""Object keys (docs/CLOUD_MODE.md).

"flat" is the historical layout (``sources/…``, ``artifacts/…``) and stays the local default.
"user" puts the same names under ``users/{user_id}/projects/{project_id}/``, so a bucket policy,
an inventory or a migration can work per account. Rows store the full key, so existing objects
keep working whatever the layout of new ones; nothing reads ownership from a key.
"""

from __future__ import annotations

import re
from uuid import UUID

UUID_TEXT = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
OWNER_PREFIX = re.compile(rf"users/({UUID_TEXT})/projects/({UUID_TEXT})/")
LAYOUTS = ("flat", "user")


def object_key(layout: str, name: str, *, user_id, project_id) -> str:
    """``name`` is the historical key, e.g. ``sources/<id>.mp4``."""
    if layout not in LAYOUTS:
        raise ValueError("Unknown storage key layout")
    if layout == "flat":
        return name
    return f"users/{UUID(str(user_id))}/projects/{UUID(str(project_id))}/{name}"


def split_owner(key: str) -> tuple[UUID | None, UUID | None, str]:
    """``(user_id, project_id, name)``; both ids are ``None`` for a flat key."""
    match = OWNER_PREFIX.match(key or "")
    if not match:
        return None, None, key
    return UUID(match[1]), UUID(match[2]), key[match.end():]
