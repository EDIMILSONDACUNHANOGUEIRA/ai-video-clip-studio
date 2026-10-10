"""The mail worker (docs/ACCOUNTS.md): validated requests, Portuguese messages with escaped values,
links carrying the token in the fragment, SMTP with TLS, retry or give up, and logs without the
address or the token."""

import logging
import smtplib
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from workers.mail import delivery
from workers.mail.messages import MailRequest, compose
from workers.mail.settings import MailSettings
from workers.mail.transport import PermanentMailError, TransientMailError, deliver

TOKEN = "A" * 20 + "b-_" + "9" * 20


def settings(**extra):
    values = dict(redis_url="redis://redis:6379/0", smtp_host="smtp.resend.com", smtp_port=465, smtp_security="ssl",
                  smtp_username="resend", smtp_password="re_fixture_only", mail_from="ClipStudio <no-reply@exemplo.com>",
                  public_base_url="https://app.exemplo.com")
    values.update(extra)
    return MailSettings(**values)


@pytest.mark.parametrize(("kind", "fields", "path"), [
    ("verify_email", {"token": TOKEN, "expires_minutes": 1440}, "/conta/confirmar#token="),
    ("reset_password", {"token": TOKEN, "expires_minutes": 30}, "/conta/redefinir#token="),
    ("change_email", {"token": TOKEN, "expires_minutes": 1440}, "/conta/novo-email#token="),
])
def test_link_emails_carry_the_token_in_the_fragment_and_state_the_lifetime(kind, fields, path):
    message = compose(MailRequest(kind=kind, to="ana@exemplo.com", **fields), sender="ClipStudio <no-reply@exemplo.com>",
                      base_url="https://app.exemplo.com")
    text = message.get_body(("plain",)).get_content()
    html = message.get_body(("html",)).get_content()
    link = f"https://app.exemplo.com{path}{TOKEN}"
    assert link in text and link in html and "?token=" not in text
    assert ("30 minutos" if fields["expires_minutes"] == 30 else "1 dia") in text
    assert message["To"] == "ana@exemplo.com" and message["Auto-Submitted"] == "auto-generated"
    assert message["Message-ID"].endswith("@exemplo.com>") and message["Subject"].isprintable()


def test_notices_have_no_link_and_mask_the_new_address():
    message = compose(MailRequest(kind="email_changed", to="velho@exemplo.com", new_email="novo@exemplo.com"),
                      sender="no-reply@exemplo.com", base_url="https://app.exemplo.com")
    text = message.get_body(("plain",)).get_content()
    assert "n***@exemplo.com" in text and "novo@exemplo.com" not in text and "#token=" not in text
    for kind in ("password_changed", "account_deleted"):
        body = compose(MailRequest(kind=kind, to="a@exemplo.com"), sender="no-reply@exemplo.com",
                       base_url="https://app.exemplo.com").get_body(("plain",)).get_content()
        assert "token" not in body and "Olá!" in body


def test_the_html_part_escapes_everything_it_shows():
    message = compose(MailRequest(kind="reset_password", to="a@exemplo.com", token=TOKEN, expires_minutes=30),
                      sender="no-reply@exemplo.com", base_url='https://app.exemplo.com"><script>alert(1)</script>',
                      brand="Clip<b>")
    html = message.get_body(("html",)).get_content()
    assert "<script>" not in html and "&lt;script&gt;" in html and "Clip&lt;b&gt;" in html


@pytest.mark.parametrize("bad", [
    {"kind": "verify_email", "to": "a@exemplo.com\r\nBcc: x@evil.example", "token": TOKEN, "expires_minutes": 5},
    {"kind": "verify_email", "to": "a@exemplo.com", "token": "short", "expires_minutes": 5},
    {"kind": "verify_email", "to": "a@exemplo.com"},  # a link email without its link
    {"kind": "password_changed", "to": "a@exemplo.com", "token": TOKEN, "expires_minutes": 5},
    {"kind": "email_changed", "to": "a@exemplo.com"},
    {"kind": "newsletter", "to": "a@exemplo.com"},
    {"kind": "password_changed", "to": "a@exemplo.com", "subject": "injected"},
])
def test_requests_that_do_not_fit_their_kind_are_refused(bad):
    with pytest.raises(ValidationError):
        MailRequest(**bad)


class FakeSMTP:
    calls = []
    failure = None

    def __init__(self, host, port, timeout, context=None):
        self.calls.append(("connect", host, port, timeout, context is not None))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def starttls(self, context):
        self.calls.append(("starttls", context is not None))

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, message):
        if self.failure:
            raise self.failure
        self.calls.append(("send", message["To"]))


