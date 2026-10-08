"""Real PostgreSQL integration, restricted to an explicit disposable local DB.

Each test retains its random schema for inspection. No DROP/TRUNCATE is issued.
STUDIO_TEST_DATABASE_URL is never printed or passed into assertion messages.
"""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier, Event, Lock
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from pydantic import SecretStr
from sqlalchemy import event, func, inspect, select, text, update
from sqlalchemy.engine import make_url

from backend.core.database import make_engine, make_session_factory
from backend.core.errors import DomainError
from backend.models import (
    Base,
    JobStep,
    MediaArtifact,
    OutboxEvent,
    ProcessingJob,
    Project,
    User,
    Video,
    utcnow,
)
from backend.services.dispatcher import Dispatcher
from backend.services.jobs import JobService

pytestmark = pytest.mark.postgres


@pytest.fixture
def postgres_state(settings):
    __tracebackhide__ = True
    raw_url = os.environ.get("STUDIO_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("STUDIO_TEST_DATABASE_URL não foi configurada; PostgreSQL real não executado")
    try:
        url = make_url(raw_url)
    except Exception:
        pytest.fail("URL do banco de teste inválida", pytrace=False)
    if url.drivername != "postgresql+psycopg" or not (url.database or "").startswith(
        "studio_test_"
    ):
        pytest.fail("Use somente PostgreSQL descartável com nome studio_test_*", pytrace=False)
    permitted_hosts = {"localhost", "127.0.0.1", "::1"}
    if os.environ.get("STUDIO_TEST_COMPOSE") == "1":
        permitted_hosts.add("postgres")
    if url.host not in permitted_hosts:
        pytest.fail("O banco descartável deve estar em loopback local", pytrace=False)
    schema = f"studio_state_test_{uuid4().hex}"
    engine = make_engine(raw_url)

    @event.listens_for(engine, "connect")
    def isolated_search_path(connection, record):
        prior = connection.autocommit
        connection.autocommit = True
        try:
            with connection.cursor() as cursor:
                cursor.execute(f'SET search_path TO "{schema}"')
        finally:
            connection.autocommit = prior

    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
    except Exception:
        engine.dispose()
        pytest.fail(
            "Falha ao preparar schema PostgreSQL de teste; detalhes de conexão omitidos",
            pytrace=False,
        )
    configured = settings.model_copy(update={"database_url": SecretStr(raw_url)})
    try:
        yield engine, make_session_factory(engine), configured, schema
    finally:
        engine.dispose()  # Retain synthetic rows and schema; never delete user data.


def seed(sessions):
    with sessions.begin() as session:
        owner = User(local_code=f"synthetic:{uuid4()}")
        session.add(owner)
        session.flush()
        project = Project(user_id=owner.id, title="Projeto fictício PostgreSQL")
        session.add(project)
        session.flush()
        video = Video(
            project_id=project.id,
            storage_key=f"synthetic/source/{uuid4()}",
            checksum="a" * 64,
            bytes=100,
            mime_type="video/mp4",
            original_name="synthetic.mp4",
        )
        session.add(video)
        session.flush()
        return owner.id, project.id, video.id


def test_migration_matches_models_and_native_postgres_types(postgres_state):
    engine, _, _, schema = postgres_state
    with engine.connect() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), Base.metadata)
        assert not differences
        assert set(inspect(connection).get_table_names()) == set(Base.metadata.tables) | {
            "alembic_version"
        }
        column_types = dict(
            connection.execute(
                text(
                    "SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_schema=:schema AND table_name='projects'"
                ),
                {"schema": schema},
            ).all()
        )
        assert column_types["id"] == "uuid"
        assert column_types["config"] == "jsonb"
        assert column_types["created_at"] == "timestamp with time zone"


