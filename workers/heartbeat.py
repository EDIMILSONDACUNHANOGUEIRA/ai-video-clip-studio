"""Liveness of every worker role, for the health checks and the Services panel (docs/CLOUD_MODE.md).

Each role publishes a small record every 30 s (expires after 90 s). The processing role also says
whether the local LLM answers, because Ollama is reachable from the worker, not from the API.
Nothing here carries media, prompts or credentials.
"""

from __future__ import annotations

import json
import logging
import threading
import urllib.request
from datetime import UTC, datetime, timedelta

VERSION = "worker-heartbeat-v1"
INTERVAL_SECONDS, TTL_SECONDS = 30, 90
_stopped = threading.Event()


def key(role: str) -> str:
    return f"studio:workers:{role}"


def ollama_check(settings, *, opener=urllib.request.urlopen) -> dict | None:
    """``None`` when the director does not use Ollama; otherwise whether it answers with the model."""
    model = getattr(settings, "director_ollama_model", None) if getattr(settings, "director_ollama_enabled", False) else (
        getattr(settings, "llm_model", None) if getattr(settings, "llm_provider", None) == "ollama" else None)
    if model is None:
        return None
    url = str(getattr(settings, "ollama_url", "") or "").rstrip("/")
    try:
        with opener(urllib.request.Request(url + "/api/tags"), timeout=2) as response:
            names = {item.get("name") for item in json.loads(response.read(65536)).get("models", [])}
        return {"reachable": True, "model_present": model in names}
    except Exception:  # noqa: BLE001 - any failure means "not answering"
        return {"reachable": False, "model_present": False}


def payload(settings, role: str) -> dict:
    checks = {}
    if role in {"cpu", "all"}:
        ollama = ollama_check(settings)
        if ollama is not None:
            checks["ollama"] = ollama
    return {"version": VERSION, "role": role, "observed_at": datetime.now(UTC).isoformat(), "checks": checks}


def publish(settings, role: str, *, redis_factory=None) -> None:
    if redis_factory is None:
        from redis import Redis

        redis_factory = Redis.from_url
    with redis_factory(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2) as client:
        client.set(key(role), json.dumps(payload(settings, role)), ex=TTL_SECONDS)


def read(settings, role: str, *, redis_factory=None, now=None) -> dict | None:
    """The role's last heartbeat while fresh, else ``None``."""
    try:
        if redis_factory is None:
            from redis import Redis

            redis_factory = Redis.from_url
        with redis_factory(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2) as client:
            raw = client.get(key(role))
        record = json.loads(raw) if raw and len(raw) <= 16384 else None
        observed = datetime.fromisoformat(record["observed_at"])
    except Exception:  # noqa: BLE001 - unreadable means offline
        return None
    fresh = record.get("version") == VERSION and (now or datetime.now(UTC)) - observed < timedelta(seconds=TTL_SECONDS)
    return record if fresh else None


def start(settings, role: str) -> None:
    def beat():
        while True:
            try:
                publish(settings, role)
            except Exception:  # noqa: BLE001 - a missing heartbeat only shows the role as offline
                logging.getLogger(__name__).warning("Worker heartbeat was not published")
            if _stopped.wait(INTERVAL_SECONDS):
                return

    threading.Thread(target=beat, name="worker-heartbeat", daemon=True).start()


def stop() -> None:
    _stopped.set()
