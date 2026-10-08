"""Account flows in cloud mode (docs/ACCOUNTS.md): registration with email confirmation, password
reset, changing the password and the email, sessions ended by those changes, CSRF tokens, rate limits
and the CAPTCHA. Emails are captured as the validated requests the API queues for the mail worker."""

import base64
import hashlib
import json
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import select
from test_cloud_mode import ORIGIN, FakeRedis, cloud_settings, seed_plans

from backend.core.deployment import deployment_problems
from backend.core.errors import DomainError
from backend.models import AccountToken, Base, User, utcnow
from backend.services import account_tokens, accounts, captcha, rate_limit
from workers.mail.messages import MailRequest

PASSWORD = "uma senha longa e única"
NEW_PASSWORD = "outra senha bem comprida"


class FakeMail:
    """Captures what would be queued; validates it exactly as the real queue does."""

    def __init__(self):
        self.sent = []

    def __call__(self, kind, to, **fields):
        self.sent.append(MailRequest(kind=kind, to=to, **fields))
        return True

    def tokens(self, kind, to=None):
        return [m.token for m in self.sent if m.kind == kind and (to is None or m.to == to)]


class FakeCaptcha:
    def __init__(self):
        self.calls, self.unavailable = [], False

    def require(self, answer, remote_ip, action):
        self.calls.append((answer, action))
        if self.unavailable:
            raise DomainError(*captcha.UNAVAILABLE)
        if answer != "captcha-ok":
            raise DomainError(*captcha.INVALID)


@pytest.fixture
def site(tmp_path, monkeypatch):
    pytest.importorskip("boto3")
    from backend.api.main import create_app

    for name, value in (("AWS_ACCESS_KEY_ID", "testing"), ("AWS_SECRET_ACCESS_KEY", "testing")):
        monkeypatch.setenv(name, value)
    settings = cloud_settings(tmp_path, registration_mode="open", email_enabled=True,
                              public_base_url="https://testserver", turnstile_site_key="site-key-fixture",
                              turnstile_secret_key="captcha-secret-fixture")
    app = create_app(settings, publisher=lambda job_id: None)
    Base.metadata.create_all(app.state.engine)
    seed_plans(app.state.session_factory)
    redis, mail, verifier = FakeRedis(), FakeMail(), FakeCaptcha()
    app.state.redis_factory = lambda: redis
    app.state.mail, app.state.captcha = mail, verifier
    return app, settings, redis, mail, verifier


def browser(app):
    return TestClient(app, base_url="https://testserver")


def register(app, email="nina@exemplo.com", password=PASSWORD, answer="captcha-ok"):
    client = browser(app)
    response = client.post("/v1/auth/register", headers=ORIGIN,
                           json={"email": email, "password": password, "captcha": answer, "accept_terms": True})
    if response.status_code == 201:
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client, response