def test_accounts_migration_is_reversible_and_keeps_existing_rows(postgres_state):
    """0006 adds account columns, plans, quotas and usage; downgrade removes exactly that."""
    engine, sessions, _, _ = postgres_state
    owner, _, _ = seed(sessions)
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0005_auto_edit_workflow")
    with engine.connect() as connection:
        assert not {"plans", "user_quotas", "usage_records"} & set(inspect(connection).get_table_names())
        assert "email" not in {column["name"] for column in inspect(connection).get_columns("users")}
        assert connection.execute(text("SELECT count(*) FROM users WHERE id = :id"), {"id": owner}).scalar() == 1
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    with engine.connect() as connection:
        plans = connection.execute(text("SELECT id, storage_bytes, generative_jobs FROM plans ORDER BY id")).all()
        assert [tuple(row) for row in plans] == [("free", 5 * 1024**3, 3), ("local", None, None)]
        user = connection.execute(text("SELECT email, password_hash, role, disabled FROM users WHERE id = :id"),
                                  {"id": owner}).one()
        assert tuple(user) == (None, None, "user", False)


def test_account_security_migration_keeps_existing_accounts_confirmed_and_is_reversible(postgres_state):
    """0007 adds email confirmation, session epochs and single-use links; downgrade removes exactly
    that. Accounts that existed before stay usable: confirmed at their creation time, epoch 0."""
    from backend.models import AccountToken
    from backend.services import account_tokens

    engine, sessions, settings, _ = postgres_state
    operator, _, _ = seed(sessions)
    with sessions.begin() as session:
        person = User(local_code=f"account:{uuid4()}", email=f"pg-{uuid4().hex[:10]}@exemplo.com",
                      password_hash="scrypt$fixture", role="user")
        session.add(person)
        session.flush()
        person_id = person.id
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0006_accounts_quotas")
    with engine.connect() as connection:
        assert "account_tokens" not in set(inspect(connection).get_table_names())
        assert not {"email_verified_at", "session_epoch"} & {c["name"] for c in inspect(connection).get_columns("users")}
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    with engine.connect() as connection:
        rows = {row.id: row for row in connection.execute(
            text("SELECT id, created_at, email_verified_at, session_epoch FROM users WHERE id IN (:a, :b)"),
            {"a": operator, "b": person_id})}
        assert rows[person_id].email_verified_at == rows[person_id].created_at
        assert rows[operator].email_verified_at is None and rows[operator].session_epoch == 0
    # Links on real PostgreSQL: row lock on use, single use, cascade with the account.
    with sessions.begin() as session:
        token = account_tokens.issue(session, settings, session.get(User, person_id), "reset_password")
    with sessions.begin() as session:
        user, _ = account_tokens.consume(session, settings, "reset_password", token)
        assert user.id == person_id
    with sessions.begin() as session, pytest.raises(DomainError, match="TOKEN_INVALID"):
        account_tokens.consume(session, settings, "reset_password", token)
    with sessions.begin() as session:
        session.execute(text("DELETE FROM user_quotas WHERE user_id = :id"), {"id": person_id})
        session.execute(text("DELETE FROM users WHERE id = :id"), {"id": person_id})
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(AccountToken).where(AccountToken.user_id == person_id)) == 0


def test_two_workers_cannot_claim_the_same_job(postgres_state):
    _, sessions, settings, _ = postgres_state
    owner, project, video = seed(sessions)
    jobs = JobService(sessions, settings)
    job = jobs.create(project, video, owner, "concurrent-claim")
    start = Barrier(2)

    def claim():
        start.wait(timeout=15)
        return JobService(sessions, settings).claim(job.id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: claim(), range(2)))
    assert sum(result is not None for result in results) == 1
    with sessions() as session:
        assert session.get(ProcessingJob, job.id).attempts == 1
        assert session.scalar(select(JobStep).where(JobStep.job_id == job.id)).attempts == 1


def test_skip_locked_dispatcher_skips_a_locked_outbox_row(postgres_state):
    _, sessions, settings, _ = postgres_state
    owner, project, video = seed(sessions)
    jobs = JobService(sessions, settings)
    first = jobs.create(project, video, owner, "locked-first")
    second = jobs.create(project, video, owner, "locked-second")
    with sessions.begin() as blocking:
        locked = blocking.scalar(
            select(OutboxEvent).where(OutboxEvent.job_id == first.id).with_for_update()
        )
        dispatcher = Dispatcher(sessions, settings, lambda job_id: None)
        claimed = dispatcher.claim()
        assert claimed and claimed.event_id != locked.id and claimed.job_id == second.id
        assert dispatcher.acknowledge(claimed)
    with sessions() as session:
        assert (
            session.scalar(select(OutboxEvent).where(OutboxEvent.job_id == first.id)).status
            == "PENDING"
        )


