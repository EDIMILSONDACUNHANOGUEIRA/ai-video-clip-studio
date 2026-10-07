"""Provider-side GPU offload: route, check the model version, run on the GPU worker, report.

``run`` returns ``(output_text, report)``; ``output_text`` is ``None`` whenever the caller must run
its own CPU child instead. The caller validates GPU output exactly like CPU output.
"""

import time
from contextvars import ContextVar

from workers.engines.router import CPU, GPU, EditingEngineRouter, EngineDecision
from workers.gpu.client import GpuUnavailable, gpu_status, run_on_gpu

# Per job (set by the job runner): whether the owner may still use GPU time, and the GPU seconds
# spent, recorded as usage when the job completes (docs/CLOUD_MODE.md).
_ACCOUNT: ContextVar[dict | None] = ContextVar("studio_gpu_account", default=None)


def start_gpu_accounting(*, allowed: bool = True) -> None:
    _ACCOUNT.set({"allowed": bool(allowed), "seconds": 0.0, "operations": 0})


def gpu_usage() -> list[dict]:
    """The current job's GPU time as a usage record (none when the GPU was not used)."""
    account = _ACCOUNT.get()
    if not account or not account["operations"]:
        return []
    return [{"kind": "gpu", "amount": account["seconds"], "details": {"operations": account["operations"]}}]


class GpuOffload:
    def __init__(self, settings, *, router=None, status_reader=gpu_status, runner=run_on_gpu):
        self.settings = settings
        self._status_reader = status_reader
        self._router = router or EditingEngineRouter(settings, status_readers={GPU: status_reader})
        self._runner = runner

    @classmethod
    def from_settings(cls, settings):
        """``None`` when offload is off, so the CPU path does not even read the heartbeat."""
        return cls(settings) if getattr(settings, "gpu_offload_enabled", False) else None

    def run(self, request, *, timeout: float):
        decision = self._router.route(request.operation, GPU)
        if decision.engine != GPU:
            return None, decision.report()
        account = _ACCOUNT.get()
        if account is not None and not account["allowed"]:
            return None, EngineDecision(request.operation, GPU, CPU, "GPU_QUOTA_EXCEEDED").report()
        status = self._status_reader(self.settings) or {}
        expected = ((status.get("operations") or {}).get(request.operation) or {}).get("model_sha256")
        if expected != request.model_sha256:
            return None, EngineDecision(request.operation, GPU, CPU, "GPU_MODEL_MISMATCH").report()
        started = time.monotonic()
        try:
            output = self._runner(self.settings, request, timeout=timeout)
        except GpuUnavailable as exc:
            return None, EngineDecision(request.operation, GPU, CPU, exc.code).report()
        if account is not None:  # GPU time spent counts even if the caller later rejects the result
            account["seconds"] += time.monotonic() - started
            account["operations"] += 1
        device = (status.get("device") or {}).get("name")
        return output, {**decision.report(), **({"device": device} if isinstance(device, str) else {})}

    @staticmethod
    def rejected(report: dict) -> dict:
        """The GPU answered, but its output failed the caller's validation: CPU path instead."""
        return {**report, "engine": CPU, "fallback_reason": "GPU_RESULT_INVALID"}
