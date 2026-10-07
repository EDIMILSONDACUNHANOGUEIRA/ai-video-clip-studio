"""Generative providers over ComfyUI: availability per provider and one bounded generation."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from workers.generative.catalog import PROVIDERS
from workers.generative.comfy import ComfyClient, ComfyError
from workers.generative.workflows import BUILDERS, GenerationParameters, required_inputs
from workers.model_manager.usage import mark

STATUS_KEY = "studio:generative:status"
STATUS_TTL_SECONDS = 90


class GenerativeUnavailable(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def contract_mismatches(provider, object_info: dict) -> list[str]:
    """Nodes or inputs of the approved workflow that this ComfyUI version does not declare."""
    sample = BUILDERS[provider.workflow](GenerationParameters(prompt="contract check", seed=0), "contract.png",
                                         {model.folder: model.name for model in provider.models})
    problems = []
    for node, inputs in required_inputs(sample).items():
        spec = (object_info.get(node) or {}).get("input")
        if not isinstance(spec, dict):
            problems.append(f"{node}:missing")
            continue
        declared = set(spec.get("required") or {}) | set(spec.get("optional") or {})
        problems += [f"{node}.{name}:unknown" for name in sorted(inputs - declared)]
        problems += [f"{node}.{name}:not_set" for name in sorted(set(spec.get("required") or {}) - inputs)]
    return problems


def provider_status(settings, client: ComfyClient, *, object_info=None) -> dict:
    enabled = set(settings.generative_providers) if settings.generative_enabled else set()
    online, system, models = True, {}, {}
    try:
        system = client.system()
        object_info = object_info if object_info is not None else client.object_info()
    except ComfyError:
        online, object_info = False, {}
    vram = max((d.get("vram_total") or 0 for d in system.get("devices", []) if isinstance(d, dict)), default=0)
    providers = {}
    for provider in PROVIDERS.values():
        reason, missing = None, []
        if provider.id not in enabled:
            reason = "PROVIDER_NOT_ENABLED"
        elif provider.custom_nodes:
            reason = "CUSTOM_NODES_NOT_INSTALLED"
        elif provider.workflow is None:
            reason = "WORKFLOW_UNAVAILABLE"
        elif not online:
            reason = "COMFY_OFFLINE"
        elif contract_mismatches(provider, object_info):
            reason = "COMFY_WORKFLOW_INCOMPATIBLE"
        else:
            for model in provider.models:
                if model.folder not in models:
                    try:
                        models[model.folder] = set(client.models(model.folder))
                    except ComfyError:
                        models[model.folder] = set()
                if model.name not in models[model.folder]:
                    missing.append(f"{model.folder}/{model.name}")
            reason = "MODEL_NOT_INSTALLED" if missing else None
        providers[provider.id] = {
            "available": reason is None, "reason": reason, "title": provider.title, "role": provider.role,
            "capability": provider.capability, "license": provider.license, "license_url": provider.license_url,
            "commercial_use": provider.commercial_use, "license_notes": provider.license_notes,
            "min_vram_gb": provider.min_vram_gb, "missing_models": missing,
            "vram_sufficient": (vram >= provider.min_vram_gb * 1024**3 * 0.9) if vram else None,
        }
    return {"version": "generative-status-v1", "online": online, "providers": providers,
            "observed_at": datetime.now(UTC).isoformat()}


def generate(settings, provider_id: str, parameters: GenerationParameters, image: bytes, mime: str, *,
             client: ComfyClient, max_bytes: int, check=lambda: None, clock=time.monotonic) -> bytes:
    """MP4/WebM bytes from ComfyUI, or ``GenerativeUnavailable`` with the reason."""
    entry = provider_status(settings, client)["providers"].get(provider_id)
    if entry is None or not entry["available"]:
        raise GenerativeUnavailable(entry["reason"] if entry else "PROVIDER_UNKNOWN")
    provider = PROVIDERS[provider_id]
    try:
        name = client.upload_image(image, mime=mime)
        graph = BUILDERS[provider.workflow](parameters, name, {m.folder: m.name for m in provider.models})
        prompt_id = client.submit(graph)
        outputs = client.wait(prompt_id, deadline=clock() + settings.generative_timeout_seconds, check=check)
        video = client.video_output(outputs, max_bytes=max_bytes)
        mark(provider_id.replace("_", "-"))
        return video
    except ComfyError as exc:
        raise GenerativeUnavailable(exc.code) from None


def _redis(settings, factory):
    if factory is None:
        from redis import Redis

        factory = Redis.from_url
    return factory(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=5)


def publish_status(settings, client: ComfyClient, *, redis_factory=None, object_info=None) -> dict:
    import json

    status = provider_status(settings, client, object_info=object_info)
    with _redis(settings, redis_factory) as broker:
        broker.set(STATUS_KEY, json.dumps(status), ex=STATUS_TTL_SECONDS)
    return status


def read_status(settings, *, redis_factory=None, now=None) -> dict | None:
    """The generative worker's last report, or ``None`` when it is absent, stale or malformed."""
    import json
    from datetime import timedelta

    try:
        with _redis(settings, redis_factory) as broker:
            raw = broker.get(STATUS_KEY)
        status = json.loads(raw) if raw and len(raw) <= 65536 else None
        observed = datetime.fromisoformat(status["observed_at"])
        valid = (status.get("version") == "generative-status-v1" and isinstance(status.get("providers"), dict)
                 and observed.tzinfo is not None and (now or datetime.now(UTC)) - observed < timedelta(seconds=STATUS_TTL_SECONDS))
    except Exception:  # noqa: BLE001 - absent or unreachable means "offline"
        return None
    return status if valid else None
