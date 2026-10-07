"""Local hardware facts and per-feature readiness.

No downloads, no subprocesses and no inference; the only write is the worker's report.
Facts describe the measuring container's view (it only sees a GPU passed through to it).
"""

from __future__ import annotations

import json
import logging
import os
import platform
from datetime import UTC, datetime
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path

VERSION = "hardware-capabilities-v1"
STATUSES = ("available", "slow", "requires_gpu", "unavailable")
GIB = 1024**3


def _meminfo(path=Path("/proc/meminfo")):
    values = {}
    try:
        for line in path.read_text(encoding="ascii").splitlines()[:64]:
            name, _, rest = line.partition(":")
            parts = rest.split()
            if parts and parts[0].isdigit():
                values[name] = int(parts[0]) * 1024
    except (OSError, UnicodeDecodeError):
        return None, None
    return values.get("MemTotal"), values.get("MemAvailable")


def _cgroup_memory(path=Path("/sys/fs/cgroup/memory.max")):
    try:
        value = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return int(value) if value.isdigit() else None


def _cgroup_cpus(path=Path("/sys/fs/cgroup/cpu.max")):
    try:
        quota, period = path.read_text(encoding="ascii").split()[:2]
        return round(int(quota) / int(period), 2) if quota != "max" and int(period) else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _nvidia_proc(root=Path("/proc/driver/nvidia/gpus")):
    try:
        for entry in sorted(root.iterdir())[:4]:
            for line in (entry / "information").read_text(encoding="ascii").splitlines()[:32]:
                if line.startswith("Model:"):
                    return line.split(":", 1)[1].strip()[:80]
    except (OSError, UnicodeDecodeError):
        return None
    return None


@lru_cache(maxsize=1)
def _torch_cuda():
    """Only consulted when GPU use is enabled; importing torch is costly."""
    try:
        import torch

        if not torch.cuda.is_available():
            return None
        properties = torch.cuda.get_device_properties(0)
        return {"device": str(properties.name)[:80], "vram_total_bytes": int(properties.total_memory)}
    except Exception:  # noqa: BLE001 - any binding failure means "not usable"
        return None


