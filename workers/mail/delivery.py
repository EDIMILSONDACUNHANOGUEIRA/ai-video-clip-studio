"""One queued account email: validate, compose, send (docs/ACCOUNTS.md)."""

import logging

from pydantic import ValidationError

from workers.mail.messages import MailRequest, compose
from workers.mail.transport import PermanentMailError, TransientMailError, deliver

log = logging.getLogger("studio.events")


def send_mail(payload, settings, *, transport=deliver) -> str:
    """``sent``, ``retry`` or ``dropped``. Logs carry the kind and the outcome, never the address,
    the token or the SMTP answer."""
    try:
        request = MailRequest.model_validate(payload)
    except ValidationError:
        log.warning("mail request refused", extra={"status": "invalid"})
        return "dropped"
    message = compose(request, sender=settings.mail_from, base_url=settings.public_base_url,
                      brand=settings.mail_brand)
    try:
        transport(settings, message)
    except TransientMailError as failure:
        log.warning("mail delivery postponed %s %s", request.kind, failure, extra={"status": "retry"})
        return "retry"
    except PermanentMailError as failure:
        log.warning("mail delivery refused %s %s", request.kind, failure, extra={"status": "failed"})
        return "dropped"
    log.info("mail sent %s", request.kind, extra={"status": "sent"})
    return "sent"