def test_smtp_uses_tls_logs_in_and_sends():
    FakeSMTP.calls, FakeSMTP.failure = [], None
    message = compose(MailRequest(kind="password_changed", to="a@exemplo.com"), sender="x@exemplo.com",
                      base_url="https://app.exemplo.com")
    deliver(settings(), message, smtp=FakeSMTP, smtp_ssl=FakeSMTP)
    assert FakeSMTP.calls == [("connect", "smtp.resend.com", 465, 20, True), ("login", "resend", "re_fixture_only"),
                              ("send", "a@exemplo.com")]
    FakeSMTP.calls = []
    deliver(settings(smtp_port=587, smtp_security="starttls"), message, smtp=FakeSMTP, smtp_ssl=FakeSMTP)
    assert FakeSMTP.calls[:2] == [("connect", "smtp.resend.com", 587, 20, False), ("starttls", True)]


@pytest.mark.parametrize(("failure", "expected"), [
    (smtplib.SMTPResponseException(451, b"try later"), TransientMailError),
    (smtplib.SMTPResponseException(550, b"no such user"), PermanentMailError),
    (smtplib.SMTPAuthenticationError(535, b"bad key"), PermanentMailError),
    (smtplib.SMTPRecipientsRefused({"a@exemplo.com": (450, b"busy")}), TransientMailError),
    (smtplib.SMTPRecipientsRefused({"a@exemplo.com": (550, b"unknown")}), PermanentMailError),
    (smtplib.SMTPServerDisconnected("gone"), TransientMailError),
    (TimeoutError("slow"), TransientMailError),
    (smtplib.SMTPNotSupportedError("no STARTTLS"), PermanentMailError),
])
def test_failures_are_sorted_into_retry_later_and_give_up(failure, expected):
    FakeSMTP.calls, FakeSMTP.failure = [], failure
    message = compose(MailRequest(kind="password_changed", to="a@exemplo.com"), sender="x@exemplo.com",
                      base_url="https://app.exemplo.com")
    with pytest.raises(expected):
        deliver(settings(), message, smtp=FakeSMTP, smtp_ssl=FakeSMTP)
    FakeSMTP.failure = None


def test_settings_refuse_clear_text_smtp_outside_the_test_server_and_bad_links():
    assert settings(smtp_host="mailpit", smtp_port=1025, smtp_security="none").smtp_security == "none"
    for extra in ({"smtp_security": "none"}, {"public_base_url": "https://app.exemplo.com/"},
                  {"public_base_url": "ftp://app.exemplo.com"}, {"mail_from": "x@exemplo.com\r\nBcc: y@evil.example"}):
        with pytest.raises(ValidationError):
            settings(**extra)


def test_the_task_retries_transient_failures_drops_the_rest_and_logs_no_address(caplog):
    caplog.set_level(logging.INFO, logger="studio.events")
    payload = {"kind": "reset_password", "to": "segredo@exemplo.com", "token": TOKEN, "expires_minutes": 30}
    sent = []
    assert delivery.send_mail(payload, settings(), transport=lambda _s, message: sent.append(message)) == "sent"
    assert sent[0]["To"] == "segredo@exemplo.com"

    def transient(*_args):
        raise TransientMailError("SMTP_451")

    def permanent(*_args):
        raise PermanentMailError("SMTP_550")

    assert delivery.send_mail(payload, settings(), transport=transient) == "retry"
    assert delivery.send_mail(payload, settings(), transport=permanent) == "dropped"
    assert delivery.send_mail({**payload, "to": "não é e-mail"}, settings(), transport=permanent) == "dropped"
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "segredo@exemplo.com" not in logged and TOKEN not in logged and "reset_password" in logged


def test_the_api_queue_validates_before_publishing_and_never_raises():
    from backend.services.mail import MailQueue

    published = []
    queue = MailQueue(SimpleNamespace(), send=lambda name, payload, expires_seconds: published.append(
        (name, payload, expires_seconds)))
    assert queue("reset_password", "a@exemplo.com", token=TOKEN, expires_minutes=30) is True
    assert published == [("studio.mail.send", {"kind": "reset_password", "to": "a@exemplo.com", "token": TOKEN,
                                               "expires_minutes": 30}, 1800)]
    with pytest.raises(ValidationError):
        queue("reset_password", "a@exemplo.com")  # a programming error is not swallowed

    def broker_down(*_args, **_kwargs):
        raise ConnectionError("redis down")

    assert MailQueue(SimpleNamespace(), send=broker_down)("password_changed", "a@exemplo.com") is False


def test_the_mail_role_has_its_own_queue_and_no_database_settings():
    from workers.queue import ROLE_QUEUES, ROLE_TASK_MODULES, TASK_ROUTES

    assert ROLE_QUEUES["mail"] == ("mail",) and ROLE_TASK_MODULES["mail"] == ("workers.tasks.mail_entry",)
    assert TASK_ROUTES["studio.mail*"] == "mail"
    assert not {"database_url", "session_secret", "local_api_token", "s3_secret_access_key"} & set(MailSettings.model_fields)