class HardwareCapabilityService:
    def __init__(self, settings, *, probes=None):
        self.settings = settings
        defaults = {
            "meminfo": _meminfo, "memory_limit": _cgroup_memory, "cpu_quota": _cgroup_cpus,
            "nvidia_proc": _nvidia_proc, "torch_cuda": _torch_cuda, "find_spec": find_spec,
            "cpu_count": os.cpu_count,
        }
        self.probes = {**defaults, **(probes or {})}

    def hardware(self) -> dict:
        total, available = self.probes["meminfo"]()
        limit = self.probes["memory_limit"]()
        quota = self.probes["cpu_quota"]()
        cpus = self.probes["cpu_count"]() or 1
        cuda = None
        if self.settings.advanced_gpu_enabled and self.probes["find_spec"]("torch") is not None:
            cuda = self.probes["torch_cuda"]()
        visible = self.probes["nvidia_proc"]()
        return {
            "platform": platform.system().lower()[:20],
            "cpu_count": cpus,
            "cpu_quota": quota,
            "effective_cpus": min(cpus, quota) if quota else cpus,
            "ram_total_bytes": total,
            "ram_available_bytes": available,
            "memory_limit_bytes": limit if limit and (not total or limit < total) else None,
            "cuda": {
                "available": cuda is not None,
                "device": (cuda or {}).get("device") or visible,
                "vram_total_bytes": (cuda or {}).get("vram_total_bytes"),
                "gpu_use_enabled": self.settings.advanced_gpu_enabled,
                "reason": None if cuda else (
                    "GPU_USE_DISABLED" if not self.settings.advanced_gpu_enabled
                    else "NO_CUDA_DEVICE_VISIBLE"
                ),
            },
        }

    def features(self, hardware: dict) -> list[dict]:
        s, spec = self.settings, self.probes["find_spec"]
        gpu = hardware["cuda"]["available"]
        cpus = hardware["effective_cpus"]
        memory = hardware["memory_limit_bytes"] or hardware["ram_total_bytes"] or 0
        offline_video = s.advanced_offline_verified
        rows = []

        def add(identifier, label, flag, enabled, ready, reason, *, heavy=False, gpu_only=False,
                min_memory=0):
            if not enabled:
                status, why = "unavailable", "DISABLED_BY_FLAG"
            elif not ready:
                status, why = "unavailable", reason
            elif gpu_only and not gpu:
                status, why = "requires_gpu", "CUDA_REQUIRED"
            elif heavy and not gpu:
                status, why = "slow", "CPU_ONLY"
            elif cpus < 2 or (min_memory and memory and memory < min_memory):
                status, why = "slow", "LIMITED_CPU_OR_MEMORY"
            else:
                status, why = "available", None
            rows.append({"id": identifier, "label": label, "flag": flag, "enabled": bool(enabled),
                         "status": status, "reason": why, "gpu_recommended": heavy or gpu_only})

        add("transcription", "Transcrição local", None, True,
            Path(s.asr_model_path).exists(), "ASR_MODEL_MISSING", min_memory=2 * GIB)
        add("ai_director", "Diretor de edição (LLM local)", "STUDIO_DIRECTOR_OLLAMA_ENABLED",
            s.director_ollama_enabled, bool(s.director_ollama_model), "MODEL_NOT_CONFIGURED",
            heavy=True)
        add("openclip", "Busca visual semântica (OpenCLIP)", "STUDIO_OPENCLIP_ENABLED",
            s.openclip_enabled, bool(s.openclip_model_path and s.openclip_model_sha256),
            "LOCAL_WEIGHTS_REQUIRED", min_memory=3 * GIB)
        add("mediapipe", "Rosto e pose (MediaPipe)", "STUDIO_MEDIAPIPE_ENABLED",
            s.mediapipe_enabled, bool(s.mediapipe_face_model_path), "LOCAL_MODEL_REQUIRED")
        add("voice_enhancement", "Limpeza de voz (DeepFilterNet)", "STUDIO_DEEPFILTER_ENABLED",
            s.deepfilter_enabled,
            bool(s.audio_offline_verified and s.deepfilter_binary_path and s.deepfilter_model_path),
            "LOCAL_RUNTIME_REQUIRED")
        add("speaker_analysis", "Separação de falantes (pyannote)", "STUDIO_DIARIZATION_ENABLED",
            s.diarization_enabled,
            bool(s.pyannote_model_directory and s.pyannote_model_manifest_sha256
                 and s.audio_offline_verified),
            "LOCAL_WEIGHTS_REQUIRED", heavy=True, min_memory=4 * GIB)
        add("object_tracking", "Rastreamento (ByteTrack)", "STUDIO_BYTETRACK_ENABLED",
            s.advanced_tracking_enabled, offline_video, "OFFLINE_VERIFICATION_REQUIRED")
        add("segmentation", "Recorte de objetos (SAM 2)", "STUDIO_SAM2_ENABLED", s.sam2_enabled,
            bool(offline_video and s.sam2_model_path and s.sam2_source_root),
            "LOCAL_WEIGHTS_REQUIRED", heavy=True, min_memory=4 * GIB)
        add("upscale", "Melhoria de resolução (Real-ESRGAN)", "STUDIO_REALESRGAN_ENABLED",
            s.realesrgan_enabled, bool(offline_video and s.realesrgan_model_path),
            "LOCAL_WEIGHTS_REQUIRED", heavy=True)
        add("interpolation", "Câmera lenta suave (RIFE)", "STUDIO_RIFE_ENABLED", s.rife_enabled,
            bool(offline_video and s.rife_binary_path and s.rife_model_directory),
            "LOCAL_RUNTIME_REQUIRED", heavy=True)
        add("color", "Cor profissional (OCIO)", "STUDIO_OCIO_ENABLED", s.ocio_enabled,
            spec("PyOpenColorIO") is not None, "BINDING_NOT_INSTALLED")
        add("timeline", "Exportar timeline (OTIO)", "STUDIO_OTIO_ENABLED", s.otio_enabled,
            spec("opentimelineio") is not None, "BINDING_NOT_INSTALLED")
        add("quality_review", "Revisão de qualidade", "STUDIO_PROFESSIONAL_QUALITY_ENABLED",
            s.professional_quality_enabled, True, None)
        add("thumbnails", "Miniaturas", "STUDIO_PROFESSIONAL_THUMBNAILS_ENABLED",
            s.professional_thumbnails_enabled, True, None)
        add("word_alignment", "Alinhamento fino de palavras (WhisperX)", None, False, False,
            "NOT_INTEGRATED")
        rows[-1]["reason"] = "NOT_INTEGRATED"
        return rows

    def report(self) -> dict:
        hardware = self.hardware()
        features = self.features(hardware)
        recommendations = []
        if not hardware["cuda"]["available"] and any(f["status"] == "slow" and f["gpu_recommended"]
                                                     for f in features):
            recommendations.append(
                "Recursos pesados rodam na CPU e podem demorar; prefira prévias em baixa resolução."
            )
        memory = hardware["memory_limit_bytes"] or hardware["ram_total_bytes"]
        if memory and memory < 4 * GIB:
            recommendations.append("Menos de 4 GiB de memória: ative um modelo pesado por vez.")
        return {
            "version": VERSION,
            "scope": "service_view",
            "hardware": hardware,
            "features": features,
            "recommendations": recommendations,
            "notes": ["Uma GPU do computador só aparece aqui se for repassada ao contêiner."],
        }


