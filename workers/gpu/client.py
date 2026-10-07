"""Caller side of the GPU offload: health from the GPU worker's heartbeat, requests through
Celery and the result from a short-lived Redis list. Every failure is a code; the caller then
runs its own CPU path."""

import json
import math
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from workers.gpu.schema import HEARTBEAT_KEY, OPERATIONS, GpuJob, result_key

TASK = "studio.gpu.run"


class GpuUnavailable(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _redis(settings, factory, timeout):
    if factory is None:
        from redis import Redis

        factory = Redis.from_url
    return factory(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=timeout)


def gpu_status(settings, *, redis_factory=None, now=None) -> dict | None:
    """The GPU worker's last heartbeat, or ``None`` when it is offline or malformed."""
    try:
        with _redis(settings, redis_factory, 2) as client:
            raw = client.get(HEARTBEAT_KEY)
    except Exception:  # noqa: BLE001 - unreachable broker means "offline"
        return None
    if not raw or len(raw) > 8192:
        return None
    try:
        status = json.loads(raw)
        observed = datetime.fromisoformat(status["observed_at"])
        operations = status["operations"]
        valid = (
            status.get("version") == "gpu-heartbeat-v1" and isinstance(operations, dict)
            and all(isinstance(operations.get(name), dict) and type(operations[name].get("ready")) is bool
                    for name in OPERATIONS)
            and observed.tzinfo is not None
            and (now or datetime.now(UTC)) - observed < timedelta(seconds=60)
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return status if valid else None


def run_on_gpu(settings, request, *, timeout: float, sender=None, redis_factory=None) -> str:
    """The child output text produced on the GPU worker; waits at most ``timeout`` seconds."""
    seconds = math.floor(timeout)
    if seconds < 2:
        raise GpuUnavailable("GPU_NO_TIME")
    if sender is None:
        from workers.queue import make_task_sender

        sender = make_task_sender(settings)
    job = GpuJob(request_id=uuid4(), request=request)
    try:
        # The message expires with the wait, so a busy worker never runs stale requests.
        sender(TASK, job.model_dump(mode="json"), expires_seconds=seconds)
        with _redis(settings, redis_factory, seconds + 5) as client:
            item = client.blpop([result_key(job.request_id)], timeout=seconds)
    except Exception:  # noqa: BLE001
        raise GpuUnavailable("GPU_UNREACHABLE") from None
    if item is None:
        raise GpuUnavailable("GPU_TIMEOUT")
    try:
        outcome = json.loads(item[1])
    except (ValueError, TypeError):
        raise GpuUnavailable("GPU_RESULT_INVALID") from None
    if outcome.get("status") != "ok" or not isinstance(outcome.get("output"), str):
        code = outcome.get("code")
        raise GpuUnavailable(code if isinstance(code, str) and code.startswith("GPU_") else "GPU_FAILED")
    return outcome["output"]
