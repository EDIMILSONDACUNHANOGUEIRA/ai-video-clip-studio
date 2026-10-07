"""Uploaded music is probed and decoded by a worker, never by the API (docs/SERVICE_SPLIT.md).

The API publishes ``studio.music_validation`` and waits a bounded time for the worker's signal,
so a normal upload still answers with the validated asset. A slower validation leaves the asset
QUARANTINED and the interface polls; PostgreSQL stays authoritative, the signal is best effort.
"""

import math
from datetime import UTC, datetime, timedelta
from uuid import UUID

TASK = "studio.music_validation"
SIGNAL_TTL_SECONDS = 300
# The queued message expires after this, so a still-pending asset can no longer be validated
# and is reported as failed instead of waiting forever.
PENDING_LIMIT = timedelta(minutes=30)


def signal_key(asset_id) -> str:
    return f"studio:music:validated:{UUID(str(asset_id))}"


def _redis(settings, factory, timeout):
    if factory is None:
        from redis import Redis

        factory = Redis.from_url
    return factory(
        settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=timeout
    )


def signal_validated(settings, asset_id, *, redis_factory=None) -> None:
    try:
        with _redis(settings, redis_factory, 2) as client:
            key = signal_key(asset_id)
            client.rpush(key, "1")
            client.expire(key, SIGNAL_TTL_SECONDS)
    except Exception:  # noqa: BLE001 - the API falls back to reading PostgreSQL
        pass


def pending_expired(asset, now=None) -> bool:
    if asset.status != "QUARANTINED" or not asset.media_metadata.get("upload_complete"):
        return False
    created = asset.created_at
    if created is None:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (now or datetime.now(UTC)) - created > PENDING_LIMIT


class QueuedMusicValidation:
    """Production path: Celery message to the ``cpu-light`` role plus a Redis completion list."""

    def __init__(self, settings, *, sender=None, redis_factory=None):
        self.settings = settings
        self._sender = sender
        self._redis_factory = redis_factory

    def submit(self, asset_id) -> None:
        if self._sender is None:
            from workers.queue import make_task_sender

            self._sender = make_task_sender(self.settings)
        self._sender(
            TASK, {"asset_id": str(UUID(str(asset_id)))},
            expires_seconds=int(PENDING_LIMIT.total_seconds()),
        )

    def wait(self, asset_id, timeout: float) -> bool:
        if timeout <= 0:
            return False
        seconds = math.ceil(timeout)
        try:
            with _redis(self.settings, self._redis_factory, seconds + 5) as client:
                return client.blpop([signal_key(asset_id)], timeout=seconds) is not None
        except Exception:  # noqa: BLE001 - an unreachable broker means "still pending"
            return False