def login(app, email, password=PASSWORD):
    client = browser(app)
    response = client.post("/v1/auth/login", headers=ORIGIN, json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client


def verified_account(app, email):
    with app.state.session_factory.begin() as session:
        return accounts.create_account(session, email, PASSWORD, plan="free", verified=True).id


def user_row(app, email):
    with app.state.session_factory() as session:
        return session.scalar(select(User).where(User.email == email))


def expire_tokens(app, user_id):
    with app.state.session_factory.begin() as session:
        for row in session.query(AccountToken).filter(AccountToken.user_id == user_id):
            row.expires_at = utcnow() - timedelta(seconds=1)


# --- Registration and email confirmation ------------------------------------------------------------

def test_registration_sends_a_confirmation_link_and_blocks_work_until_confirmed(site):
    app, _, _, mail, verifier = site
    client, response = register(app, email="  Nina@Exemplo.COM ")
    assert response.status_code == 201 and response.json()["email_verified"] is False
    assert response.json()["verification_email"] == "sent" and verifier.calls == [("captcha-ok", "register")]
    [token] = mail.tokens("verify_email", "nina@exemplo.com")
    assert mail.sent[0].expires_minutes == 24 * 60
    me = client.get("/v1/auth/me").json()
    assert (me["email"], me["email_verified"]) == ("nina@exemplo.com", False)
    assert client.get("/v1/projects").status_code == 200  # reading is allowed
    blocked = client.post("/v1/projects", json={"title": "Antes de confirmar"}, headers=ORIGIN)
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (403, "EMAIL_NOT_VERIFIED")
    with app.state.session_factory() as session:
        stored = session.query(AccountToken).one()
        assert stored.token_hash != token and token not in stored.token_hash and len(stored.token_hash) == 64
    confirmed = browser(app).post("/v1/auth/email/verify", json={"token": token}, headers=ORIGIN)
    assert confirmed.status_code == 200 and confirmed.json() == {"verified": True}
    assert client.get("/v1/auth/me").json()["email_verified"] is True
    assert client.post("/v1/projects", json={"title": "Depois de confirmar"}, headers=ORIGIN).status_code == 201


def test_a_confirmation_link_works_once_until_it_expires_and_only_for_its_purpose(site):
    app, _, _, mail, _ = site
    client, _ = register(app, email="otto@exemplo.com")
    [token] = mail.tokens("verify_email")
    anonymous = browser(app)
    for wrong in ("", "curto", "x" * 43, token[:-1] + ("A" if token[-1] != "A" else "B")):
        answer = anonymous.post("/v1/auth/email/verify", json={"token": wrong}, headers=ORIGIN)
        assert answer.json()["error"]["code"] in {"TOKEN_INVALID", "VALIDATION_ERROR"}
    # A confirmation link is not a password reset link.
    reset = anonymous.post("/v1/auth/password/reset", json={"token": token, "password": NEW_PASSWORD}, headers=ORIGIN)
    assert reset.json()["error"]["code"] == "TOKEN_INVALID"
    assert anonymous.post("/v1/auth/email/verify", json={"token": token}, headers=ORIGIN).status_code == 200
    again = anonymous.post("/v1/auth/email/verify", json={"token": token}, headers=ORIGIN)
    assert (again.status_code, again.json()["error"]["code"]) == (400, "TOKEN_INVALID")
    # Expired links fail with the same answer.
    _, _ = register(app, email="pia@exemplo.com")
    [late] = mail.tokens("verify_email", "pia@exemplo.com")
    expire_tokens(app, user_row(app, "pia@exemplo.com").id)
    expired = anonymous.post("/v1/auth/email/verify", json={"token": late}, headers=ORIGIN)
    assert expired.json() == again.json()


def test_resending_replaces_the_link_and_is_limited(site):
    app, _, redis, mail, _ = site
    client, _ = register(app, email="rui@exemplo.com")
    [first] = mail.tokens("verify_email")
    resent = client.post("/v1/auth/email/resend", headers=ORIGIN)
    assert resent.status_code == 202 and resent.json() == {"verified": False, "queued": True}
    second = mail.tokens("verify_email")[-1]
    assert second != first
    anonymous = browser(app)
    assert anonymous.post("/v1/auth/email/verify", json={"token": first}, headers=ORIGIN).json()["error"]["code"] == "TOKEN_INVALID"
    for _ in range(2):
        assert client.post("/v1/auth/email/resend", headers=ORIGIN).status_code == 202
    limited = client.post("/v1/auth/email/resend", headers=ORIGIN)
    assert (limited.status_code, limited.json()["error"]["code"]) == (429, "RATE_LIMITED")
    newest = mail.tokens("verify_email")[-1]
    assert anonymous.post("/v1/auth/email/verify", json={"token": newest}, headers=ORIGIN).status_code == 200
    redis.values.clear()
    done = client.post("/v1/auth/email/resend", headers=ORIGIN).json()
    assert done == {"verified": True, "queued": False}


def test_registration_needs_the_captcha_and_is_limited_per_address(site):
    app, _, redis, mail, verifier = site
    _, missing = register(app, email="sem@exemplo.com", answer=None)
    assert (missing.status_code, missing.json()["error"]["code"]) == (400, "CAPTCHA_INVALID")
    verifier.unavailable = True
    _, down = register(app, email="sem@exemplo.com")
    assert (down.status_code, down.json()["error"]["code"]) == (503, "CAPTCHA_UNAVAILABLE")
    verifier.unavailable = False
    assert user_row(app, "sem@exemplo.com") is None and mail.sent == []
    redis.values.clear()
    for index in range(5):
        register(app, email=f"lote{index}@exemplo.com")
    _, limited = register(app, email="lote9@exemplo.com")
    assert (limited.status_code, limited.json()["error"]["code"]) == (429, "RATE_LIMITED")


# --- Forgot / reset password ------------------------------------------------------------------------

def test_forgot_password_answers_alike_and_mails_only_existing_enabled_accounts(site):
    app, _, redis, mail, _ = site
    verified_account(app, "ana@exemplo.com")
    disabled = verified_account(app, "bel@exemplo.com")
    with app.state.session_factory.begin() as session:
        session.get(User, disabled).disabled = True
    anonymous = browser(app)
    answers = []
    for email in ("ana@exemplo.com", "  ANA@exemplo.com ", "ninguem@exemplo.com", "bel@exemplo.com"):
        response = anonymous.post("/v1/auth/password/forgot", json={"email": email, "captcha": "captcha-ok"},
                                  headers=ORIGIN)
        answers.append((response.status_code, response.json()))
        redis.values.clear()
    assert all(answer == answers[0] for answer in answers) and answers[0][0] == 202
    assert [m.to for m in mail.sent if m.kind == "reset_password"] == ["ana@exemplo.com", "ana@exemplo.com"]
    assert mail.sent[-1].expires_minutes == 30
    # Issuing a new link cancels the previous one.
    first, second = mail.tokens("reset_password")
    assert anonymous.post("/v1/auth/password/reset", json={"token": first, "password": NEW_PASSWORD},
                          headers=ORIGIN).json()["error"]["code"] == "TOKEN_INVALID"
    assert anonymous.post("/v1/auth/password/reset", json={"token": second, "password": NEW_PASSWORD},
                          headers=ORIGIN).status_code == 200


def test_forgot_password_needs_the_captcha_and_is_limited_per_email_and_address(site):
    app, _, redis, mail, _ = site
    verified_account(app, "caio@exemplo.com")
    anonymous = browser(app)
    no_captcha = anonymous.post("/v1/auth/password/forgot", json={"email": "caio@exemplo.com"}, headers=ORIGIN)
    assert no_captcha.json()["error"]["code"] == "CAPTCHA_INVALID" and mail.sent == []
    codes = [anonymous.post("/v1/auth/password/forgot", json={"email": "caio@exemplo.com", "captcha": "captcha-ok"},
                            headers=ORIGIN).status_code for _ in range(4)]
    assert codes == [202, 202, 202, 429] and len(mail.tokens("reset_password")) == 3
    redis.values.clear()
    statuses = [anonymous.post("/v1/auth/password/forgot", json={"email": f"x{i}@exemplo.com", "captcha": "captcha-ok"},
                               headers=ORIGIN).status_code for i in range(11)]
    assert statuses[:10] == [202] * 10 and statuses[10] == 429  # per network address
    invalid = anonymous.post("/v1/auth/password/forgot", json={"email": "sem-arroba", "captcha": "captcha-ok"},
                             headers=ORIGIN)
    assert invalid.status_code in {422, 429}


def test_a_reset_link_sets_the_password_once_and_ends_every_session(site):
    app, _, redis, mail, _ = site
    verified_account(app, "dani@exemplo.com")
    phone, laptop = login(app, "dani@exemplo.com"), login(app, "dani@exemplo.com")
    assert phone.get("/v1/projects").status_code == 200
    redis.values["studio:auth:failures:" + hashlib.sha256(b"dani@exemplo.com").hexdigest()[:40]] = 4
    anonymous = browser(app)
    anonymous.post("/v1/auth/password/forgot", json={"email": "dani@exemplo.com", "captcha": "captcha-ok"}, headers=ORIGIN)
    [token] = mail.tokens("reset_password")
    weak = anonymous.post("/v1/auth/password/reset", json={"token": token, "password": "curta"}, headers=ORIGIN)
    assert weak.json()["error"]["code"] == "PASSWORD_WEAK"  # the link still works after a weak attempt
    done = anonymous.post("/v1/auth/password/reset", json={"token": token, "password": NEW_PASSWORD}, headers=ORIGIN)
    assert done.status_code == 200 and done.json() == {"reset": True}
    assert anonymous.post("/v1/auth/password/reset", json={"token": token, "password": "mais uma senha comprida"},
                          headers=ORIGIN).json()["error"]["code"] == "TOKEN_INVALID"
    for old_session in (phone, laptop):
        assert old_session.get("/v1/projects").json()["error"]["code"] == "AUTH_REQUIRED"
    old = browser(app).post("/v1/auth/login", json={"email": "dani@exemplo.com", "password": PASSWORD}, headers=ORIGIN)
    assert old.json()["error"]["code"] == "AUTH_INVALID"
    assert login(app, "dani@exemplo.com", NEW_PASSWORD).get("/v1/projects").status_code == 200
    assert [m.kind for m in mail.sent].count("password_changed") == 1


def test_expired_reset_links_and_links_of_disabled_accounts_fail_alike(site):
    app, _, redis, mail, _ = site
    first = verified_account(app, "eli@exemplo.com")
    verified_account(app, "fred@exemplo.com")
    anonymous = browser(app)
    for email in ("eli@exemplo.com", "fred@exemplo.com"):
        anonymous.post("/v1/auth/password/forgot", json={"email": email, "captcha": "captcha-ok"}, headers=ORIGIN)
        redis.values.clear()
    eli, fred = mail.tokens("reset_password", "eli@exemplo.com")[0], mail.tokens("reset_password", "fred@exemplo.com")[0]
    expire_tokens(app, first)
    expired = anonymous.post("/v1/auth/password/reset", json={"token": eli, "password": NEW_PASSWORD}, headers=ORIGIN)
    with app.state.session_factory.begin() as session:
        session.get(User, user_row(app, "fred@exemplo.com").id).disabled = True
    disabled = anonymous.post("/v1/auth/password/reset", json={"token": fred, "password": NEW_PASSWORD}, headers=ORIGIN)
    assert expired.json() == disabled.json() and expired.status_code == disabled.status_code == 400


def test_a_link_only_ever_changes_the_account_it_was_sent_to(site):
    app, _, _, mail, _ = site
    verified_account(app, "gabi@exemplo.com")
    verified_account(app, "hugo@exemplo.com")
    gabi = login(app, "gabi@exemplo.com")
    browser(app).post("/v1/auth/password/forgot", json={"email": "hugo@exemplo.com", "captcha": "captcha-ok"}, headers=ORIGIN)
    [hugos] = mail.tokens("reset_password")
    # Gabi uses Hugo's link from her own signed-in browser: Hugo's password changes, never hers.
    assert gabi.post("/v1/auth/password/reset", json={"token": hugos, "password": NEW_PASSWORD}, headers=ORIGIN).status_code == 200
    assert login(app, "hugo@exemplo.com", NEW_PASSWORD) and login(app, "gabi@exemplo.com", PASSWORD)
    assert gabi.get("/v1/projects").status_code == 401  # the browser that used the link signs in again
    assert login(app, "gabi@exemplo.com").get("/v1/projects").status_code == 200


# --- Changing the password and the email while signed in ------------------------------------------

def test_changing_the_password_keeps_this_session_and_ends_the_others(site):
    app, _, _, mail, _ = site
    verified_account(app, "ines@exemplo.com")
    here, elsewhere = login(app, "ines@exemplo.com"), login(app, "ines@exemplo.com")
    wrong = here.post("/v1/account/password", json={"current_password": "não é esta senha", "new_password": NEW_PASSWORD},
                      headers=ORIGIN)
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (403, "PASSWORD_INCORRECT")
    same = here.post("/v1/account/password", json={"current_password": PASSWORD, "new_password": PASSWORD}, headers=ORIGIN)
    assert same.json()["error"]["code"] == "PASSWORD_UNCHANGED"
    changed = here.post("/v1/account/password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
                        headers=ORIGIN)
    assert changed.status_code == 200 and changed.json()["changed"] is True
    here.headers["X-CSRF-Token"] = changed.json()["csrf_token"]
    assert here.post("/v1/projects", json={"title": "Continua aqui"}, headers=ORIGIN).status_code == 201
    assert elsewhere.get("/v1/projects").status_code == 401
    assert [m.kind for m in mail.sent] == ["password_changed"]


def test_changing_the_email_confirms_the_new_address_first_and_ends_sessions(site):
    app, _, redis, mail, _ = site
    verified_account(app, "joao@exemplo.com")
    verified_account(app, "ocupado@exemplo.com")
    client = login(app, "joao@exemplo.com")
    wrong = client.post("/v1/account/email", json={"current_password": "senha errada aqui", "new_email": "novo@exemplo.com"},
                        headers=ORIGIN)
    assert wrong.json()["error"]["code"] == "PASSWORD_INCORRECT"
    taken = client.post("/v1/account/email", json={"current_password": PASSWORD, "new_email": "Ocupado@Exemplo.com"},
                        headers=ORIGIN)
    free = client.post("/v1/account/email", json={"current_password": PASSWORD, "new_email": " Novo@Exemplo.com"},
                       headers=ORIGIN)
    assert taken.status_code == free.status_code == 202 and taken.json() == free.json()
    assert [(m.kind, m.to) for m in mail.sent] == [("change_email", "novo@exemplo.com")]
    assert client.get("/v1/auth/me").json()["email"] == "joao@exemplo.com"  # nothing changes before confirmation
    [token] = mail.tokens("change_email")
    confirmed = browser(app).post("/v1/auth/email/confirm-change", json={"token": token}, headers=ORIGIN)
    assert confirmed.status_code == 200 and confirmed.json() == {"changed": True}
    assert client.get("/v1/projects").status_code == 401
    notice = mail.sent[-1]
    assert (notice.kind, notice.to, notice.new_email) == ("email_changed", "joao@exemplo.com", "novo@exemplo.com")
    assert login(app, "novo@exemplo.com").get("/v1/auth/me").json()["email_verified"] is True
    assert browser(app).post("/v1/auth/email/confirm-change", json={"token": token},
                             headers=ORIGIN).json()["error"]["code"] == "TOKEN_INVALID"


def test_a_new_address_taken_before_confirmation_is_refused(site):
    app, _, _, mail, _ = site
    verified_account(app, "lia@exemplo.com")
    client = login(app, "lia@exemplo.com")
    client.post("/v1/account/email", json={"current_password": PASSWORD, "new_email": "disputado@exemplo.com"}, headers=ORIGIN)
    [token] = mail.tokens("change_email")
    verified_account(app, "disputado@exemplo.com")
    refused = browser(app).post("/v1/auth/email/confirm-change", json={"token": token}, headers=ORIGIN)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "EMAIL_TAKEN")
    assert client.get("/v1/auth/me").json()["email"] == "lia@exemplo.com"


