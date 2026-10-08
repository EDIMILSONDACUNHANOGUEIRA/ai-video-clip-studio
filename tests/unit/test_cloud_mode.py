"""Cloud mode (docs/CLOUD_MODE.md): deployment checks, accounts and isolation, quotas and usage,
logs without secrets, health probes, cancellation and per-owner storage keys."""

import json
import logging
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.core.deployment import DeploymentError, deployment_problems
from backend.core.errors import DomainError
from backend.core.observability import JsonFormatter, Redactor, bind, clear
from backend.core.settings import Settings
from backend.models import (
    Base,
    Plan,
    ProcessingJob,
    Project,
    UsageRecord,
    User,
    UserQuota,
    Video,
    utcnow,
)
from backend.services import accounts, quotas
from storage.keys import object_key, split_owner

ORIGIN = {"Origin": "https://testserver"}
GIB = 1024**3


class FakeRedis:
    def __init__(self):
        self.values, self.fail = {}, False

    def _check(self):
        if self.fail:
            raise ConnectionError("down")

    def get(self, key):
        self._check()
        return self.values.get(key)

    def incr(self, key):
        self._check()
        self.values[key] = int(self.values.get(key, 0)) + 1
        return self.values[key]

    def set(self, key, value, ex=None, nx=False):
        self._check()
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def expire(self, *_):
        return True

    def delete(self, key):
        self.values.pop(key, None)

    def close(self):
        pass


def cloud_settings(tmp_path, **extra):
    values = dict(
        database_url=f"sqlite:///{tmp_path / 'cloud.db'}", redis_url="redis://127.0.0.1:6379/15",
        local_api_token="fixture-only-token-with-no-production-use",
        session_secret="fixture-only-secret-with-no-production-use", storage_root=tmp_path / "work",
        allowed_hosts=["testserver"], allowed_origins=["https://testserver"], dispatcher_enabled=False,
        test_mode=True, max_upload_bytes=4096, _env_file=None, deployment_mode="cloud", storage_backend="s3",
        s3_bucket="studio-test", s3_region="us-east-1", cookie_secure=True)
    values.update(extra)
    return Settings(**values)


def seed_plans(sessions):
    with sessions.begin() as session:
        session.add(Plan(id="local", title="Local (sem limites)", period_days=30))
        session.add(Plan(id="free", title="Gratuito", storage_bytes=5 * GIB, cpu_render_seconds=3600,
                         gpu_seconds=600, generative_jobs=3, period_days=30))


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    pytest.importorskip("boto3")  # cloud mode needs the S3 provider (installed in the test image)
    from backend.api.main import create_app

    for name, value in (("AWS_ACCESS_KEY_ID", "testing"), ("AWS_SECRET_ACCESS_KEY", "testing")):
        monkeypatch.setenv(name, value)
    settings = cloud_settings(tmp_path)
    app = create_app(settings, publisher=lambda job_id: None)
    Base.metadata.create_all(app.state.engine)
    seed_plans(app.state.session_factory)
    redis = FakeRedis()
    app.state.redis_factory = lambda: redis
    return app, settings, redis


def account(app, email, password="uma senha longa e única", role="user", verified=True):
    """An existing account; confirmed unless the test is about confirmation (test_account_flows)."""
    with app.state.session_factory.begin() as session:
        return accounts.create_account(session, email, password, role=role, plan="free", verified=verified).id


def signed_in(app, email, password="uma senha longa e única"):
    client = TestClient(app, base_url="https://testserver")
    response = client.post("/v1/auth/login", json={"email": email, "password": password}, headers=ORIGIN)
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]  # what the web client sends
    return client


# --- Deployment -----------------------------------------------------------------------------------

def test_cloud_mode_lists_every_unsafe_setting_and_the_api_refuses_to_start(tmp_path):
    local = cloud_settings(tmp_path, deployment_mode="local", storage_backend="local", cookie_secure=False)
    assert deployment_problems(local) == []
    unsafe = cloud_settings(tmp_path, storage_backend="local", cookie_secure=False, allowed_hosts=["localhost"],
                            allowed_origins=["http://localhost:3000"], storage_key_layout="flat")
    assert deployment_problems(unsafe) == ["CLOUD_REQUIRES_OBJECT_STORAGE", "CLOUD_REQUIRES_SECURE_COOKIES",
                                           "CLOUD_REQUIRES_HTTPS_ORIGINS", "CLOUD_REQUIRES_PUBLIC_HOSTS",
                                           "CLOUD_REQUIRES_USER_STORAGE_KEYS"]
    from backend.api.main import create_app

    with pytest.raises(DeploymentError) as refused:
        create_app(unsafe, publisher=lambda job_id: None)
    assert "CLOUD_REQUIRES_OBJECT_STORAGE" in str(refused.value)
    assert deployment_problems(cloud_settings(tmp_path)) == []
    assert cloud_settings(tmp_path).effective_log_format == "json" and local.effective_log_format == "text"
    assert cloud_settings(tmp_path).key_layout == "user" and local.key_layout == "flat"


