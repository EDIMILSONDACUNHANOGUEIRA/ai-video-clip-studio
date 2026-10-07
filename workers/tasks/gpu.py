"""``studio.gpu.run`` use case on the GPU worker. No database or storage: the typed request carries
the sample, the child's output text goes back on a short-lived Redis list."""

import json
import logging
import subprocess
import sys
import time
from datetime import UTC, datetime

from workers.gpu.executor import GpuError, execute, readiness
from workers.gpu.schema import (
    HEARTBEAT_KEY,
    HEARTBEAT_TTL_SECONDS,
    RESULT_TTL_SECONDS,
    GpuJob,
    result_key,
)

logger = logging.getLogger(__name__)
READINESS_TTL_SECONDS = 600  # readiness re-hashes the model files; refresh only every 10 min
_cache = {"at": 0.0, "value": None}


def _redis(settings, factory):
    if factory is None:
        from redis import Redis

        factory = Redis.from_url
    return factory(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=5)


def cached_readiness(settings, *, now=time.monotonic, probe=readiness):
    if _cache["value"] is None or now() - _cache["at"] > READINESS_TTL_SECONDS:
        _cache["value"], _cache["at"] = probe(settings), now()
    return _cache["value"]


def run_gpu_job(payload, settings, *, redis_factory=None, executor=execute, ready=None):
    job = GpuJob.model_validate(payload)
    try:
        output = executor(job.request, settings, ready=ready or cached_readiness(settings))
        outcome = {"status": "ok", "output": output}
    except GpuError as exc:
        outcome = {"status": "failed", "code": exc.code}
    except Exception:  # noqa: BLE001 - the caller falls back to its CPU path on any failure
        logger.warning("GPU operation failed")
        outcome = {"status": "failed", "code": "GPU_FAILED"}
    try:
        with _redis(settings, redis_factory) as client:
            target = result_key(job.request_id)
            client.rpush(target, json.dumps(outcome))
            client.expire(target, RESULT_TTL_SECONDS)
    except Exception:  # noqa: BLE001 - the caller times out and falls back
        logger.warning("GPU result was not published")
    return outcome


CUDA_PROBE = (
    "import json, torch\n"
    "ok = torch.cuda.is_available()\n"
    "p = torch.cuda.get_device_properties(0) if ok else None\n"
    "print(json.dumps({'available': ok, 'name': p.name[:80] if p else None, "
    "'vram_total_bytes': int(p.total_memory) if p else None, 'torch': torch.__version__, "
    "'cuda': torch.version.cuda}))\n"
)


def cuda_device(*, run=subprocess.run) -> dict:
    """CUDA as a child process sees it; the Celery process itself never initializes CUDA."""
    try:
        result = run([sys.executable, "-c", CUDA_PROBE], capture_output=True, text=True, timeout=60)
        device = json.loads(result.stdout)
        return device if isinstance(device, dict) and result.returncode == 0 else {"available": False}
    except Exception:  # noqa: BLE001
        return {"available": False}


def publish_heartbeat(settings, device, *, redis_factory=None, ready=None) -> bool:
    if not device.get("available"):
        return False
    document = {"version": "gpu-heartbeat-v1", "device": {k: device.get(k) for k in ("name", "vram_total_bytes", "torch", "cuda")},
                "operations": ready or cached_readiness(settings), "observed_at": datetime.now(UTC).isoformat()}
    with _redis(settings, redis_factory) as client:
        client.set(HEARTBEAT_KEY, json.dumps(document), ex=HEARTBEAT_TTL_SECONDS)
    return True
