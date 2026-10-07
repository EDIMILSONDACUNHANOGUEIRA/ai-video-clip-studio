"""Celery entry points of the ``models`` role (imported only by that worker)."""

import logging
import threading

from celery.signals import worker_ready, worker_shutdown

from workers.celery_app import app
from workers.model_manager.jobs import publish, run_job
from workers.model_manager.settings import ModelSettings
from workers.model_manager.state import active_job, redis_client

_stopped = threading.Event()


@app.task(name="studio.models.run", ignore_result=True)
def models_run(payload: dict):
    job_id = payload.get("job_id") if isinstance(payload, dict) else None
    if isinstance(job_id, str):
        run_job(job_id, ModelSettings())


@worker_ready.connect
def start_inventory(**_kwargs):
    settings = ModelSettings()

    def beat():
        while True:
            try:
                with redis_client(settings) as client:
                    current = active_job(client)
                    publish(settings, client, active_job=current["id"] if current else None)
            except Exception:  # noqa: BLE001 - a missing inventory only means "manager offline"
                logging.getLogger(__name__).warning("Model inventory was not published")
            if _stopped.wait(settings.models_inventory_interval_seconds):
                return

    threading.Thread(target=beat, name="model-inventory", daemon=True).start()


@worker_shutdown.connect
def stop_inventory(**_kwargs):
    _stopped.set()