# --- Accounts -------------------------------------------------------------------------------------

def test_passwords_are_salted_scrypt_hashes_and_policy_is_checked():
    first, second = accounts.hash_password("uma senha longa e única"), accounts.hash_password("uma senha longa e única")
    assert first != second and first.startswith("scrypt$32768$8$1$") and "uma senha" not in first
    assert accounts.verify_password("uma senha longa e única", first)
    assert not accounts.verify_password("outra senha qualquer", first)
    for broken in ("", "scrypt$1$2", "md5$x$y$z$a$b", "scrypt$999999999$8$1$AAAA$AAAA", None):
        assert not accounts.verify_password("uma senha longa e única", broken)
    for weak in ("curta", "aaaaaaaaaaaaaaaa", " " * 20):
        with pytest.raises(DomainError, match="PASSWORD_WEAK"):
            accounts.check_password(weak)
    assert accounts.normalize_email("  Pessoa@Exemplo.COM ") == "pessoa@exemplo.com"
    for invalid in ("sem-arroba", "a@b", "a b@exemplo.com", "x" * 70 + "@exemplo.com"):
        with pytest.raises(DomainError, match="EMAIL_INVALID"):
            accounts.normalize_email(invalid)


def test_accounts_have_unique_emails_a_plan_and_no_plain_password(cloud):
    app, _, _ = cloud
    identifier = account(app, "Ana@Exemplo.com")
    with app.state.session_factory() as session:
        user = session.get(User, identifier)
        assert (user.email, user.role, user.disabled) == ("ana@exemplo.com", "user", False)
        assert user.password_hash.startswith("scrypt$") and session.get(UserQuota, identifier).plan_id == "free"
    with pytest.raises(DomainError, match="EMAIL_TAKEN"):
        account(app, "ana@exemplo.com")


def test_login_counts_failures_and_answers_alike_for_unknown_wrong_and_disabled(cloud):
    app, settings, redis = cloud
    account(app, "bia@exemplo.com")
    client = TestClient(app, base_url="https://testserver")
    answers = [client.post("/v1/auth/login", json={"email": email, "password": password}, headers=ORIGIN).json()
               for email, password in (("ninguem@exemplo.com", "qualquer coisa aqui"), ("bia@exemplo.com", "senha errada demais"))]
    assert answers[0] == answers[1] and answers[0]["error"]["code"] == "AUTH_INVALID"
    for _ in range(settings.login_max_attempts):
        client.post("/v1/auth/login", json={"email": "bia@exemplo.com", "password": "senha errada demais"}, headers=ORIGIN)
    limited = client.post("/v1/auth/login", json={"email": "bia@exemplo.com", "password": "uma senha longa e única"}, headers=ORIGIN)
    assert (limited.status_code, limited.json()["error"]["code"]) == (429, "LOGIN_RATE_LIMITED")
    redis.values.clear()
    assert client.post("/v1/auth/login", json={"email": "bia@exemplo.com", "password": "uma senha longa e única"},
                       headers=ORIGIN).status_code == 200
    redis.fail = True
    unavailable = client.post("/v1/auth/login", json={"email": "bia@exemplo.com", "password": "x" * 12}, headers=ORIGIN)
    assert (unavailable.status_code, unavailable.json()["error"]["code"]) == (503, "AUTH_UNAVAILABLE")