def test_an_unconfirmed_account_may_still_manage_itself(site):
    app, _, _, mail, _ = site
    client, _ = register(app, email="mel@exemplo.com")
    changed = client.post("/v1/account/password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
                          headers=ORIGIN)
    assert changed.status_code == 200
    client.headers["X-CSRF-Token"] = changed.json()["csrf_token"]
    fixed = client.post("/v1/account/email", json={"current_password": NEW_PASSWORD, "new_email": "mel2@exemplo.com"},
                        headers=ORIGIN)
    assert fixed.status_code == 202
    assert client.delete("/v1/auth/session", headers=ORIGIN).status_code == 204


# --- CSRF, origin and sessions ---------------------------------------------------------------------

def test_cloud_writes_need_the_session_csrf_token(site):
    app, _, _, _, _ = site
    verified_account(app, "nico@exemplo.com")
    client = login(app, "nico@exemplo.com")
    token = client.headers.pop("X-CSRF-Token")
    missing = client.post("/v1/projects", json={"title": "Sem token"}, headers=ORIGIN)
    forged = client.post("/v1/projects", json={"title": "Token falso"}, headers={**ORIGIN, "X-CSRF-Token": "x" * 43})
    assert missing.json()["error"]["code"] == forged.json()["error"]["code"] == "CSRF_INVALID"
    assert missing.status_code == 403
    assert client.get("/v1/auth/csrf").json() == {"csrf_token": token}
    assert client.get("/v1/auth/me").json()["csrf_token"] == token
    ok = client.post("/v1/projects", json={"title": "Com token"}, headers={**ORIGIN, "X-CSRF-Token": token})
    assert ok.status_code == 201
    other = login(app, "nico@exemplo.com")  # each session has its own token
    assert other.headers["X-CSRF-Token"] != token


