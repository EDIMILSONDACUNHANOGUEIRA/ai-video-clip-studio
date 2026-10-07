"""Redis records shared by the API and the ``models`` worker: the inventory heartbeat, one job at a
time (lock, record, cancel flag) and when each model was last used. Nothing here touches files."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

INVENTORY_KEY = "studio:models:inventory"
INVENTORY_VERSION = "model-inventory-v1"
INVENTORY_TTL_SECONDS = 180
MAX_INVENTORY_BYTES = 512 * 1024
LAST_USED_KEY = "studio:models:last_used"
ACTIVE_KEY = "studio:models:active"
ACTIVE_TTL_SECONDS = 120
JOB_TTL_SECONDS = 7 * 86_400
# A queued message expires after this; a record still QUEUED later is reported as expired.
QUEUE_EXPIRY_SECONDS = 300
ACTIONS = ("install", "uninstall", "verify", "clean_cache")
FINAL = ("COMPLETED", "FAILED", "CANCELLED")
# Compare-and-delete: only the job that holds the lock may release it.
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
_REFRESH = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('expire', KEYS[1], ARGV[2]) else return 0 end"


def redis_client(settings, factory=None, timeout: float = 2):
    if factory is None:
        from redis import Redis

        factory = Redis.from_url
    return factory(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=timeout)


def utcnow() -> datetime:
    return datetime.now(UTC)


def job_key(job_id) -> str:
    return f"studio:models:job:{UUID(str(job_id))}"


def cancel_key(job_id) -> str:
    return f"studio:models:cancel:{UUID(str(job_id))}"


def _load(raw, limit):
    if not raw or len(raw) > limit:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# --- Inventory -------------------------------------------------------------------------------

def publish_inventory(client, inventory: dict) -> None:
    content = json.dumps(inventory, separators=(",", ":"), sort_keys=True)
    if len(content) > MAX_INVENTORY_BYTES:
        raise ValueError("MODEL_INVENTORY_TOO_LARGE")
    client.set(INVENTORY_KEY, content, ex=INVENTORY_TTL_SECONDS)


def read_inventory(settings, *, redis_factory=None, now=None) -> dict | None:
    """The model worker's last inventory, or ``None`` when it is offline, stale or malformed."""
    try:
        with redis_client(settings, redis_factory) as client:
            inventory = _load(client.get(INVENTORY_KEY), MAX_INVENTORY_BYTES)
    except Exception:  # noqa: BLE001 - unreachable broker means "offline"
        return None
    if not inventory or inventory.get("version") != INVENTORY_VERSION:
        return None
    try:
        observed = datetime.fromisoformat(inventory["observed_at"])
        fresh = observed.tzinfo is not None and (now or utcnow()) - observed < timedelta(seconds=INVENTORY_TTL_SECONDS)
    except (KeyError, TypeError, ValueError):
        return None
    files = inventory.get("files")
    return inventory if fresh and isinstance(files, dict) else None


# --- Last use ------------------------------------------------------------------------------------

def read_last_used(settings, *, redis_factory=None) -> dict[str, str]:
    try:
        with redis_client(settings, redis_factory) as client:
            values = client.hgetall(LAST_USED_KEY) or {}
    except Exception:  # noqa: BLE001
        return {}
    result = {}
    for key, value in list(values.items())[:256]:
        key = key.decode() if isinstance(key, bytes) else key
        value = value.decode() if isinstance(value, bytes) else value
        try:
            datetime.fromisoformat(value)
        except (TypeError, ValueError):
            continue
        result[str(key)[:80]] = value
    return result


# --- Jobs ------------------------------------------------------------------------------------------

def create_job(client, action: str, model_id: str | None, payload: dict | None = None) -> dict | None:
    """A QUEUED record holding the single-job lock, or ``None`` when another job holds it."""
    if action not in ACTIONS:
        raise ValueError("MODEL_JOB_ACTION_INVALID")
    job_id = str(uuid4())
    if not client.set(ACTIVE_KEY, job_id, nx=True, ex=ACTIVE_TTL_SECONDS):
        return None
    job = {"id": job_id, "action": action, "model_id": model_id, "status": "QUEUED", "payload": payload or {},
           "bytes_done": 0, "bytes_total": 0, "error_code": None, "result": None,
           "created_at": utcnow().isoformat(), "updated_at": utcnow().isoformat()}
    client.set(job_key(job_id), json.dumps(job), ex=JOB_TTL_SECONDS)
    return job


def save_job(client, job: dict) -> dict:
    job["updated_at"] = utcnow().isoformat()
    client.set(job_key(job["id"]), json.dumps(job), ex=JOB_TTL_SECONDS)
    return job


def read_job(client, job_id, *, now=None) -> dict | None:
    try:
        key = job_key(job_id)
    except ValueError:
        return None
    job = _load(client.get(key), 64 * 1024)
    if not job:
        return None
    current = now or utcnow()
    try:
        updated = datetime.fromisoformat(job["updated_at"])
    except (KeyError, TypeError, ValueError):
        return None
    # A message that was never picked up expired in the broker; a running job that stopped
    # reporting lost its worker. Both are final, so the next job can start.
    if job.get("status") == "QUEUED" and current - updated > timedelta(seconds=QUEUE_EXPIRY_SECONDS + 60):
        job.update(status="FAILED", error_code="MODEL_JOB_EXPIRED")
    elif job.get("status") == "RUNNING" and current - updated > timedelta(seconds=ACTIVE_TTL_SECONDS * 2):
        job.update(status="FAILED", error_code="MODEL_JOB_STALE")
    return job


def active_job(client) -> dict | None:
    value = client.get(ACTIVE_KEY)
    if not value:
        return None
    job = read_job(client, value.decode() if isinstance(value, bytes) else value)
    return job if job and job.get("status") not in FINAL else None


def release(client, job_id: str) -> None:
    client.eval(_RELEASE, 1, ACTIVE_KEY, job_id)


def refresh(client, job_id: str) -> bool:
    return bool(client.eval(_REFRESH, 1, ACTIVE_KEY, job_id, ACTIVE_TTL_SECONDS))


def request_cancel(client, job_id: str) -> None:
    client.set(cancel_key(job_id), "1", ex=86_400)


def cancel_requested(client, job_id: str) -> bool:
    return bool(client.exists(cancel_key(job_id)))