def test_cloud_login_replaces_the_operator_token(cloud):
    app, settings, _ = cloud
    account(app, "caio@exemplo.com")
    anonymous = TestClient(app, base_url="https://testserver")
    assert anonymous.get("/v1/auth/config").json() == {
        "deployment_mode": "cloud", "login": "password", "registration": False, "password_reset": False,
        "email_verification": False, "captcha": None, "terms_version": "2026-10-08"}
    token = settings.local_api_token.get_secret_value()
    assert anonymous.post("/v1/auth/session", json={"token": token}, headers=ORIGIN).json()["error"]["code"] == "TOKEN_LOGIN_DISABLED"
    assert anonymous.get("/v1/projects", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    forged = TestClient(app, base_url="https://testserver")
    forged.cookies.set("studio_session", "not-a-signed-session")
    assert forged.get("/v1/projects").status_code == 401
    client = signed_in(app, "caio@exemplo.com")
    me = client.get("/v1/auth/me").json()
    assert (me["email"], me["role"], me["deployment_mode"]) == ("caio@exemplo.com", "user", "cloud")
    with app.state.session_factory() as session:
        assert session.get(User, settings.local_user_id) is None  # no passwordless operator in cloud
    assert client.delete("/v1/auth/session", headers=ORIGIN).status_code == 204
    assert client.get("/v1/projects").status_code == 401


def test_registration_is_closed_unless_configured(cloud, tmp_path):
    app, _, _ = cloud
    anonymous = TestClient(app, base_url="https://testserver")
    closed = anonymous.post("/v1/auth/register", json={"email": "novo@exemplo.com", "password": "uma senha longa e única"}, headers=ORIGIN)
    assert (closed.status_code, closed.json()["error"]["code"]) == (403, "REGISTRATION_CLOSED")
    from backend.api.main import create_app

    # Open registration needs the mail worker and the CAPTCHA (docs/ACCOUNTS.md, test_account_flows).
    open_app = create_app(cloud_settings(tmp_path / "open", registration_mode="open", email_enabled=True,
                                         public_base_url="https://testserver", turnstile_site_key="site-key",
                                         turnstile_secret_key="fixture-captcha-secret"),
                          publisher=lambda job_id: None)
    Base.metadata.create_all(open_app.state.engine)
    seed_plans(open_app.state.session_factory)
    open_app.state.redis_factory = FakeRedis
    open_app.state.mail = lambda *_args, **_kwargs: True
    open_app.state.captcha = SimpleNamespace(require=lambda *_args: None)
    client = TestClient(open_app, base_url="https://testserver")
    assert client.get("/v1/auth/config").json()["registration"] is True
    created = client.post("/v1/auth/register", json={"email": "novo@exemplo.com", "password": "uma senha longa e única",
                                                     "accept_terms": True}, headers=ORIGIN)
    assert created.status_code == 201 and client.get("/v1/auth/me").json()["email"] == "novo@exemplo.com"
    weak = client.post("/v1/auth/register", json={"email": "outro@exemplo.com", "password": "curta", "accept_terms": True},
                       headers=ORIGIN)
    assert weak.json()["error"]["code"] == "PASSWORD_WEAK"


def test_accounts_never_reach_each_others_projects_jobs_or_storage(cloud, mp4_header):
    app, _, _ = cloud
    account(app, "dora@exemplo.com")
    account(app, "edu@exemplo.com")
    dora, edu = signed_in(app, "dora@exemplo.com"), signed_in(app, "edu@exemplo.com")
    project = dora.post("/v1/projects", json={"title": "Projeto da Dora"}, headers=ORIGIN).json()["id"]
    assert [p["id"] for p in dora.get("/v1/projects").json()] == [project]
    assert edu.get("/v1/projects").json() == []
    for path in (f"/v1/projects/{project}", f"/v1/projects/{project}/videos", f"/v1/projects/{project}/jobs",
                 f"/v1/projects/{project}/clips", f"/v1/projects/{project}/music-assets"):
        assert edu.get(path).status_code == 404, path
    upload = edu.post(f"/v1/projects/{project}/videos", headers=ORIGIN, data={"authorized": "true"},
                      files={"file": ("clip.mp4", mp4_header, "video/mp4")})
    assert upload.status_code == 404
    presign = edu.post("/v1/uploads/presign", headers=ORIGIN, json={"project_id": project, "filename": "a.mp4",
                                                                   "content_type": "video/mp4", "size": 10, "authorized": True})
    assert presign.status_code == 404
    assert edu.post(f"/v1/projects/{project}/deletion-preview", json={}, headers=ORIGIN).status_code == 404
    assert edu.get("/v1/storage/usage").json()["projects"] == []


def test_a_disabled_account_loses_its_session(cloud):
    app, _, _ = cloud
    identifier = account(app, "fabi@exemplo.com")
    client = signed_in(app, "fabi@exemplo.com")
    assert client.get("/v1/projects").status_code == 200
    with app.state.session_factory.begin() as session:
        session.get(User, identifier).disabled = True
    assert client.get("/v1/projects").json()["error"]["code"] == "AUTH_REQUIRED"


def test_installation_wide_actions_need_an_admin_in_cloud(cloud):
    app, _, _ = cloud
    account(app, "gil@exemplo.com")
    response = signed_in(app, "gil@exemplo.com").post("/v1/models/cache-cleanup", json={"areas": ["gpu"], "confirmed": True},
                                                      headers=ORIGIN)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "ADMIN_REQUIRED")