def test_cloud_form_posts_need_an_allowed_origin(site):
    app, _, _, _, _ = site
    verified_account(app, "olga@exemplo.com")
    client = browser(app)
    for headers in ({}, {"Origin": "https://evil.example"}):
        response = client.post("/v1/auth/login", json={"email": "olga@exemplo.com", "password": PASSWORD}, headers=headers)
        assert response.status_code == 403 and response.json()["error"]["code"] in {"CSRF_ORIGIN_REQUIRED", "ORIGIN_DENIED"}


def test_sessions_issued_before_epochs_existed_keep_working(site):
    app, settings, _, _, _ = site
    identifier = verified_account(app, "paulo@exemplo.com")
    # A cookie as the previous version wrote it: only the account id, no epoch and no CSRF token.
    data = base64.b64encode(json.dumps({"user_id": str(identifier)}).encode())
    cookie = TimestampSigner(settings.session_secret.get_secret_value()).sign(data).decode()
    client = browser(app)
    client.cookies.set("studio_session", cookie)
    assert client.get("/v1/projects").status_code == 200
    assert client.post("/v1/projects", json={"title": "x"}, headers=ORIGIN).json()["error"]["code"] == "CSRF_INVALID"
    client.headers["X-CSRF-Token"] = client.get("/v1/auth/csrf").json()["csrf_token"]
    assert client.post("/v1/projects", json={"title": "Sessão antiga"}, headers=ORIGIN).status_code == 201


