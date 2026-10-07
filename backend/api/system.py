"""Authenticated hardware/feature readiness; configuration and local facts only."""

from uuid import UUID

from fastapi import Depends, Response

from backend.api.security import current_user
from backend.services.hardware import HardwareCapabilityService, read_worker_report
from workers.gpu.client import gpu_status
from workers.motion.client import motion_status


def register_system_routes(app, settings, *, worker_report=None, motion_reader=None, gpu_reader=None):
    service = HardwareCapabilityService(settings)
    worker_report = worker_report or (lambda: read_worker_report(settings))
    motion_reader = motion_reader or (lambda: motion_status(settings))
    gpu_reader = gpu_reader or (lambda: gpu_status(settings))

    @app.get("/v1/system/hardware")
    def hardware(response: Response, owner: UUID = Depends(current_user)):
        response.headers["Cache-Control"] = "no-store"
        # Jobs run on the processing worker; the API's own view is only a labelled fallback.
        report = worker_report()
        if report is not None:
            return report
        fallback = service.report()
        fallback["notes"] = [
            "O worker de processamento ainda não informou seus recursos; esta é a visão da API.",
            *fallback["notes"],
        ]
        return fallback

    @app.get("/v1/system/motion")
    def motion(response: Response, owner: UUID = Depends(current_user)):
        """Whether the animated lower third can use HyperFrames now; FFmpeg is always available."""
        response.headers["Cache-Control"] = "no-store"
        status = motion_reader() if settings.motion_enabled else None
        templates = list(status.get("templates", [])) if status else []
        reason = None if status else ("MOTION_DISABLED" if not settings.motion_enabled else "MOTION_OFFLINE")
        return {
            "version": "motion-status-v1",
            "enabled": settings.motion_enabled,
            "online": status is not None,
            "available": "lower-third-v1" in templates,
            "engine": "hyperframes",
            "engine_version": status.get("engine_version") if status else None,
            "templates": templates,
            "observed_at": status.get("observed_at") if status else None,
            "reason": reason,
            "fallback": "ffmpeg",
        }

    @app.get("/v1/system/gpu")
    def gpu(response: Response, owner: UUID = Depends(current_user)):
        """Whether SAM2/OpenCLIP/Real-ESRGAN can run on the GPU worker now; CPU is always available."""
        response.headers["Cache-Control"] = "no-store"
        status = gpu_reader() if settings.gpu_offload_enabled else None
        device = (status or {}).get("device") or {}
        operations = {name: bool(((status or {}).get("operations") or {}).get(name, {}).get("ready"))
                      for name in ("segmentation", "embedding", "restoration")}
        return {
            "version": "gpu-status-v1",
            "enabled": settings.gpu_offload_enabled,
            "online": status is not None,
            "device": device.get("name") if status else None,
            "vram_total_bytes": device.get("vram_total_bytes") if status else None,
            "cuda": device.get("cuda") if status else None,
            "operations": operations,
            "observed_at": status.get("observed_at") if status else None,
            "reason": None if status else ("GPU_DISABLED" if not settings.gpu_offload_enabled else "GPU_OFFLINE"),
            "fallback": "cpu",
        }

    @app.get("/v1/system/generative")
    def generative(response: Response, owner: UUID = Depends(current_user)):
        """Generative providers (catalog, licence, availability); traditional B-roll is the fallback."""
        from workers.generative.catalog import PROVIDERS
        from workers.generative.service import read_status

        response.headers["Cache-Control"] = "no-store"
        status = read_status(settings) if settings.generative_enabled else None
        reported = (status or {}).get("providers") or {}
        providers = []
        for provider in PROVIDERS.values():
            entry = reported.get(provider.id) or {}
            reason = None if entry.get("available") else (
                "GENERATIVE_DISABLED" if not settings.generative_enabled
                else "PROVIDER_NOT_ENABLED" if provider.id not in settings.generative_providers
                else entry.get("reason") or "GENERATIVE_OFFLINE")
            providers.append({
                "id": provider.id, "title": provider.title, "role": provider.role, "capability": provider.capability,
                "available": bool(entry.get("available")), "reason": reason, "license": provider.license,
                "license_url": provider.license_url, "commercial_use": provider.commercial_use,
                "license_notes": provider.license_notes, "min_vram_gb": provider.min_vram_gb,
                "missing_models": [m for m in entry.get("missing_models", []) if isinstance(m, str)][:8],
            })
        return {"version": "generative-system-v1", "enabled": settings.generative_enabled,
                "online": bool((status or {}).get("online")), "providers": providers,
                "fallback": "traditional_broll"}