# --- Quotas and usage -------------------------------------------------------------------------------

def test_plans_block_storage_renders_and_generations_before_work_is_queued(cloud):
    app, settings, _ = cloud
    identifier = account(app, "hugo@exemplo.com")
    client = signed_in(app, "hugo@exemplo.com")
    project = client.post("/v1/projects", json={"title": "Projeto com cota"}, headers=ORIGIN).json()["id"]
    with app.state.session_factory.begin() as session:
        quota = session.get(UserQuota, identifier)
        quota.storage_bytes = 50
    big = client.post("/v1/uploads/presign", headers=ORIGIN, json={"project_id": project, "filename": "a.mp4",
                                                                  "content_type": "video/mp4", "size": 51, "authorized": True})
    assert (big.status_code, big.json()["error"]["code"]) == (429, "QUOTA_EXCEEDED")
    fits = client.post("/v1/uploads/presign", headers=ORIGIN, json={"project_id": project, "filename": "a.mp4",
                                                                   "content_type": "video/mp4", "size": 50, "authorized": True})
    assert fits.status_code == 201, fits.text
    assert split_owner(_video_key(app, fits.json()["video"]["id"]))[:2] == (identifier, UUID(project))
    with app.state.session_factory.begin() as session:
        session.add(UsageRecord(user_id=identifier, kind="cpu_render", amount=3600, unit="seconds"))
        session.add(UsageRecord(user_id=identifier, kind="generative", amount=3, unit="jobs"))
        old = UsageRecord(user_id=identifier, kind="gpu", amount=10_000, unit="seconds")
        old.recorded_at = utcnow() - timedelta(days=400)  # an earlier period no longer counts
        session.add(old)
    with app.state.session_factory() as session:
        for field in ("cpu_render_seconds", "generative_jobs"):
            with pytest.raises(DomainError, match="QUOTA_EXCEEDED"):
                quotas.require(session, settings, identifier, field)
        quotas.require(session, settings, identifier, "gpu_seconds")
    jobs = app.state.jobs
    video = fits.json()["video"]["id"]
    with pytest.raises(DomainError, match="QUOTA_EXCEEDED"):
        jobs.create(project, video, identifier, "render-1", configuration={"pipeline": "render", "clip_id": str(uuid4())})
    summary = client.get("/v1/account/usage").json()
    assert summary["plan"] == {"id": "free", "title": "Gratuito"} and summary["enforced"] is True
    assert summary["used"]["cpu_render_seconds"] == 3600 and summary["used"]["gpu_seconds"] == 0
    assert summary["limits"]["storage_bytes"] == 50


def _video_key(app, video_id):
    with app.state.session_factory() as session:
        return session.get(Video, UUID(video_id)).storage_key


def test_completed_jobs_record_usage_once_in_their_own_transaction(settings, application, client, auth, project_id, mp4_header):
    upload = client.post(f"/v1/projects/{project_id}/videos", headers=auth, data={"authorized": "true"},
                         files={"file": ("clip.mp4", mp4_header, "video/mp4")}).json()
    jobs = application.state.jobs
    job = jobs.create(project_id, upload["id"], settings.local_user_id, "usage-1")
    claim = jobs.claim(job.id)
    artifact = {"kind": "PROXY", "storage_key": "artifacts/" + "a" * 32 + ".mp4", "checksum": "b" * 64, "bytes": 10,
                "mime_type": "video/mp4", "metadata_json": {}}
    assert jobs.complete(claim.job_id, claim.lease_token, [artifact], {"source_metadata": {"duration_us": 1_000_000}},
                         usage=[{"kind": "cpu_render", "amount": 12.4}, {"kind": "gpu", "amount": 3.6}])
    assert not jobs.complete(claim.job_id, claim.lease_token, [artifact], {"source_metadata": {"duration_us": 1}},
                             usage=[{"kind": "cpu_render", "amount": 99}])  # a stale attempt records nothing
    with application.state.session_factory() as session:
        rows = sorted((r.kind, r.amount, r.unit, str(r.job_id)) for r in session.query(UsageRecord))
    assert rows == [("cpu_render", 12, "seconds", str(job.id)), ("gpu", 4, "seconds", str(job.id))]
    summary = client.get("/v1/account/usage", headers=auth).json()
    assert summary["plan"]["id"] == "local" and summary["enforced"] is False
    assert all(value is None for value in summary["limits"].values()) and summary["used"]["cpu_render_seconds"] == 12