def test_login_is_also_limited_per_network_address(site):
    app, _, _, _, _ = site
    client = browser(app)
    codes = [client.post("/v1/auth/login", json={"email": f"p{i}@exemplo.com", "password": "senha errada aqui"},
                         headers=ORIGIN).status_code for i in range(31)]
    assert codes[:30] == [401] * 30 and codes[30] == 429


def test_api_answers_carry_security_headers(site):
    app, _, _, _, _ = site
    response = browser(app).get("/v1/auth/config")
    for name, value in (("x-content-type-options", "nosniff"), ("x-frame-options", "DENY"),
                        ("referrer-policy", "no-referrer"), ("cache-control", "no-store")):
        assert response.headers[name] == value
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["strict-transport-security"].startswith("max-age=31536000")
    assert response.json()["captcha"] == {"provider": "turnstile", "site_key": "site-key-fixture"}


# --- Settings, CAPTCHA and limits ------------------------------------------------------------------

def test_cloud_refuses_account_flows_without_mail_links_or_captcha(tmp_path):
    base = dict(registration_mode="open")
    assert "CLOUD_REQUIRES_EMAIL" in deployment_problems(cloud_settings(tmp_path, **base))
    insecure = cloud_settings(tmp_path, email_enabled=True, public_base_url="http://example.com",
                              turnstile_site_key="k", turnstile_secret_key="s")
    assert deployment_problems(insecure) == ["CLOUD_REQUIRES_PUBLIC_BASE_URL"]
    no_captcha = cloud_settings(tmp_path, email_enabled=True, public_base_url="https://example.com")
    assert deployment_problems(no_captcha) == ["CLOUD_REQUIRES_CAPTCHA"]
    with pytest.raises(ValueError):
        cloud_settings(tmp_path, public_base_url="https://example.com/")


