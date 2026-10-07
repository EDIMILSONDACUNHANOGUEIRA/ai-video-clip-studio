"""Celery entry points of the ``motion`` role (imported only by that worker)."""

import logging
import threading

from celery.signals import worker_ready, worker_shutdown

from workers.celery_app import app
from workers.motion.schema import HEARTBEAT_TTL_SECONDS
from workers.motion.settings import MotionSettings
from workers.tasks.motion import publish_heartbeat, render_motion_overlay

_stopped = threading.Event()


@app.task(name="studio.motion.render", ignore_result=True)
def motion_render(payload: dict):
    render_motion_overlay(payload, MotionSettings())


@worker_ready.connect
def start_heartbeat(**_kwargs):
    settings = MotionSettings()

    def beat():
        while True:
            try:
                if not publish_heartbeat(settings):
                    logging.getLogger(__name__).warning("Motion runtime is not ready")
            except Exception:  # noqa: BLE001 - a missing heartbeat only means "use FFmpeg"
                logging.getLogger(__name__).warning("Motion heartbeat was not published")
            if _stopped.wait(HEARTBEAT_TTL_SECONDS / 3):
                return

    threading.Thread(target=beat, name="motion-heartbeat", daemon=True).start()


@worker_shutdown.connect
def stop_heartbeat(**_kwargs):
    _stopped.set()
