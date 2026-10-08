"""Celery entry point of the ``mail`` role (imported only by that worker, docs/ACCOUNTS.md)."""

from workers.celery_app import app
from workers.mail.delivery import send_mail
from workers.mail.settings import MailSettings

MAX_RETRIES = 5


@app.task(name="studio.mail.send", bind=True, ignore_result=True, max_retries=MAX_RETRIES)
def mail_send(self, payload: dict):
    if send_mail(payload, MailSettings()) == "retry" and self.request.retries < MAX_RETRIES:
        # 30 s, 1, 2, 4, 8 min; the message expiry (the link's lifetime) still applies.
        raise self.retry(countdown=30 * 2**self.request.retries)
