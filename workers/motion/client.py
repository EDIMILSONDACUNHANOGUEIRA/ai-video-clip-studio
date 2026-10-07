"""Renderer-side access to the motion worker: health from its heartbeat, requests through Celery
and the result from a short-lived Redis list. Every failure is reported as a code so the caller
can fall back to FFmpeg."""

import json
import math
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from workers.motion.schema import HEARTBEAT_KEY, MotionJob, MotionRequest, result_key

TASK = "studio.motion.render"


class MotionUnavailable(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _redis(settings, factory, timeout):
    if factory is None:
        from redis import Redis

        factory = Redis.from_url
    return factory(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=timeout)


def motion_status(settings, *, redis_factory=None, now=None) -> dict | None:
    """The motion worker's last heartbeat, or ``None`` when it is offline or malformed."""
    try:
        with _redis(settings, redis_factory, 2) as client:
            raw = client.get(HEARTBEAT_KEY)
    except Exception:  # noqa: BLE001 - unreachable broker means "offline"
        return None
    if not raw or len(raw) > 4096:
        return None
    try:
        status = json.loads(raw)
        observed = datetime.fromisoformat(status["observed_at"])
    except (ValueError, KeyError, TypeError):
        return None
    valid = (
        isinstance(status, dict) and status.get("version") == "motion-heartbeat-v1"
        and status.get("engine") == "hyperframes" and isinstance(status.get("templates"), list)
        and observed.tzinfo is not None
        and (now or datetime.now(UTC)) - observed < timedelta(seconds=60)
    )
    return status if valid else None


class MotionClient:
    def __init__(self, settings, storage, *, sender=None, redis_factory=None):
        self.settings = settings
        self.storage = storage
        self._sender = sender
        self._redis_factory = redis_factory

    def cached(self, request: MotionRequest) -> str | None:
        key = request.cache_key()
        return key if self.storage.size(key) is not None else None

    def overlay(self, request: MotionRequest, *, timeout: float) -> str:
        """Storage key of the rendered overlay; waits at most ``timeout`` seconds."""
        key = request.cache_key()
        if self.storage.size(key) is not None:
            return key
        seconds = math.floor(timeout)
        if seconds < 5:
            raise MotionUnavailable("MOTION_NO_TIME")
        if self._sender is None:
            from workers.queue import make_task_sender

            self._sender = make_task_sender(self.settings)
        job = MotionJob(request_id=uuid4(), request=request)
        try:
            # The message expires with the wait, so a busy worker never renders stale requests.
            self._sender(TASK, job.model_dump(mode="json"), expires_seconds=seconds)
            with _redis(self.settings, self._redis_factory, seconds + 5) as client:
                item = client.blpop([result_key(job.request_id)], timeout=seconds)
        except Exception:  # noqa: BLE001
            raise MotionUnavailable("MOTION_UNREACHABLE") from None
        if item is None:
            raise MotionUnavailable("MOTION_TIMEOUT")
        try:
            outcome = json.loads(item[1])
        except (ValueError, TypeError):
            raise MotionUnavailable("MOTION_RESULT_INVALID") from None
        if outcome.get("status") != "ok" or outcome.get("key") != key:
            code = outcome.get("code")
            raise MotionUnavailable(code if isinstance(code, str) and code.startswith("MOTION_") else "MOTION_RENDER_FAILED")
        if self.storage.size(key) is None:
            raise MotionUnavailable("MOTION_OVERLAY_MISSING")
        return key
