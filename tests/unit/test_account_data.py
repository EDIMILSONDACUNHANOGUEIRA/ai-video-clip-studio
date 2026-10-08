"""The person's own data (LGPD, docs/ACCOUNTS.md): consent at registration, export of everything kept
about the account, and deletion (disabled at once, projects and objects purged, row anonymized)."""

import io
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_account_flows import PASSWORD, FakeCaptcha, FakeMail, login, register, verified_account
from test_cloud_mode import ORIGIN, FakeRedis, cloud_settings, seed_plans

from backend.models import (
    AccountToken,
    Base,
    Clip,
    ClipCandidate,
    ClipRevision,
    ProcessingJob,
    Project,
    Transcript,
    TranscriptSegment,
    UsageRecord,
    User,
    UserQuota,
    Video,
)
from storage.keys import object_key


@pytest.fixture
def site(tmp_path, monkeypatch):
    """Cloud mode on an in-process S3 (moto), so deletion really removes objects."""
    moto = pytest.importorskip("moto")
    import boto3

    for name, value in (("AWS_ACCESS_KEY_ID", "testing"), ("AWS_SECRET_ACCESS_KEY", "testing"),
                        ("AWS_DEFAULT_REGION", "us-east-1"), ("AWS_SESSION_TOKEN", "testing")):
        monkeypatch.setenv(name, value)
    with moto.mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="studio-test")
        from backend.api.main import create_app

        settings = cloud_settings(tmp_path, registration_mode="open", email_enabled=True,
                                  public_base_url="https://testserver", turnstile_site_key="site-key-fixture",
                                  turnstile_secret_key="captcha-secret-fixture", max_upload_bytes=1024 * 1024)
        app = create_app(settings, publisher=lambda job_id: None)
        Base.metadata.create_all(app.state.engine)
        seed_plans(app.state.session_factory)
        redis, mail = FakeRedis(), FakeMail()
        app.state.redis_factory = lambda: redis
        app.state.mail, app.state.captcha = mail, FakeCaptcha()
        yield app, settings, redis, mail


def project_with_media(app, owner, *, title="Projeto da conta", job_status="COMPLETED"):
    """A project with a stored source video, its transcript, a clip with two revisions and a job."""
    storage, settings = app.state.storage, app.state.settings
    with app.state.session_factory.begin() as session:
        project = Project(user_id=owner, title=title)
        session.add(project)
        session.flush()
        key = object_key(settings.key_layout, f"sources/{project.id.hex}.mp4", user_id=owner, project_id=project.id)
        stored = storage.put(key, io.BytesIO(b"\x00\x00\x00\x18ftypmp42 fictitious source"), 4096)
        video = Video(project_id=project.id, storage_key=stored.key, checksum=stored.checksum, bytes=stored.size,
                      mime_type="video/mp4", original_name="minha-aula.mp4", status="READY", duration_us=10_000_000,
                      media_metadata={"upload_complete": True})
        session.add(video)
        session.flush()
        job = ProcessingJob(project_id=project.id, video_id=video.id, owner_id=owner, idempotency_route="r",
                            idempotency_key=f"k-{project.id}", payload_hash="h" * 64, configuration={"pipeline": "clips"},
                            status=job_status, stage="DONE", attempts=1, progress=100, event_sequence=0)
        session.add(job)
        session.flush()
        transcript = Transcript(job_id=job.id, video_id=video.id, status="COMPLETED", text="olá pessoal", language="pt")
        session.add(transcript)
        session.flush()
        session.add(TranscriptSegment(transcript_id=transcript.id, ordinal=0, start_us=0, end_us=900_000, text="olá pessoal"))
        candidate = ClipCandidate(job_id=job.id, video_id=video.id, start_us=0, end_us=900_000, text="olá pessoal")
        session.add(candidate)
        session.flush()
        clip = Clip(project_id=project.id, video_id=video.id, job_id=job.id, candidate_id=candidate.id, current_revision=2)
        session.add(clip)
        session.flush()
        for revision in (1, 2):
            session.add(ClipRevision(clip_id=clip.id, revision=revision, document={"start_us": 0, "end_us": 900_000,
                                                                                   "caption_style": "Bold"}))
        session.add(UsageRecord(user_id=owner, project_id=project.id, job_id=job.id, kind="cpu_render", amount=42,
                                unit="seconds"))
        return project.id, video.id, job.id, stored.key


# --- Consent ---------------------------------------------------------------------------------------

def test_registration_requires_and_records_consent_to_the_terms(site):
    app, _, _, _ = site
    client = TestClient(app, base_url="https://testserver")
    refused = client.post("/v1/auth/register", headers=ORIGIN,
                          json={"email": "tina@exemplo.com", "password": PASSWORD, "captcha": "captcha-ok"})
    assert (refused.status_code, refused.json()["error"]["code"]) == (422, "TERMS_REQUIRED")
    assert client.get("/v1/auth/config").json()["terms_version"] == "2026-10-08"
    register(app, email="tina@exemplo.com")
    with app.state.session_factory() as session:
        user = session.scalar(select(User).where(User.email == "tina@exemplo.com"))
        assert user.terms_version == "2026-10-08" and user.terms_accepted_at is not None


# --- Export ----------------------------------------------------------------------------------------