def test_gpu_time_is_accounted_and_an_exhausted_plan_falls_back_to_the_cpu():
    from workers.engines.router import EngineDecision
    from workers.gpu import offload

    class Router:
        def route(self, operation, requested):
            return EngineDecision(operation, requested, "gpu", None)

    status = {"operations": {"embedding": {"model_sha256": "a" * 64}}, "device": {"name": "RTX"}}
    gpu = offload.GpuOffload(SimpleNamespace(), router=Router(), status_reader=lambda _s: status,
                             runner=lambda *_a, **_k: "output")
    request = SimpleNamespace(operation="embedding", model_sha256="a" * 64)
    offload.start_gpu_accounting(allowed=True)
    assert gpu.run(request, timeout=10)[0] == "output" and gpu.run(request, timeout=10)[0] == "output"
    [record] = offload.gpu_usage()
    assert record["kind"] == "gpu" and record["details"] == {"operations": 2} and record["amount"] >= 0
    offload.start_gpu_accounting(allowed=False)
    output, report = gpu.run(request, timeout=10)
    assert output is None and report["fallback_reason"] == "GPU_QUOTA_EXCEEDED" and offload.gpu_usage() == []
    offload.start_gpu_accounting()  # a new job starts from zero
    assert offload.gpu_usage() == []


# --- Logs ---------------------------------------------------------------------------------------------

def test_logs_never_carry_secrets_and_name_the_job(tmp_path):
    settings = cloud_settings(tmp_path)
    from backend.core.observability import secret_values

    redactor = Redactor(secret_values(settings))
    lines = {
        "token fixture-only-token-with-no-production-use leaked": "fixture-only-token",
        "Authorization: Bearer abc.def.ghi-123": "abc.def.ghi-123",
        "login password=hunter2hunter2 for user": "hunter2hunter2",
        "postgresql+psycopg://studio:s3cr3t-pass@db:5432/studio": "s3cr3t-pass",
        "GET https://bucket.example/obj?X-Amz-Signature=deadbeef1234&X-Amz-Credential=AKIAXX": "deadbeef1234",
        '{"api_key": "sk-test-0123456789"}': "sk-test-0123456789",
    }
    for message, secret in lines.items():
        assert secret not in redactor.scrub(message), message
    record = logging.LogRecord("studio.events", logging.ERROR, __file__, 1, "job finished %s", ("ok",), None)
    try:
        raise RuntimeError("/private/path postgresql://u:p@h/db")
    except RuntimeError:
        import sys

        record.exc_info = sys.exc_info()
    bind(job_id=uuid4(), user_id="u-1", project_id="p-1", worker="cpu", phase="render", ignored="x")
    redactor.filter(record)
    record.status, record.duration_ms = "completed", 1200
    payload = json.loads(JsonFormatter("worker-cpu").format(record))
    clear()
    assert payload["message"] == "job finished ok" and payload["error_type"] == "RuntimeError"
    assert {payload[key] for key in ("user_id", "project_id", "worker", "phase", "status")} == {"u-1", "p-1", "cpu", "render", "completed"}
    assert "ignored" not in payload and "/private/path" not in json.dumps(payload) and payload["service"] == "worker-cpu"


# --- Health and heartbeats ------------------------------------------------------------------------