def test_two_dispatchers_publish_distinct_jobs(postgres_state):
    _, sessions, settings, _ = postgres_state
    owner, project, video = seed(sessions)
    jobs = JobService(sessions, settings)
    expected = {
        str(jobs.create(project, video, owner, key).id) for key in ("dispatch-a", "dispatch-b")
    }
    start, mutex, sent = Barrier(2), Lock(), []

    def publish(job_id):
        with mutex:
            sent.append(job_id)

    def dispatch():
        start.wait(timeout=15)
        return Dispatcher(sessions, settings, publish).tick(limit=1)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: dispatch(), range(2)))
    assert sum(results) == 2 and set(sent) == expected and len(sent) == 2
    with sessions() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(OutboxEvent)
                .where(OutboxEvent.status == "PUBLISHED")
            )
            == 2
        )


@pytest.mark.parametrize("same_key", [True, False])
def test_concurrent_idempotency_and_owner_quota(postgres_state, same_key):
    _, sessions, settings, _ = postgres_state
    settings.max_pending_jobs = 1
    owner, project, video = seed(sessions)
    start = Barrier(2)

    def admit(index):
        start.wait(timeout=15)
        try:
            job = JobService(sessions, settings).create(
                project, video, owner, "shared" if same_key else f"request-{index}"
            )
            return job.id
        except DomainError as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(admit, range(2)))
    if same_key:
        assert results[0] == results[1] and results[0] != 429
    else:
        assert results.count(429) == 1
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ProcessingJob)) == 1
        assert session.scalar(select(func.count()).select_from(OutboxEvent)) == 1


def test_expired_postgres_worker_cannot_publish_artifact_pointer(postgres_state):
    _, sessions, settings, _ = postgres_state
    owner, project, video = seed(sessions)
    jobs = JobService(sessions, settings)
    job = jobs.create(project, video, owner, "fence-artifact")
    old = jobs.claim(job.id)
    assert jobs.checkpoint(
        job.id, old.token, {"source_metadata": {"duration_us": 1_000_000}}, progress=40
    )
    with sessions.begin() as session:
        session.execute(
            update(JobStep)
            .where(JobStep.job_id == job.id)
            .values(lease_expires_at=utcnow() - timedelta(seconds=1))
        )
    assert jobs.reconcile_expired() == 1
    with sessions.begin() as session:
        session.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == job.id)
            .values(available_at=utcnow() - timedelta(seconds=1))
        )
    new = jobs.claim(job.id)
    ref = {
        "kind": "PROXY",
        "storage_key": f"synthetic/proxy/{job.id}",
        "checksum": "b" * 64,
        "bytes": 100,
        "mime_type": "video/mp4",
    }
    assert not jobs.complete(job.id, old.token, [ref])
    assert not jobs.checkpoint(job.id, old.token, {"late": True})
    assert jobs.complete(job.id, new.token, [ref])
    with sessions() as session:
        artifacts = session.scalars(
            select(MediaArtifact).where(MediaArtifact.job_id == job.id)
        ).all()
        assert len(artifacts) == 1 and artifacts[0].storage_key == ref["storage_key"]
        assert session.get(ProcessingJob, job.id).status == "COMPLETED"


def test_waiting_for_job_lock_does_not_revive_an_expired_lease(postgres_state):
    _, sessions, settings, _ = postgres_state
    owner, project, video = seed(sessions)
    jobs = JobService(sessions, settings)
    job = jobs.create(project, video, owner, "lock-expiry")
    claim = jobs.claim(job.id)
    with sessions.begin() as session:
        session.execute(
            update(JobStep)
            .where(JobStep.job_id == job.id)
            .values(lease_expires_at=utcnow() + timedelta(seconds=0.4))
        )
    started = Event()

    def heartbeat():
        started.set()
        return jobs.heartbeat(job.id, claim.token)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with sessions.begin() as blocking:
            blocking.scalar(
                select(ProcessingJob).where(ProcessingJob.id == job.id).with_for_update()
            )
            future = pool.submit(heartbeat)
            assert started.wait(timeout=5)
            time.sleep(0.6)
        assert future.result(timeout=5) is False


