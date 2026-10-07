"""EditingEngineRouter: which engine performs an editing operation.

FFmpeg (and the CPU children of the professional tools) is the default and every alternative's
fallback. Alternatives today: the brand lower third animated by HyperFrames on the motion worker,
and SAM2 segmentation, OpenCLIP embeddings and Real-ESRGAN restoration on the GPU worker. The
router only chooses; cuts, captions, effects and the rest of the pipeline keep their existing
providers (ToolRegistry/EffectsRegistry), which this module does not duplicate.
"""

from dataclasses import dataclass

from workers.gpu.client import gpu_status
from workers.motion.client import motion_status

FFMPEG = "ffmpeg"
CPU = "cpu"
HYPERFRAMES = "hyperframes"
GPU = "gpu"
# Operation -> (default engine, alternative engine, readiness check on the alternative's status).
ALTERNATIVES = {
    "lower_third": (FFMPEG, HYPERFRAMES, lambda status: "lower-third-v1" in status.get("templates", [])),
    "segmentation": (CPU, GPU, lambda status: status["operations"]["segmentation"]["ready"]),
    "embedding": (CPU, GPU, lambda status: status["operations"]["embedding"]["ready"]),
    "restoration": (CPU, GPU, lambda status: status["operations"]["restoration"]["ready"]),
}
# Engine -> (settings flag, reason prefix).
ENGINES = {HYPERFRAMES: ("motion_enabled", "MOTION"), GPU: ("gpu_offload_enabled", "GPU")}
UNAVAILABLE = {HYPERFRAMES: "MOTION_TEMPLATE_UNAVAILABLE", GPU: "GPU_OPERATION_UNAVAILABLE"}


@dataclass(frozen=True)
class EngineDecision:
    operation: str
    requested: str
    engine: str
    reason: str | None = None  # why the requested engine is not used

    def report(self) -> dict:
        return {"operation": self.operation, "requested": self.requested, "engine": self.engine,
                **({"fallback_reason": self.reason} if self.reason else {})}


class EditingEngineRouter:
    def __init__(self, settings, *, status_reader=None, status_readers=None):
        self.settings = settings
        self._readers = {HYPERFRAMES: motion_status, GPU: gpu_status, **(status_readers or {})}
        if status_reader is not None:  # the motion reader, as tests and older callers pass it
            self._readers[HYPERFRAMES] = status_reader

    def route(self, operation: str, requested: str | None = None) -> EngineDecision:
        default, alternative, ready = ALTERNATIVES.get(operation, (FFMPEG, None, None))
        requested = requested or default
        if requested in (FFMPEG, CPU, default) or alternative is None or alternative != requested:
            unsupported = requested not in (FFMPEG, CPU, default)
            return EngineDecision(operation, requested, default, "ENGINE_UNSUPPORTED" if unsupported else None)
        flag, prefix = ENGINES[alternative]
        if not getattr(self.settings, flag, False):
            return EngineDecision(operation, requested, default, f"{prefix}_DISABLED")
        status = self._readers[alternative](self.settings)
        if status is None:
            return EngineDecision(operation, requested, default, f"{prefix}_OFFLINE")
        try:
            available = bool(ready(status))
        except (KeyError, TypeError):
            available = False
        if not available:
            return EngineDecision(operation, requested, default, UNAVAILABLE[alternative])
        return EngineDecision(operation, requested, alternative)
