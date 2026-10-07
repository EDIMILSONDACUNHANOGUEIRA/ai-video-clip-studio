"""Health of every service (docs/CLOUD_MODE.md).

The public probes (``/health/<service>``) answer only ok / degraded / down / disabled; the
authenticated Services panel also gets a reason code. Results are cached for a few seconds so the
probes cannot be used to load the database, Redis or the bucket.
"""

from __future__ import annotations

import os
import threading
import time

from sqlalchemy import text

CACHE_SECONDS = 5
SERVICES = ("api", "database", "redis", "storage", "cpu-worker", "cpu-light-worker", "io-worker",
            "hyperframes", "gpu", "comfy", "ollama", "models")
LABELS = {
    "api": "API", "database": "Banco de dados", "redis": "Fila (Redis)", "storage": "Armazenamento",
    "cpu-worker": "Worker de processamento", "cpu-light-worker": "Worker leve", "io-worker": "Downloads",
    "hyperframes": "Motion (HyperFrames)", "gpu": "Worker GPU", "comfy": "IA generativa (ComfyUI)",
    "ollama": "LLM local (Ollama)", "models": "Gerenciador de modelos",
}
REQUIRED = {"api", "database", "redis", "storage", "cpu-worker", "cpu-light-worker"}
ROLES = {"cpu-worker": "cpu", "cpu-light-worker": "cpu-light", "io-worker": "io"}


def _result(status: str, reason: str | None = None) -> dict:
    return {"status": status, "reason": reason}


class HealthService:
    def __init__(self, settings, sessions, storage, *, readers: dict | None = None, clock=time.monotonic):
        self.settings, self.sessions, self.storage, self.clock = settings, sessions, storage, clock
        self.readers = readers or {}
        self._cache: dict[str, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def check(self, name: str) -> dict:
        if name not in SERVICES:
            raise KeyError(name)
        now = self.clock()
        with self._lock:
            cached = self._cache.get(name)
            if cached and cached[0] > now:
                return cached[1]
        try:
            result = self._compute(name)
        except Exception:  # noqa: BLE001 - a probe failure is a "down" answer, never a 500
            result = _result("down", "CHECK_FAILED")
        with self._lock:
            self._cache[name] = (now + CACHE_SECONDS, result)
        return result

    def summary(self) -> dict:
        services = []
        for name in SERVICES:
            result = self.check(name)
            services.append({"id": name, "label": LABELS[name], "required": name in REQUIRED, **result})
        if any(item["status"] == "down" for item in services if item["required"]):
            overall = "down"
        elif any(item["status"] in {"down", "degraded"} for item in services):
            overall = "degraded"
        else:
            overall = "ok"
        return {"version": "services-v1", "deployment_mode": self.settings.deployment_mode,
                "overall": overall, "services": services}

    # --- Individual probes ---------------------------------------------------------------------

    def _reader(self, name, default):
        return self.readers.get(name, default)

    def _heartbeat(self, role):
        from workers import heartbeat

        return self._reader("heartbeat", lambda role: heartbeat.read(self.settings, role))(role)

    def _compute(self, name: str) -> dict:
        settings = self.settings
        if name == "api":
            return _result("ok")
        if name == "database":
            with self.sessions() as session:
                session.execute(text("SELECT 1"))
            return _result("ok")
        if name == "redis":
            def ping():
                from redis import Redis

                with Redis.from_url(settings.redis_url.get_secret_value(), socket_connect_timeout=2,
                                    socket_timeout=2) as client:
                    return client.ping()
            return _result("ok") if self._reader("redis", ping)() else _result("down", "REDIS_UNAVAILABLE")
        if name == "storage":
            return self._storage()
        if name in ROLES:
            return _result("ok") if self._heartbeat(ROLES[name]) else _result("down", "WORKER_OFFLINE")
        if name == "hyperframes":
            if not settings.motion_enabled:
                return _result("disabled", "MOTION_DISABLED")
            from workers.motion.client import motion_status

            status = self._reader("motion", motion_status)(settings)
            return _result("ok") if status else _result("down", "MOTION_OFFLINE")
        if name == "gpu":
            if not settings.gpu_offload_enabled:
                return _result("disabled", "GPU_DISABLED")
            from workers.gpu.client import gpu_status

            return _result("ok") if self._reader("gpu", gpu_status)(settings) else _result("down", "GPU_OFFLINE")
        if name == "comfy":
            if not settings.generative_enabled:
                return _result("disabled", "GENERATIVE_DISABLED")
            from workers.generative.service import read_status

            status = self._reader("comfy", read_status)(settings)
            return _result("ok") if status and status.get("online") else _result("down", "COMFY_OFFLINE")
        if name == "ollama":
            processing = self._heartbeat("cpu")
            if processing is None:
                return _result("down", "WORKER_OFFLINE")
            check = (processing.get("checks") or {}).get("ollama")
            if check is None:
                return _result("disabled", "OLLAMA_NOT_CONFIGURED")
            if not check.get("reachable"):
                return _result("down", "OLLAMA_OFFLINE")
            return _result("ok") if check.get("model_present") else _result("degraded", "OLLAMA_MODEL_MISSING")
        if name == "models":
            from workers.model_manager.state import read_inventory

            return _result("ok") if self._reader("models", read_inventory)(settings) else _result("down", "MODEL_MANAGER_OFFLINE")
        raise KeyError(name)

    def _storage(self) -> dict:
        storage = self.storage
        if getattr(storage, "backend", "local") == "s3":
            probe = self._reader("bucket", lambda: storage.client.head_bucket(Bucket=storage.bucket))
            probe()
            return _result("ok")
        root = getattr(storage, "root", None)
        if root is None or not os.path.isdir(root) or not os.access(root, os.W_OK):
            return _result("down", "STORAGE_UNAVAILABLE")
        return _result("ok")