def test_two_reconcilers_rearm_lost_accepted_message_once(postgres_state):
    _, sessions, settings, _ = postgres_state
    owner, project, video = seed(sessions)
    jobs = JobService(sessions, settings)
    job = jobs.create(project, video, owner, "lost-broker-delivery")
    sent = []
    assert Dispatcher(sessions, settings, sent.append).tick() == 1
    with sessions.begin() as session:
        outbox = session.scalar(select(OutboxEvent))
        original_id, original_key = outbox.id, outbox.idempotency_key
        outbox.published_at = utcnow() - timedelta(seconds=settings.broker_visibility_timeout + 1)
    start = Barrier(2)

    def reconcile():
        start.wait(timeout=15)
        return JobService(sessions, settings).reconcile_expired()

    with ThreadPoolExecutor(max_workers=2) as pool:
        counts = list(pool.map(lambda _: reconcile(), range(2)))
    assert sum(counts) == 1
    with sessions() as session:
        event = session.scalar(select(OutboxEvent))
        assert event.id == original_id and event.idempotency_key == original_key
        assert event.status == "PENDING"
        assert session.scalar(select(JobStep)).checkpoint["_dispatch_recoveries"] == 1
        assert session.get(ProcessingJob, job.id).attempts == 0
    assert Dispatcher(sessions, settings, sent.append).tick() == 1
    assert sent == [str(job.id), str(job.id)]
    assert jobs.claim(job.id).attempt == 1
    assert jobs.claim(job.id) is None


def seed_auto_edit_generation(sessions, settings, *, count=2):
    from backend.services.editorial import publish_editorial

    owner, project, video = seed(sessions)
    jobs = JobService(sessions, settings)
    parent = jobs.create(
        project,
        video,
        owner,
        "synthetic-auto-generation",
        configuration={"pipeline": "clips", "auto_edit_options": {"category": "educational"}},
    )
    candidates, artifacts = [], []
    for index in range(count):
        clip_id, revision_id, artifact_id = uuid4(), uuid4(), uuid4()
        document = {
            "start_us": index * 15_000_000,
            "end_us": (index + 1) * 15_000_000,
            "caption_style": "Bold",
            "font_size": 64,
            "caption_x": 0.5,
            "caption_y": 0.82,
            "max_words": 5,
            "crop_mode": "center",
            "zoom": 1,
            "crop_x": None,
            "crop_y": None,
            "volume": 1,
            "captions": None,
        }
        candidates.append(
            {
                "id": str(uuid4()),
                "start_us": document["start_us"],
                "end_us": document["end_us"],
                "score": 70,
                "coverage": 0.8,
                "selected": True,
                "clip_id": str(clip_id),
                "revision_id": str(revision_id),
                "artifact_id": str(artifact_id),
                "document": document,
            }
        )
        artifacts.append(
            {
                "id": str(artifact_id),
                "kind": f"CLIP_{index + 1}",
                "storage_key": f"synthetic/{artifact_id}.mp4",
                "checksum": "d" * 64,
                "bytes": 100,
                "mime_type": "video/mp4",
            }
        )
    claim = jobs.claim(parent.id)
    assert jobs.complete(
        parent.id,
        claim.token,
        artifacts,
        {"duration_us": count * 15_000_000},
        publish=lambda session, job: publish_editorial(
            session, job, {"analysis": {"candidates": candidates}}
        ),
    )
    jobs.acknowledge_cancel(parent.id, claim.token)
    return jobs, parent


def test_two_auto_edit_coordinators_admit_one_sequential_child(postgres_state):
    from backend.services.auto_edit import AutoEditCoordinator, auto_edit_view

    _, sessions, settings, _ = postgres_state
    jobs, parent = seed_auto_edit_generation(sessions, settings)
    start = Barrier(2)

    def coordinate():
        start.wait(timeout=15)
        return AutoEditCoordinator(sessions, JobService(sessions, settings), settings).tick()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: coordinate(), range(2)))
    with sessions() as session:
        children = [
            job
            for job in session.scalars(select(ProcessingJob))
            if job.configuration.get("auto_edit_parent_id") == str(parent.id)
        ]
        assert len(children) == 1
        assert (
            session.scalar(
                select(func.count())
                .select_from(OutboxEvent)
                .where(OutboxEvent.job_id == children[0].id)
            )
            == 1
        )
        assert auto_edit_view(session.get(ProcessingJob, parent.id))["status"] == "editing"
        assert children[0].configuration["expected_revision"] == 1
    assert AutoEditCoordinator(sessions, jobs, settings).tick() == 0


