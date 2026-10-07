"""``studio.motion.render`` use case on the motion worker. No database: the request carries the
validated data, the overlay goes to storage under a key derived here, and the outcome is pushed
to a short-lived Redis list the requesting render is waiting on."""

import json
import logging
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from backend.core.errors import DomainError
from storage import create_storage
from workers.motion.hyperframes import MAX_OVERLAY_BYTES, HyperFramesRenderer, MotionError
from workers.motion.schema import (
    HEARTBEAT_KEY,
    HEARTBEAT_TTL_SECONDS,
    RESULT_TTL_SECONDS,
    TEMPLATES,
    MotionJob,
    result_key,
)

logger = logging.getLogger(__name__)


def _redis(settings, factory):
    if factory is None:
        from redis import Redis

        factory = Redis.from_url
    return factory(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=5)


def render_motion_overlay(payload, settings, *, storage=None, renderer=None, redis_factory=None):
    job = MotionJob.model_validate(payload)
    key = job.request.cache_key()
    outcome = {"status": "ok", "key": key}
    try:
        storage = storage or create_storage(settings)
        if storage.size(key) is None:
            renderer = renderer or HyperFramesRenderer(settings)
            with tempfile.TemporaryDirectory(prefix="motion-") as work:
                overlay = renderer.render(job.request, Path(work))
                with overlay.open("rb") as stream:
                    try:
                        storage.put(key, stream, MAX_OVERLAY_BYTES)
                    except DomainError as exc:
                        # Same request rendered concurrently: the stored object is equivalent.
                        if exc.code != "OBJECT_EXISTS":
                            raise
    except MotionError as exc:
        outcome = {"status": "failed", "code": exc.code}
    except Exception:  # noqa: BLE001 - the renderer falls back to FFmpeg on any failure
        logger.warning("Motion overlay was not rendered")
        outcome = {"status": "failed", "code": "MOTION_RENDER_FAILED"}
    try:
        with _redis(settings, redis_factory) as client:
            target = result_key(job.request_id)
            client.rpush(target, json.dumps(outcome))
            client.expire(target, RESULT_TTL_SECONDS)
    except Exception:  # noqa: BLE001 - the requester times out and falls back
        logger.warning("Motion result was not published")
    return outcome


def publish_heartbeat(settings, *, renderer=None, redis_factory=None) -> bool:
    """Announce a ready runtime; requesters fall back to FFmpeg when this key is absent."""
    renderer = renderer or HyperFramesRenderer(settings)
    if not renderer.ready():
        return False
    document = {
        "version": "motion-heartbeat-v1",
        "engine": "hyperframes",
        "engine_version": renderer.version(),
        "templates": list(TEMPLATES),
        "observed_at": datetime.now(UTC).isoformat(),
    }
    with _redis(settings, redis_factory) as client:
        client.set(HEARTBEAT_KEY, json.dumps(document), ex=HEARTBEAT_TTL_SECONDS)
    return True
