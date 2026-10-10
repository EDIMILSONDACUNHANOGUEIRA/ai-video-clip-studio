"""Expiration and bundles touch only small synthetic objects in pytest's new temporary directory."""

import io
import zipfile
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_jobs import state as state

from backend.core.errors import DomainError
from backend.models import (
    MediaArtifact,
    Plan,
    ProcessingJob,
    Project,
    User,
    UserQuota,
    Video,
    utcnow,
)
from backend.models.commercial import RetainedObject
from backend.services import quotas, retention
from storage.local import LocalStorageProvider
from workers.mail.messages import MailRequest, compose


@pytest.fixture
def retained(application, settings, tmp_path):
    settings = settings.model_copy(
        update={
            "deployment_mode": "cloud",
            "commercial_enabled": True,
            "retention_enabled": True,
            "retention_delete_enabled": True,
        }
    )
    sessions, owner, project, video = application.state.session_factory, uuid4(), uuid4(), uuid4()
    storage = LocalStorageProvider(tmp_path / "synthetic-only")
    source = storage.put(f"sources/{video.hex}.mp4", io.BytesIO(b"synthetic-source"), 100)
    with sessions.begin() as session:
        session.add(Plan(id="free", title="Free"))
        session.add(User(id=owner, local_code=f"fixture-{owner}", email="fixture@example.invalid"))
        session.flush()
        session.add(UserQuota(user_id=owner, plan_id="free"))
        session.add(Project(id=project, user_id=owner, title="Projeto fictício"))
        session.flush()
        resource = Video(
            id=video,
            project_id=project,
            storage_key=source.key,
            checksum=source.checksum,
            bytes=source.size,
            mime_type="video/mp4",
            original_name="ficticio.mp4",
            status="READY",
        )
        session.add(resource)
        session.flush()
        row = retention.register_new(session, settings, resource, owner, new_publication=True)
        assert retention.register_new(session, settings, resource, owner) is row
    return settings, sessions, storage, owner, project, video


def test_new_only_disabled_local_historical_objects_unmanaged(retained):
    settings, sessions, storage, owner, _, video = retained
    with sessions.begin() as session:
        resource = session.get(Video, video)
        assert (
            retention.register_new(
                session, settings.model_copy(update={"deployment_mode": "local"}), resource, owner
            )
            is None
        )
        assert (
            retention.register_new(
                session, settings.model_copy(update={"commercial_enabled": False}), resource, owner
            )
            is None
        )
        assert session.scalar(select(func.count()).select_from(RetainedObject)) == 1
    historic = storage.put("sources/untouched.mp4", io.BytesIO(b"legacy"), 100)
    retention.run_daily(
        sessions, settings, storage, now=utcnow() + timedelta(days=8), dry_run=False
    )
    assert storage.exists(historic.key)


def test_processing_a_historical_source_after_policy_activation_never_backfills_it(state):
    sessions, service, settings, project, video = state
    source_id = video()
    job = service.create(project, source_id, settings.local_user_id, "legacy-policy-fixture")
    claim = service.claim(job.id)
    service.settings = settings.model_copy(update={"deployment_mode": "cloud", "commercial_enabled": True,
        "retention_enabled": True})
    with sessions.begin() as session:
        source = session.get(Video, source_id)
        assert retention.register_new(session, service.settings, source, settings.local_user_id) is None
        original = (source.storage_key, source.checksum, source.bytes)
    assert service.complete(job.id, claim.token, [{"kind": "CLIP_1", "checksum": "a" * 64,
        "storage_key": f"artifacts/{uuid4().hex}.mp4", "bytes": 100, "mime_type": "video/mp4"}],
        {"source_metadata": {"duration_us": 1000000}})
    with sessions() as session:
        assert session.scalar(select(RetainedObject).where(RetainedObject.storage_key == original[0])) is None
        assert session.scalar(select(func.count()).select_from(RetainedObject)) == 1
        source = session.get(Video, source_id)
        assert (source.storage_key, source.checksum, source.bytes) == original


def test_policy_exact_source_hours_dryrun_and_global_delete_switch(retained):
    settings, sessions, storage, _, _, video = retained
    with sessions() as session:
        row = session.scalar(select(RetainedObject))
        assert row.expires_at - row.created_at == timedelta(hours=48)
        key = row.storage_key
    future = utcnow() + timedelta(days=3)
    assert retention.run_daily(sessions, settings, storage, now=future)["expired"] == 1
    assert storage.exists(key)
    assert (
        retention.run_daily(
            sessions,
            settings.model_copy(update={"retention_delete_enabled": False}),
            storage,
            now=future,
            dry_run=False,
        )["deleted"]
        == 0
    )
    assert storage.exists(key)
    assert (
        retention.run_daily(sessions, settings, storage, now=future, dry_run=False)["deleted"] == 1
    )
    assert not storage.exists(key)
    assert (
        retention.run_daily(sessions, settings, storage, now=future, dry_run=False)["deleted"] == 0
    )
    with sessions() as session:
        assert session.get(Video, video).error_code == "MEDIA_EXPIRED"


