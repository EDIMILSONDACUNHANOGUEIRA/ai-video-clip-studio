import os

from celery.signals import worker_ready, worker_shutdown

from backend.core.observability import configure_logging
from workers import heartbeat
from workers.queue import ROLE_TASK_MODULES, create_celery

# Set by ``python -m workers.serve <role>``; absent means the historical all-in-one worker.
ROLE = os.environ.get("STUDIO_WORKER_ROLE", "all")
if ROLE not in ROLE_TASK_MODULES:
    raise RuntimeError("Unknown worker role")


def _settings():
    # No database credentials or processing settings in the motion, GPU, model manager and mail
    # containers.
    if ROLE == "motion":
        from workers.motion.settings import MotionSettings

        return MotionSettings()
    if ROLE == "gpu":
        from workers.gpu.settings import GpuSettings

        return GpuSettings()
    if ROLE == "models":
        from workers.model_manager.settings import ModelSettings

        return ModelSettings()
    if ROLE == "mail":
        from workers.mail.settings import MailSettings

        return MailSettings()
    from backend.core.settings import Settings

    return Settings()


_SETTINGS = _settings()
app = create_celery(_SETTINGS, role=ROLE)
configure_logging(_SETTINGS, f"worker-{ROLE}")


@worker_ready.connect
def start_heartbeat(**_kwargs):
    """Every role says it is alive (health checks and the Services panel read it)."""
    heartbeat.start(_SETTINGS, ROLE)


@worker_shutdown.connect
def stop_heartbeat(**_kwargs):
    heartbeat.stop()


@worker_ready.connect
def publish_hardware_report(sender=None, **_kwargs):
    """Only the processing worker reports: its models and budgets are what jobs use."""
    if ROLE in {"motion", "gpu", "models", "mail"}:
        return
    from backend.core.settings import Settings
    from backend.services.hardware import publish_if_processing

    publish_if_processing(sender, Settings)