class Answer:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, _limit):
        return json.dumps(self.body).encode()


def test_turnstile_checks_success_host_and_action_and_fails_closed(tmp_path):
    settings = cloud_settings(tmp_path, turnstile_site_key="k", turnstile_secret_key="real-secret-value")
    sent = []

    def opener(answer):
        def call(request, timeout):
            sent.append((request.full_url, request.data, timeout))
            return Answer(answer)
        return call

    captcha.TurnstileVerifier(settings, opener=opener({"success": True, "hostname": "testserver", "action": "register"})).require(
        "answer", "203.0.113.9", "register")
    assert sent[0][0] == captcha.VERIFY_URL and b"remoteip=203.0.113.9" in sent[0][1] and sent[0][2] == 5
    for answer in ({"success": False}, {"success": True, "hostname": "evil.example"},
                   {"success": True, "hostname": "testserver", "action": "other"},
                   {"success": True, "hostname": "example.com"}):
        with pytest.raises(DomainError, match="CAPTCHA_INVALID"):
            captcha.TurnstileVerifier(settings, opener=opener(answer)).require("answer", "203.0.113.9", "register")
    for answer in (None, "", "x" * 3000):
        with pytest.raises(DomainError, match="CAPTCHA_INVALID"):
            captcha.TurnstileVerifier(settings, opener=opener({"success": True})).require(answer, "1.1.1.1", "register")

    def offline(*_args, **_kwargs):
        raise OSError("down")

    with pytest.raises(DomainError, match="CAPTCHA_UNAVAILABLE"):
        captcha.TurnstileVerifier(settings, opener=offline).require("answer", "1.1.1.1", "register")
    testing = cloud_settings(tmp_path, turnstile_site_key="k", turnstile_secret_key="1x0000000000000000000000000000000AA")
    captcha.TurnstileVerifier(testing, opener=opener({"success": True, "hostname": "example.com"})).require("a", "x", "register")
    off = cloud_settings(tmp_path)
    captcha.TurnstileVerifier(off, opener=offline).require(None, "x", "register")  # not configured: no check