def test_notice_before_expiry_only_once_after_successful_queue(retained):
    settings, sessions, storage, _, _, _ = retained
    notices = []

    def notify(*args, **fields):
        notices.append((args, fields))
        return len(notices) > 1

    soon = utcnow() + timedelta(hours=25)
    assert (
        retention.run_daily(sessions, settings, storage, notify=notify, now=soon, dry_run=False)[
            "notified"
        ]
        == 0
    )
    assert (
        retention.run_daily(sessions, settings, storage, notify=notify, now=soon, dry_run=False)[
            "notified"
        ]
        == 1
    )
    retention.run_daily(sessions, settings, storage, notify=notify, now=soon, dry_run=False)
    assert len(notices) == 2
    request = MailRequest(kind="retention_notice", to="fixture@example.invalid", **notices[-1][1])
    message = compose(
        request, sender="studio@example.invalid", base_url="https://studio.example.invalid"
    )
    assert "expira" in message.get_body(preferencelist=("plain",)).get_content()


def test_wrong_key_checksum_owner_and_export_lease_are_preserved(retained):
    settings, sessions, storage, _, _, _ = retained
    future = utcnow() + timedelta(days=3)
    with sessions.begin() as session:
        row = session.scalar(select(RetainedObject))
        row.lease_until = future + timedelta(minutes=5)
        key = row.storage_key
    assert retention.run_daily(sessions, settings, storage, now=future, dry_run=False)["busy"] == 1
    with sessions.begin() as session:
        row = session.scalar(select(RetainedObject))
        row.lease_until, row.checksum = None, "0" * 64
    assert (
        retention.run_daily(sessions, settings, storage, now=future, dry_run=False)["failed"] == 1
    )
    assert storage.exists(key)


def test_inflight_source_and_edits_are_protected(retained):
    settings, sessions, storage, owner, project, video = retained
    job_id = uuid4()
    with sessions.begin() as session:
        session.add(
            ProcessingJob(
                id=job_id,
                project_id=project,
                video_id=video,
                owner_id=owner,
                idempotency_key="fixture-job",
                payload_hash="1" * 64,
                configuration={"pipeline": "clips"},
            )
        )
    future = utcnow() + timedelta(days=3)
    assert retention.run_daily(sessions, settings, storage, now=future, dry_run=False)["busy"] == 1
    with sessions.begin() as session:
        session.get(ProcessingJob, job_id).status = "COMPLETED"
        edited = storage.put(f"artifacts/{uuid4().hex}.mp4", io.BytesIO(b"synthetic-edit"), 100)
        artifact = MediaArtifact(
            id=uuid4(),
            project_id=project,
            job_id=job_id,
            kind="CLIP_1",
            storage_key=edited.key,
            checksum=edited.checksum,
            bytes=edited.size,
            mime_type="video/mp4",
        )
        session.add(artifact)
        session.flush()
        row = retention.register_new(session, settings, artifact, owner)
        assert row.expires_at - row.created_at == timedelta(days=7)
    assert (
        retention.run_daily(sessions, settings, storage, now=future, dry_run=False)["deleted"] == 1
    )
    assert storage.exists(edited.key)
    with sessions() as session:
        assert quotas.storage_bytes(session, owner) == edited.size


def test_require_expired_blocks_future_jobs_and_urls(retained):
    settings, sessions, _, _, _, _ = retained
    with sessions() as session:
        key = session.scalar(select(RetainedObject.storage_key))
        retention.require_available(session, settings, key)
        with pytest.raises(DomainError, match="MEDIA_EXPIRED"):
            retention.require_available(session, settings, key, now=utcnow() + timedelta(days=3))
        retention.require_available(
            session,
            settings.model_copy(update={"retention_enabled": False}),
            key,
            now=utcnow() + timedelta(days=3),
        )


def test_streaming_bundle_contents_and_limits(retained):
    _, sessions, storage, _, _, _ = retained
    with sessions() as session:
        rows = session.scalars(select(RetainedObject)).all()
    result = b"".join(retention.stream_bundle(storage, rows, max_bytes=100))
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        assert len(archive.namelist()) == 1
        assert archive.read(archive.namelist()[0]) == b"synthetic-source"
        assert ".." not in archive.namelist()[0]
    with pytest.raises(DomainError, match="EXPORT_TOO_LARGE"):
        b"".join(retention.stream_bundle(storage, rows, max_bytes=1))


