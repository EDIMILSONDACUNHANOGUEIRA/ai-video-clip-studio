"""Celery entry points of the ``gpu`` role (imported only by that worker)."""

import logging
import threading

from celery.signals import worker_ready, worker_shutdown

from workers.celery_app import app
from workers.gpu.schema import HEARTBEAT_TTL_SECONDS
from workers.gpu.settings import GpuSettings
from workers.tasks.gpu import cuda_device, publish_heartbeat, run_gpu_job

_stopped = threading.Event()


@app.task(name="studio.gpu.run", ignore_result=True)
def gpu_run(payload: dict):
    run_gpu_job(payload, GpuSettings())


@worker_ready.connect
def start_heartbeat(**_kwargs):
    settings = GpuSettings()

    def beat():
        device = cuda_device()
        if not device.get("available"):
            logging.getLogger(__name__).warning("CUDA is not available to the GPU worker")
        while True:
            try:
                publish_heartbeat(settings, device)
            except Exception:  # noqa: BLE001 - a missing heartbeat only means "use the CPU path"
                logging.getLogger(__name__).warning("GPU heartbeat was not published")
            if _stopped.wait(HEARTBEAT_TTL_SECONDS / 3):
                return

    threading.Thread(target=beat, name="gpu-heartbeat", daemon=True).start()


@worker_shutdown.connect
def stop_heartbeat(**_kwargs):
    _stopped.set()