def test_auto_edit_cancellation_race_cannot_leave_an_unfenced_child(postgres_state):
    from backend.services.auto_edit import AutoEditCoordinator

    _, sessions, settings, _ = postgres_state
    jobs, parent = seed_auto_edit_generation(sessions, settings)
    coordinator = AutoEditCoordinator(sessions, jobs, settings)
    specification = coordinator._prepare(parent.id)
    start = Barrier(2)

    def admit():
        start.wait(timeout=15)
        try:
            coordinator._admit(specification)
        except DomainError as error:
            assert error.code == "AUTO_EDIT_CANCELLED"

    def cancel():
        start.wait(timeout=15)
        coordinator.cancel(parent.id, parent.owner_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        admitted, cancelled = pool.submit(admit), pool.submit(cancel)
        admitted.result(timeout=30)
        cancelled.result(timeout=30)
    assert coordinator.tick() == 0
    with sessions() as session:
        current = session.get(ProcessingJob, parent.id)
        assert current.status == "COMPLETED" and current.auto_edit_status == "cancelled"
        children = [
            job
            for job in session.scalars(select(ProcessingJob))
            if job.configuration.get("auto_edit_parent_id") == str(parent.id)
        ]
        assert len(children) <= 1
        assert all(
            job.status == "FAILED" and job.error_code == "CANCELLED_BY_USER" for job in children
        )


def test_auto_edit_project_tombstone_is_checked_at_admission(postgres_state):
    from backend.services.auto_edit import AutoEditCoordinator

    _, sessions, settings, _ = postgres_state
    jobs, parent = seed_auto_edit_generation(sessions, settings)
    coordinator = AutoEditCoordinator(sessions, jobs, settings)
    specification = coordinator._prepare(parent.id)
    with sessions.begin() as session:
        project = session.get(Project, parent.project_id)
        project.config = {**project.config, "deletion_pending": str(uuid4())}
    with pytest.raises(DomainError, match="DELETION_PENDING"):
        coordinator._admit(specification)
    assert coordinator.tick() == 0
    with sessions() as session:
        assert session.get(ProcessingJob, parent.id).auto_edit_status == "cancelled"
        assert session.scalar(select(func.count()).select_from(ProcessingJob)) == 1


def test_auto_edit_cancellation_requests_rollback_atomically(postgres_state, monkeypatch):
    from backend.services.auto_edit import AutoEditCoordinator

    _, sessions, settings, _ = postgres_state
    jobs, parent = seed_auto_edit_generation(sessions, settings)
    coordinator = AutoEditCoordinator(sessions, jobs, settings)
    assert coordinator.tick() == 1
    with sessions() as session:
        child = next(
            job
            for job in session.scalars(select(ProcessingJob))
            if job.configuration.get("auto_edit_parent_id") == str(parent.id)
        )
        child_id = child.id
    real_request = jobs.request_cancel_locked

    def fail_before_commit(session, child):
        real_request(session, child)
        raise RuntimeError("synthetic cancellation transaction rollback")

    monkeypatch.setattr(jobs, "request_cancel_locked", fail_before_commit)
    with pytest.raises(RuntimeError, match="synthetic cancellation"):
        coordinator.cancel(parent.id, parent.owner_id)
    with sessions() as session:
        assert session.get(ProcessingJob, parent.id).auto_edit_status == "editing"
        child = session.get(ProcessingJob, child_id)
        assert child.status == "PENDING" and not child.configuration.get("cancel_requested")
    monkeypatch.setattr(jobs, "request_cancel_locked", real_request)
    assert coordinator.cancel(parent.id, parent.owner_id)["requested"] == 1
    assert coordinator.tick() == 0
