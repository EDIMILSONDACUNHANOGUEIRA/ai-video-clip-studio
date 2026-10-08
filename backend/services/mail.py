"""Queue an account email for the ``mail`` worker (docs/ACCOUNTS.md).

The request is validated here, before it leaves the API, with the same model the worker uses. The
message waits in the broker at most as long as the link it carries is valid, so a link is never
delivered after it expired.
"""

from __future__ import annotations

import logging

from workers.mail.messages import MailRequest

log = logging.getLogger("studio.events")
NOTICE_EXPIRY_SECONDS = 24 * 3600


class MailQueue:
    def __init__(self, settings, send=None):
        self.settings, self._send = settings, send

    def _sender(self):
        if self._send is None:
            from workers.queue import make_task_sender

            self._send = make_task_sender(self.settings)
        return self._send

    def __call__(self, kind: str, to: str, **fields) -> bool:
        """Queues the email; ``False`` when the broker is unavailable (never raises)."""
        request = MailRequest(kind=kind, to=to, **fields)
        expiry = request.expires_minutes * 60 if request.expires_minutes else NOTICE_EXPIRY_SECONDS
        try:
            self._sender()("studio.mail.send", request.model_dump(exclude_none=True), expires_seconds=expiry)
        except Exception:  # noqa: BLE001 - the account change stands; the person can ask again
            log.warning("mail not queued %s", kind, extra={"status": "broker_unavailable"})
            return False
        return True