def test_the_export_has_everything_about_the_account_and_nothing_of_others(site):
    app, _, _, _ = site
    owner = verified_account(app, "ugo@exemplo.com")
    other = verified_account(app, "vera@exemplo.com")
    project_with_media(app, owner, title="Aulas de violão")
    project_with_media(app, other, title="Projeto de outra pessoa")
    response = login(app, "ugo@exemplo.com").get("/v1/account/export")
    assert response.status_code == 200
    assert response.headers["content-disposition"].startswith('attachment; filename="clipstudio-dados-')
    data = response.json()
    assert data["format"] == "clipstudio-account-export-v1" and data["account"]["email"] == "ugo@exemplo.com"
    [project] = data["projects"]
    assert project["title"] == "Aulas de violão" and project["videos"][0]["original_name"] == "minha-aula.mp4"
    assert project["transcripts"][0]["segments"] == [{"start_us": 0, "end_us": 900_000, "text": "olá pessoal"}]
    assert [r["revision"] for r in project["clips"][0]["revisions"]] == [1, 2]
    assert data["usage"][0]["amount"] == 42 and data["plan"]["plan"]["id"] == "free"
    text = json.dumps(data)
    assert "vera@exemplo.com" not in text and "Projeto de outra pessoa" not in text
    assert "password" not in json.dumps(data["account"]) and "scrypt$" not in text


def test_exports_are_limited_per_day(site):
    app, _, _, _ = site
    verified_account(app, "wil@exemplo.com")
    client = login(app, "wil@exemplo.com")
    assert [client.get("/v1/account/export").status_code for _ in range(4)] == [200, 200, 200, 429]


# --- Deletion --------------------------------------------------------------------------------------

def test_deleting_the_account_needs_the_password_and_the_word(site):
    app, _, _, mail = site
    verified_account(app, "xico@exemplo.com")
    client = login(app, "xico@exemplo.com")
    wrong = client.post("/v1/account/deletion", json={"current_password": "não é a senha", "confirmation": "EXCLUIR"},
                        headers=ORIGIN)
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (403, "PASSWORD_INCORRECT")
    word = client.post("/v1/account/deletion", json={"current_password": PASSWORD, "confirmation": "excluir"}, headers=ORIGIN)
    assert word.status_code == 422
    done = client.post("/v1/account/deletion", json={"current_password": PASSWORD, "confirmation": "EXCLUIR"}, headers=ORIGIN)
    assert done.status_code == 202 and done.json()["scheduled"] is True
    assert client.get("/v1/projects").status_code == 401  # this session ended
    again = TestClient(app, base_url="https://testserver").post("/v1/auth/login", headers=ORIGIN,
                                                                json={"email": "xico@exemplo.com", "password": PASSWORD})
    assert again.json()["error"]["code"] == "AUTH_INVALID"  # disabled immediately
    assert [(m.kind, m.to) for m in mail.sent] == [("account_deleted", "xico@exemplo.com")]


def test_the_purge_deletes_projects_and_objects_then_anonymizes_the_account(site):
    app, _, _, _ = site
    owner = verified_account(app, "yara@exemplo.com")
    keeper = verified_account(app, "zeca@exemplo.com")
    project, _, _, key = project_with_media(app, owner)
    _, _, _, kept_key = project_with_media(app, keeper, title="Fica")
    storage = app.state.storage
    assert storage.size(key) is not None
    client = login(app, "yara@exemplo.com")
    assert client.post("/v1/account/deletion", json={"current_password": PASSWORD, "confirmation": "EXCLUIR"},
                       headers=ORIGIN).status_code == 202
    assert app.state.account_purger.tick(force=True) == 1
    assert storage.size(key) is None and storage.size(kept_key) is not None
    with app.state.session_factory() as session:
        user = session.get(User, owner)
        assert (user.email, user.password_hash, user.disabled) == (None, None, True)
        assert user.local_code == f"deleted:{owner}" and user.deletion_requested_at is not None
        assert session.get(Project, project) is None and session.get(UserQuota, owner) is None
        assert session.scalar(select(func.count()).select_from(AccountToken).where(AccountToken.user_id == owner)) == 0
        # Usage stays for accounting, without anything that identifies the person.
        assert session.scalar(select(func.count()).select_from(UsageRecord).where(UsageRecord.user_id == owner)) == 1
        assert session.scalar(select(func.count()).select_from(Project).where(Project.user_id == keeper)) == 1
    assert app.state.account_purger.tick(force=True) == 0  # nothing left to do
    _, again = register(app, email="yara@exemplo.com")  # the address is free again
    assert again.status_code == 201


def test_the_purge_waits_for_running_jobs_to_stop(site):
    app, _, _, _ = site
    owner = verified_account(app, "alan@exemplo.com")
    project, _, job, key = project_with_media(app, owner, job_status="RENDERING")
    client = login(app, "alan@exemplo.com")
    client.post("/v1/account/deletion", json={"current_password": PASSWORD, "confirmation": "EXCLUIR"}, headers=ORIGIN)
    purger = app.state.account_purger
    assert purger.tick(force=True) == 0
    with app.state.session_factory.begin() as session:
        running = session.get(ProcessingJob, job)
        assert running.configuration["cancel_requested"] is True
        assert session.get(Project, project) is not None and app.state.storage.size(key) is not None
        running.status = "FAILED"  # what the worker does when it stops
        running.configuration = {**running.configuration, "cancel_acknowledged": True}
    assert purger.tick(force=True) == 1
    assert app.state.storage.size(key) is None


def test_an_unconfirmed_account_can_delete_itself_and_local_mode_has_no_account_routes(site, client, auth):
    app, _, _, _ = site
    browser, _ = register(app, email="bia2@exemplo.com")
    assert browser.post("/v1/account/deletion", json={"current_password": PASSWORD, "confirmation": "EXCLUIR"},
                        headers=ORIGIN).status_code == 202
    assert app.state.account_purger.tick(force=True) == 1
    for method, path in (("GET", "/v1/account/export"), ("POST", "/v1/account/deletion")):
        response = client.request(method, path, headers=auth, json={"current_password": "x" * 12, "confirmation": "EXCLUIR"})
        assert response.status_code == 404, path