def test_health_probes_answer_only_the_status_and_the_panel_explains(settings, application, client, auth):
    from backend.services.health import HealthService

    application.state.storage.root.mkdir(parents=True, exist_ok=True)
    beats = {"cpu": {"checks": {"ollama": {"reachable": True, "model_present": False}}}, "cpu-light": {"checks": {}}}
    health = HealthService(settings, application.state.session_factory, application.state.storage, readers={
        "redis": lambda: True, "heartbeat": lambda role: beats.get(role), "models": lambda _s: None})
    application.state.health.__dict__.update(health.__dict__)
    for name, status, code in (("api", "ok", 200), ("database", "ok", 200), ("redis", "ok", 200), ("storage", "ok", 200),
                               ("cpu-worker", "ok", 200), ("io-worker", "down", 503), ("gpu", "disabled", 200),
                               ("ollama", "degraded", 200), ("models", "down", 503)):
        response = client.get(f"/health/{name}")
        assert (response.status_code, response.json()) == (code, {"status": status}), name
    assert client.get("/health/unknown").status_code == 404
    assert client.get("/v1/system/services").status_code == 401
    summary = client.get("/v1/system/services", headers=auth).json()
    rows = {row["id"]: row for row in summary["services"]}
    assert summary["overall"] == "degraded" and rows["ollama"]["reason"] == "OLLAMA_MODEL_MISSING"
    assert rows["io-worker"]["required"] is False and rows["cpu-worker"]["required"] is True
    beats.pop("cpu")
    health._cache.clear()
    assert health.summary()["overall"] == "down"


def test_worker_heartbeat_reports_whether_ollama_answers(tmp_path):
    from workers import heartbeat

    class Answer:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self, _limit):
            return self.body

    settings = SimpleNamespace(director_ollama_enabled=True, director_ollama_model="llama3.2:1b", ollama_url="http://ollama:11434")
    assert heartbeat.ollama_check(settings, opener=lambda *_a, **_k: Answer(b'{"models": [{"name": "llama3.2:1b"}]}')) == {
        "reachable": True, "model_present": True}

    def offline(*_args, **_kwargs):
        raise OSError("refused")

    assert heartbeat.ollama_check(settings, opener=offline) == {"reachable": False, "model_present": False}
    assert heartbeat.ollama_check(SimpleNamespace(director_ollama_enabled=False, llm_provider="disabled")) is None


# --- Cancellation, storage keys and operator commands ---------------------------------------------------

def test_a_person_can_cancel_a_job_and_the_source_is_kept(settings, application, client, auth, project_id, mp4_header):
    upload = client.post(f"/v1/projects/{project_id}/videos", headers=auth, data={"authorized": "true"},
                         files={"file": ("clip.mp4", mp4_header, "video/mp4")}).json()
    job = client.post(f"/v1/projects/{project_id}/processing-jobs", headers={**auth, "Idempotency-Key": "cancel-1"},
                      json={"video_id": upload["id"]}).json()
    cancelled = client.post(f"/v1/jobs/{job['id']}/cancel", headers=auth)
    assert cancelled.status_code == 202 and cancelled.json()["cancel_requested"] is True
    view = client.get(f"/v1/jobs/{job['id']}", headers=auth).json()
    assert view["status"] == "FAILED" and view["error"]["code"] == "CANCELLED_BY_USER"
    assert "cancelado por você" in view["error"]["message"]
    again = client.post(f"/v1/jobs/{job['id']}/cancel", headers=auth)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "JOB_NOT_ACTIVE")
    assert client.post(f"/v1/jobs/{uuid4()}/cancel", headers=auth).status_code == 404
    with application.state.session_factory() as session:
        assert session.get(Video, UUID(upload["id"])) is not None  # the source stays


def test_keys_carry_the_owner_only_in_the_user_layout_and_workers_cannot_forge_them(settings, application, client, auth,
                                                                                    project_id, mp4_header):
    owner, project = uuid4(), uuid4()
    assert object_key("flat", "sources/a.mp4", user_id=owner, project_id=project) == "sources/a.mp4"
    prefixed = object_key("user", "sources/a.mp4", user_id=owner, project_id=project)
    assert prefixed == f"users/{owner}/projects/{project}/sources/a.mp4" and split_owner(prefixed) == (owner, project, "sources/a.mp4")
    with pytest.raises(ValueError):
        object_key("other", "sources/a.mp4", user_id=owner, project_id=project)
    upload = client.post(f"/v1/projects/{project_id}/videos", headers=auth, data={"authorized": "true"},
                         files={"file": ("clip.mp4", mp4_header, "video/mp4")}).json()
    jobs = application.state.jobs
    claim = jobs.claim(jobs.create(project_id, upload["id"], settings.local_user_id, "keys-1").id)
    assert jobs.record_storage_key(claim.job_id, claim.token, "artifacts/" + "c" * 32 + ".mp4") == "artifacts/" + "c" * 32 + ".mp4"
    jobs.settings = settings.model_copy(update={"storage_key_layout": "user"})
    final = jobs.record_storage_key(claim.job_id, claim.token, "artifacts/" + "d" * 32 + ".mp4")
    assert final == f"users/{settings.local_user_id}/projects/{project_id}/artifacts/{'d' * 32}.mp4"
    for forged in (f"users/{uuid4()}/projects/{project_id}/artifacts/{'e' * 32}.mp4", "../etc/passwd", "sc/x.json"):
        with pytest.raises(DomainError, match="ARTIFACT_INVALID"):
            jobs.record_storage_key(claim.job_id, claim.token, forged)