def test_streaming_bundle_refuses_checksum_change(retained):
    _, sessions, storage, _, _, _ = retained
    with sessions() as session:
        rows = session.scalars(select(RetainedObject)).all()
        rows[0].checksum = "f" * 64
    with pytest.raises(DomainError, match="EXPORT_INVALID_OBJECT"):
        b"".join(retention.stream_bundle(storage, rows, max_bytes=100))


def test_free_three_sources_retry_window_admin_and_local_bypass(retained):
    settings, sessions, _, owner, project, video = retained
    with sessions.begin() as session:
        for index in range(3):
            source_id = video if index == 0 else uuid4()
            if index:
                session.add(
                    Video(
                        id=source_id,
                        project_id=project,
                        storage_key=f"sources/{source_id.hex}.mp4",
                        checksum="0" * 64,
                        bytes=0,
                        mime_type="video/mp4",
                        original_name="fixture.mp4",
                    )
                )
                session.flush()
            session.add(
                ProcessingJob(
                    project_id=project,
                    video_id=source_id,
                    owner_id=owner,
                    idempotency_key=f"fixture-{index}",
                    payload_hash="0" * 64,
                    configuration={"pipeline": "clips"},
                )
            )
        session.flush()
        assert quotas.free_watermark(session, settings, owner)
        quotas.require_video_admission(session, settings, owner, video)
        with pytest.raises(DomainError, match="FREE_VIDEO_QUOTA"):
            quotas.require_video_admission(session, settings, owner, uuid4())
        quotas.require_video_admission(
            session, settings, owner, uuid4(), now=utcnow() + timedelta(days=31)
        )
        quotas.require_video_admission(
            session, settings.model_copy(update={"deployment_mode": "local"}), owner, uuid4()
        )
        session.get(User, owner).role = "admin"
        quotas.require_video_admission(session, settings, owner, uuid4())
        quotas.require(session, settings, owner, "storage_bytes", 10**30)
        assert not quotas.free_watermark(session, settings, owner)


def retention_api(retained):
    """Route ownership contract; authentication/CSRF middleware are covered by cloud integration."""
    from backend.api.retention import register_retention_routes
    from backend.api.security import current_user

    settings, sessions, storage, owner, _, _ = retained
    app = FastAPI()
    from test_cloud_mode import FakeRedis

    app.state.settings = settings
    redis = FakeRedis()
    app.state.redis_factory = lambda: redis
    actor = {"id": owner}
    app.dependency_overrides[current_user] = lambda: actor["id"]

    @app.exception_handler(DomainError)
    async def domain_error(_, exc):
        return JSONResponse({"error": {"code": exc.code}}, exc.status_code)

    register_retention_routes(app, settings, sessions, storage)
    return TestClient(app), actor


def test_bundle_ticket_owned_short_lived_stream_without_key_leak(retained):
    _, _, _, _, project, _ = retained
    client, actor = retention_api(retained)
    response = client.get("/v1/retention")
    assert response.status_code == 200 and "storage_key" not in response.text
    response = client.post(f"/v1/retention/projects/{project}/bundle")
    assert response.status_code == 200
    url = response.json()["url"]
    assert client.post(f"/v1/retention/projects/{project}/bundle").status_code == 409
    archive = client.get(url)
    assert archive.status_code == 200 and archive.headers["content-type"] == "application/zip"
    assert zipfile.ZipFile(io.BytesIO(archive.content)).testzip() is None
    actor["id"] = uuid4()
    assert client.get(url).status_code == 403
    assert client.post(f"/v1/retention/projects/{project}/bundle").status_code == 404
    assert client.get("/v1/retention").json()["objects"] == []


def test_bundle_tampering_and_item_limits_rejected(retained):
    settings, _, _, _, project, _ = retained
    client, _ = retention_api(retained)
    url = client.post(f"/v1/retention/projects/{project}/bundle").json()["url"]
    assert client.get(url[:-1] + ("A" if not url.endswith("A") else "B")).status_code == 403
    settings.retention_bundle_max_bytes = 1
    assert client.get(url).status_code == 409


def test_bundle_download_rate_limit_bounds_replay_and_fails_closed_without_redis(retained):
    _, _, _, _, project, _ = retained
    client, _ = retention_api(retained)
    url = client.post(f"/v1/retention/projects/{project}/bundle").json()["url"]
    for _ in range(6):
        assert client.get(url).status_code == 200
    assert client.get(url).status_code == 429
    client.app.state.redis_factory().fail = True
    assert client.get(url).status_code == 503
