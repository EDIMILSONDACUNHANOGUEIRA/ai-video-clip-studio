"""``mark(model_id)``: remember that a model just ran, for the "último uso" column.

Active only inside worker processes (``STUDIO_WORKER_ROLE`` set by ``workers.serve``); elsewhere,
including tests and the API, it does nothing. At most one broker write per model per minute,
with a short timeout, and it never raises: bookkeeping must not slow down or fail an edit.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from workers.model_manager.state import LAST_USED_KEY, utcnow

THROTTLE_SECONDS = 60
_lock = threading.Lock()
_written: dict[str, float] = {}


def mark(model_id: str, *, environment=None, factory=None, clock=time.monotonic) -> bool:
    environment = os.environ if environment is None else environment
    url = environment.get("STUDIO_REDIS_URL")
    if not environment.get("STUDIO_WORKER_ROLE") or not url or not isinstance(model_id, str) or len(model_id) > 80:
        return False
    now = clock()
    with _lock:
        if now - _written.get(model_id, -THROTTLE_SECONDS) < THROTTLE_SECONDS:
            return False
        _written[model_id] = now
    try:
        if factory is None:
            from redis import Redis

            factory = Redis.from_url
        with factory(url, socket_connect_timeout=0.5, socket_timeout=0.5) as client:
            client.hset(LAST_USED_KEY, model_id, utcnow().isoformat())
        return True
    except Exception:  # noqa: BLE001 - never let bookkeeping fail the job
        logging.getLogger(__name__).debug("Model use was not recorded")
        return False