def test_storage_layout_migration_copies_verifies_and_keeps_the_old_objects(settings, application, client, auth, project_id,
                                                                           mp4_header, capsys):
    from backend.cli import storage_layout

    upload = client.post(f"/v1/projects/{project_id}/videos", headers=auth, data={"authorized": "true"},
                         files={"file": ("clip.mp4", mp4_header + b"payload", "video/mp4")}).json()
    storage, sessions = application.state.storage, application.state.session_factory
    old_key = _video_key(application, upload["id"])
    assert storage_layout.main([], sessions=sessions, storage=storage) == 0
    assert json.loads(capsys.readouterr().out)["objects"] == 1 and _video_key(application, upload["id"]) == old_key
    assert storage_layout.main(["--apply"], sessions=sessions, storage=storage) == 0
    new_key = _video_key(application, upload["id"])
    assert new_key == f"users/{settings.local_user_id}/projects/{project_id}/{old_key}"
    assert storage.open(new_key).read() == storage.open(old_key).read() == mp4_header + b"payload"
    assert storage_layout.plan(sessions()) == []  # nothing left to move; running again is a no-op


def test_account_command_reads_the_password_twice_and_never_prints_it(cloud, capsys):
    from backend.cli import accounts as command

    app, settings, _ = cloud
    answers = iter(["uma senha longa e única", "uma senha longa e única"])
    assert command.main(["--email", "admin@exemplo.com", "--role", "admin"], sessions=app.state.session_factory,
                        settings=settings, read_password=lambda _prompt: next(answers)) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["role"] == "admin" and "uma senha" not in output
    mismatch = iter(["uma senha longa e única", "outra senha longa aqui"])
    assert command.main(["--email", "x@exemplo.com"], sessions=app.state.session_factory, settings=settings,
                        read_password=lambda _prompt: next(mismatch)) == 2
    client = signed_in(app, "admin@exemplo.com")
    assert client.get("/v1/auth/me").json()["role"] == "admin"


def test_storage_panel_counts_only_the_owner_active_jobs(cloud):
    app, _, _ = cloud
    other = account(app, "ivo@exemplo.com")
    account(app, "jana@exemplo.com")
    with app.state.session_factory.begin() as session:
        project = Project(user_id=other, title="Projeto de outra conta")
        session.add(project)
        session.flush()
        video = Video(project_id=project.id, storage_key="sources/x.mp4", checksum="a" * 64, bytes=1,
                      mime_type="video/mp4", original_name="x.mp4")
        session.add(video)
        session.flush()
        session.add(ProcessingJob(project_id=project.id, video_id=video.id, owner_id=other, idempotency_route="r",
                                  idempotency_key="k", payload_hash="h" * 64, configuration={}, status="RENDERING",
                                  stage="S", attempts=0, progress=0, event_sequence=0))
    assert signed_in(app, "jana@exemplo.com").get("/v1/storage/usage").json()["has_active_jobs"] is False


def test_local_mode_is_never_limited(settings, application, client, auth):
    with application.state.session_factory() as session:
        for field in quotas.LIMITS:
            quotas.require(session, settings, settings.local_user_id, field, 10**12)
    assert client.get("/v1/auth/config").json() == {
        "deployment_mode": "local", "login": "token", "registration": False, "password_reset": False,
        "email_verification": False, "captcha": None, "terms_version": "2026-10-08"}
    assert client.get("/v1/auth/me", headers=auth).json()["role"] == "admin"
    assert not hasattr(settings, "password") and SecretStr  # keeps the import meaningful
