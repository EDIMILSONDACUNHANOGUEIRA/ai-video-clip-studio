"""SMTP delivery with certificate checks; failures are sorted into retry-later and give-up."""

from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage


class TransientMailError(Exception):
    """The server or the network failed for now (4xx, disconnects, timeouts): retry later."""


class PermanentMailError(Exception):
    """The message will never be accepted as it is (5xx, refused recipient, bad credentials)."""


def deliver(settings, message: EmailMessage, *, smtp=smtplib.SMTP, smtp_ssl=smtplib.SMTP_SSL) -> None:
    context = ssl.create_default_context()
    try:
        if settings.smtp_security == "ssl":
            client = smtp_ssl(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds,
                              context=context)
        else:
            client = smtp(settings.smtp_host, settings.smtp_port, timeout=settings.smtp_timeout_seconds)
        with client:
            if settings.smtp_security == "starttls":
                client.starttls(context=context)
            if settings.smtp_username:
                password = settings.smtp_password.get_secret_value() if settings.smtp_password else ""
                client.login(settings.smtp_username, password)
            client.send_message(message)
    except smtplib.SMTPAuthenticationError:
        raise PermanentMailError("SMTP_AUTHENTICATION_FAILED") from None
    except smtplib.SMTPRecipientsRefused as refused:
        codes = [code for code, _ in refused.recipients.values()]
        raise (TransientMailError if all(400 <= code < 500 for code in codes) else PermanentMailError)(
            "SMTP_RECIPIENT_REFUSED") from None
    except smtplib.SMTPResponseException as failure:
        raise (TransientMailError if 400 <= failure.smtp_code < 500 else PermanentMailError)(
            f"SMTP_{failure.smtp_code}") from None
    except smtplib.SMTPServerDisconnected:
        raise TransientMailError("SMTP_UNAVAILABLE") from None
    except smtplib.SMTPException:
        # Before OSError (SMTPException is one): for example a server without STARTTLS, where
        # sending in clear text is never the fallback.
        raise PermanentMailError("SMTP_PROTOCOL_ERROR") from None
    except OSError:
        # Refused connections, DNS failures, timeouts and TLS errors.
        raise TransientMailError("SMTP_UNAVAILABLE") from None