def test_rate_limits_use_fixed_windows_and_trust_the_proxy_address_only_when_told(tmp_path):
    settings = cloud_settings(tmp_path)
    redis = FakeRedis()
    for _ in range(3):
        rate_limit.hit(redis, settings, "forgot_email", "a@exemplo.com")
    with pytest.raises(DomainError, match="RATE_LIMITED"):
        rate_limit.hit(redis, settings, "forgot_email", "a@exemplo.com")
    assert all("a@exemplo.com" not in key for key in redis.values)
    redis.fail = True
    with pytest.raises(DomainError, match="AUTH_UNAVAILABLE"):
        rate_limit.hit(redis, settings, "forgot_email", "b@exemplo.com")
    rate_limit.hit(redis, settings, "upload_account", "u", strict=False)  # fails open
    local = cloud_settings(tmp_path, deployment_mode="local", storage_backend="local", cookie_secure=False)
    for _ in range(10):
        rate_limit.hit(redis, local, "forgot_email", "a@exemplo.com")  # a single operator: no limits
    request = SimpleNamespace(headers={"x-studio-client-ip": "198.51.100.7"}, client=SimpleNamespace(host="172.18.0.5"))
    assert rate_limit.client_ip(request, settings) == "172.18.0.5"
    trusted = cloud_settings(tmp_path, trust_proxy_client_ip=True)
    assert rate_limit.client_ip(request, trusted) == "198.51.100.7"
    request.headers["x-studio-client-ip"] = "não é um endereço"
    assert rate_limit.client_ip(request, trusted) == "172.18.0.5"


def test_tokens_are_bound_to_epoch_purpose_and_lifetime(site):
    app, settings, _, _, _ = site
    identifier = verified_account(app, "rafa@exemplo.com")
    with app.state.session_factory.begin() as session:
        user = session.get(User, identifier)
        token = account_tokens.issue(session, settings, user, "reset_password")
        row = session.query(AccountToken).one()
        assert row.expires_at - row.created_at == timedelta(minutes=30) and row.session_epoch == 0
        user.session_epoch += 1  # e.g. the password changed meanwhile
    with app.state.session_factory.begin() as session, pytest.raises(DomainError, match="TOKEN_INVALID"):
        account_tokens.consume(session, settings, "reset_password", token)
    assert UUID(str(identifier))
