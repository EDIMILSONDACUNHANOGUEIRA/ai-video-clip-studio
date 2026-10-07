"""Status heartbeat of the ``generative`` role (imported only by that worker)."""

import logging
import threading
import time

from celery.signals import worker_ready, worker_shutdown

from workers.generative.comfy import ComfyClient, ComfyError

_stopped = threading.Event()
OBJECT_INFO_TTL_SECONDS = 600


@worker_ready.connect
def start_status(**_kwargs):
    from backend.core.settings import Settings
    from workers.generative.service import publish_status

    settings = Settings()

    def beat():
        client, cached, fetched = ComfyClient(settings.comfy_url), None, 0.0
        while True:
            try:
                if cached is None or time.monotonic() - fetched > OBJECT_INFO_TTL_SECONDS:
                    try:
                        cached, fetched = client.object_info(), time.monotonic()
                    except ComfyError:
                        cached = None
                publish_status(settings, client, object_info=cached)
            except Exception:  # noqa: BLE001 - a missing report only means "unavailable"
                logging.getLogger(__name__).warning("Generative status was not published")
            if _stopped.wait(30):
                client.close()
                return

    threading.Thread(target=beat, name="generative-status", daemon=True).start()


@worker_shutdown.connect
def stop_status(**_kwargs):
    _stopped.set()