# The API container has neither the models nor the CPU/memory budget of the processing
# worker, so the worker publishes its own view and the API serves it.
WORKER_REPORT_KEY = "studio:hardware:worker"
# The processing role queue, and its pre-split name for workers started with an old command.
PROCESSING_QUEUES = frozenset({"cpu", "gpu_heavy"})
MAX_REPORT_BYTES = 65536


def _redis(settings, factory):
    if factory is None:
        from redis import Redis

        factory = Redis.from_url
    return factory(settings.redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=2)


def publish_worker_report(settings, *, redis_factory=None, service=None) -> dict:
    report = (service or HardwareCapabilityService(settings)).report()
    report.update(scope="worker_view", observed_at=datetime.now(UTC).isoformat())
    payload = json.dumps(report, allow_nan=False)
    if len(payload) > MAX_REPORT_BYTES:
        raise ValueError("Hardware report exceeds bounds")
    with _redis(settings, redis_factory) as client:
        client.set(WORKER_REPORT_KEY, payload)
    return report


def read_worker_report(settings, *, redis_factory=None) -> dict | None:
    """The last report of the processing worker, or ``None`` when absent or malformed."""
    try:
        with _redis(settings, redis_factory) as client:
            raw = client.get(WORKER_REPORT_KEY)
    except Exception:  # noqa: BLE001 - an unreachable broker means "not reported"
        return None
    if not raw or len(raw) > MAX_REPORT_BYTES:
        return None
    try:
        report = json.loads(raw)
    except ValueError:
        return None
    valid = (
        isinstance(report, dict) and report.get("version") == VERSION
        and report.get("scope") == "worker_view" and isinstance(report.get("features"), list)
        and all(isinstance(f, dict) and f.get("status") in STATUSES for f in report["features"])
    )
    return report if valid else None


def publish_if_processing(sender, settings_factory) -> bool:
    """``worker_ready`` hook; a missing report must never stop a worker."""
    try:
        queues = set((sender.app.amqp.queues.consume_from or {}).keys())
    except AttributeError:
        return False
    if not queues & PROCESSING_QUEUES:
        return False
    try:
        publish_worker_report(settings_factory())
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("Hardware report was not published")
        return False
    return True
