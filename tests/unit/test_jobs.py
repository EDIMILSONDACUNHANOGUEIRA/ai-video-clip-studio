"""Durable state tests with synthetic references, not media-render validation."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update

from backend.core.errors import DomainError
from backend.models import (
    JobEvent,
    JobStep,
    MediaArtifact,
    OutboxEvent,
    ProcessingJob,
    Video,
    utcnow,
)
from backend.services.dispatcher import Dispatcher
from backend.services.jobs import JobService


@pytest.fixture
def state(application, settings, project_id):
    sessions = application.state.session_factory

    def video():
        with sessions.begin() as session:
            record = Video(
                project_id=UUID(project_id),
                storage_key=f"synthetic/source/{uuid4()}",
                checksum="a" * 64,
                bytes=100,
                mime_type="video/mp4",
                original_name="synthetic.mp4",
            )
            session.add(record)
            session.flush()
            return record.id

    service = JobService(sessions, settings)
    return sessions, service, settings, UUID(project_id), video


def create_job(state, key="synthetic-request", video_id=None):
    _, service, settings, project_id, video = state
    return service.create(project_id, video_id or video(), settings.local_user_id, key)


@pytest.mark.parametrize("failure", ["MEDIA_TIMEOUT", "JOB_TIMEOUT", "MEDIA_BINARY_UNAVAILABLE"])
def test_historical_operational_rejection_is_revalidated_only_on_new_admission(state, failure):
    sessions, service, settings, project_id, _ = state
    old = create_job(state)
    claim = service.claim(old.id)
    # Reproduce the older release: operational failures invalidated quarantine.
    assert service.fail(old.id, claim.token, failure, invalidate_video=True)
    with sessions.begin() as session:
        video = session.get(Video, old.video_id)
        video.status, video.error_code = "FAILED", failure
        preserved = (video.storage_key, video.checksum, video.bytes, dict(video.media_metadata))
    replay = service.create(project_id, old.video_id, settings.local_user_id, "synthetic-request")
    assert replay.id == old.id and replay.status == "FAILED"
    with sessions() as session:
        assert session.get(Video, old.video_id).status == "FAILED"

    retry = service.create(
        project_id, old.video_id, settings.local_user_id, "explicit-retry-old-timeout"
    )
    assert retry.id != old.id and retry.status == "PENDING"
    with sessions() as session:
        video = session.get(Video, old.video_id)
        assert video.status == "QUARANTINED" and video.error_code is None
        assert video.duration_us is None
        assert (
            video.storage_key,
            video.checksum,
            video.bytes,
            dict(video.media_metadata),
        ) == preserved
        historical = session.get(ProcessingJob, old.id)
        assert historical.status == "FAILED" and historical.error_code == failure


@pytest.mark.parametrize(
    "failure", ["MEDIA_SIGNATURE_INVALID", "MEDIA_PROBE_FAILED", "SOURCE_INTEGRITY"]
)
def test_historical_content_rejection_cannot_be_readmitted(state, failure):
    sessions, service, settings, project_id, _ = state
    old = create_job(state)
    claim = service.claim(old.id)
    assert service.fail(old.id, claim.token, failure)
    with pytest.raises(DomainError) as rejected:
        service.create(project_id, old.video_id, settings.local_user_id, "retry-invalid-media")
    assert rejected.value.code == "VIDEO_NOT_PROCESSABLE"
    with sessions() as session:
        video = session.get(Video, old.video_id)
        assert video.status == "FAILED" and video.error_code == failure
        assert session.scalar(select(func.count()).select_from(ProcessingJob)) == 1


def test_quota_rejection_does_not_reset_historical_timeout_source(state):
    sessions, service, settings, project_id, _ = state
    old = create_job(state)
    claim = service.claim(old.id)
    assert service.fail(old.id, claim.token, "MEDIA_TIMEOUT", invalidate_video=True)
    with sessions.begin() as session:
        video = session.get(Video, old.video_id)
        video.status, video.error_code = "FAILED", "MEDIA_TIMEOUT"
    settings.max_pending_jobs = 1
    create_job(state, "occupy-quota")
    with pytest.raises(DomainError) as rejected:
        service.create(project_id, old.video_id, settings.local_user_id, "retry-with-full-quota")
    assert rejected.value.code == "JOB_QUOTA_EXCEEDED"
    with sessions() as session:
        video = session.get(Video, old.video_id)
        assert video.status == "FAILED" and video.error_code == "MEDIA_TIMEOUT"


def make_due(sessions, job_id):
    with sessions.begin() as session:
        session.execute(
            update(ProcessingJob)
            .where(ProcessingJob.id == job_id)
            .values(
                available_at=utcnow() - timedelta(seconds=1),
            )
        )
        session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.job_id == job_id)
            .values(
                next_attempt_at=utcnow() - timedelta(seconds=1),
            )
        )


def artifact(job_id):
    return {
        "kind": "PROXY",
        "storage_key": f"synthetic/proxy/{job_id}",
        "checksum": "b" * 64,
        "bytes": 100,
        "mime_type": "video/mp4",
        "metadata_json": {"synthetic": True},
    }


def test_duplicate_claim_and_wrong_token_have_no_side_effects(state):
    sessions, service, settings, *_ = state
    job = create_job(state)
    claim = service.claim(job.id)
    assert claim and claim.attempt == 1
    assert service.claim(job.id) is None
    assert not service.heartbeat(job.id, uuid4())
    assert not service.checkpoint(job.id, uuid4(), {"unexpected": True}, progress=90)
    assert not service.fail(job.id, uuid4(), "WRONG_TOKEN")
    assert service.heartbeat(job.id, claim.token)
    assert service.get(job.id, settings.local_user_id).progress == 0
    with sessions() as session:
        step = session.scalar(select(JobStep).where(JobStep.job_id == job.id))
        assert step.checkpoint == {} and step.attempts == 1 and step.lease_token == claim.token


def test_expired_lease_is_recovered_and_old_worker_is_fenced(state):
    sessions, service, settings, *_ = state
    job = create_job(state)
    old = service.claim(job.id)
    assert service.checkpoint(job.id, old.token, {"checkpoint_version": 1}, progress=20)
    with sessions.begin() as session:
        session.execute(
            update(JobStep)
            .where(JobStep.job_id == job.id)
            .values(
                lease_expires_at=utcnow() - timedelta(seconds=1),
            )
        )
    assert not service.heartbeat(job.id, old.token)
    assert service.reconcile_expired() == 1
    assert service.reconcile_expired() == 0
    assert not service.complete(job.id, old.token, [artifact(job.id)], {"duration_us": 1_000_000})
    assert service.get(job.id, settings.local_user_id).status == "PENDING"
    make_due(sessions, job.id)
    new = service.claim(job.id)
    assert new.token != old.token and new.attempt == 2
    assert new.checkpoint == {"checkpoint_version": 1}
    assert not service.checkpoint(job.id, old.token, {"late_write": True}, progress=90)
    assert service.complete(job.id, new.token, [artifact(job.id)], {"duration_us": 1_000_000})
    with sessions() as session:
        assert session.scalar(select(JobStep).where(JobStep.job_id == job.id)).checkpoint == {
            "checkpoint_version": 1,
            "duration_us": 1_000_000,
        }


@pytest.mark.parametrize("recovery", [False, True])
def test_attempt_budget_produces_terminal_failure(state, recovery):
    sessions, service, settings, *_ = state
    job = create_job(state)
    for attempt in range(1, settings.max_job_attempts + 1):
        claim = service.claim(job.id)
        assert claim and claim.attempt == attempt
        if recovery:
            with sessions.begin() as session:
                session.execute(
                    update(JobStep)
                    .where(JobStep.job_id == job.id)
                    .values(
                        lease_expires_at=utcnow() - timedelta(seconds=1),
                    )
                )
            assert service.reconcile_expired() == 1
        else:
            assert service.fail(job.id, claim.token, "TEMPORARY_FAILURE", retryable=True)
        make_due(sessions, job.id)
    record = service.get(job.id, settings.local_user_id)
    assert record.status == "FAILED" and record.attempts == settings.max_job_attempts
    assert service.claim(job.id) is None
    with sessions() as session:
        events = session.scalars(
            select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.sequence)
        ).all()
        assert [event.sequence for event in events] == list(range(1, len(events) + 1))
        assert events[-1].kind == "FAILED"


def test_idempotency_conflict_and_quota_allow_exact_replay(state):
    sessions, service, settings, project_id, video = state
    settings.max_pending_jobs = 1
    original_video = video()
    job = create_job(state, video_id=original_video)
    assert (
        service.create(project_id, original_video, settings.local_user_id, "synthetic-request").id
        == job.id
    )
    with pytest.raises(DomainError) as conflict:
        service.create(project_id, video(), settings.local_user_id, "synthetic-request")
    assert conflict.value.status_code == 409
    with pytest.raises(DomainError) as quota:
        create_job(state, "second-request")
    assert quota.value.status_code == 429
    with pytest.raises(DomainError) as denied:
        service.get(job.id, uuid4())
    assert denied.value.status_code == 404
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(ProcessingJob)) == 1
        assert session.scalar(select(func.count()).select_from(OutboxEvent)) == 1


def test_broker_failure_retains_outbox_and_retry_publishes_only_uuid(state):
    sessions, _, settings, *_ = state
    job = create_job(state)

    def unavailable(job_id):
        raise ConnectionError("synthetic broker diagnostic that must not be persisted")

    dispatcher = Dispatcher(sessions, settings, unavailable)
    assert dispatcher.tick() == 0
    with sessions() as session:
        record = session.scalar(select(OutboxEvent))
        assert record.status == "PENDING" and record.attempts == 1
        assert record.last_error_code == "BROKER_UNAVAILABLE"
        assert record.next_attempt_at > utcnow()
        assert record.claim_token is None and record.lease_expires_at is None
    make_due(sessions, job.id)
    sent = []
    assert Dispatcher(sessions, settings, sent.append).tick() == 1
    assert sent == [str(job.id)] and UUID(sent[0]) == job.id
    assert Dispatcher(sessions, settings, sent.append).tick() == 0


def test_expired_outbox_token_cannot_acknowledge_new_claim(state):
    sessions, _, settings, *_ = state
    create_job(state)
    dispatcher = Dispatcher(sessions, settings, lambda job_id: None)
    old = dispatcher.claim()
    with sessions.begin() as session:
        session.execute(
            update(OutboxEvent)
            .where(OutboxEvent.id == old.event_id)
            .values(
                lease_expires_at=utcnow() - timedelta(seconds=1),
            )
        )
    new = dispatcher.claim()
    assert new.event_id == old.event_id and new.token != old.token
    assert not dispatcher.acknowledge(old) and not dispatcher.reject(old)
    assert dispatcher.acknowledge(new)


def test_completion_requires_artifacts_and_valid_duration_atomically(state):
    sessions, service, settings, *_ = state
    job = create_job(state)
    claim = service.claim(job.id)
    with pytest.raises(DomainError) as absent:
        service.complete(job.id, claim.token, [], {"duration_us": 1_000_000})
    assert absent.value.code == "MISSING_ARTIFACTS"
    with pytest.raises(DomainError) as duration:
        service.complete(job.id, claim.token, [artifact(job.id)], {"duration_us": -1})
    assert duration.value.code == "INVALID_MEDIA_METADATA"
    assert service.get(job.id, settings.local_user_id).status == "ANALYZING"
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(MediaArtifact)) == 0
        assert session.get(Video, job.video_id).status == "QUARANTINED"
    assert service.complete(
        job.id, claim.token, [artifact(job.id)], {"source_metadata": {"duration_us": 1_000_000}}
    )
    with sessions() as session:
        assert session.get(Video, job.video_id).status == "READY"
        assert session.get(Video, job.video_id).duration_us == 1_000_000
        assert session.scalar(select(func.count()).select_from(MediaArtifact)) == 1


def test_progress_is_monotonic_and_failure_does_not_affect_unrelated_job(state):
    sessions, service, settings, *_ = state
    first, second = create_job(state, "first"), create_job(state, "second")
    first_claim, second_claim = service.claim(first.id), service.claim(second.id)
    assert service.checkpoint(second.id, second_claim.token, {"phase": "extract"}, progress=50)
    assert service.checkpoint(second.id, second_claim.token, {"phase": "probe"}, progress=20)
    assert service.fail(
        first.id, first_claim.token, "INVALID_MEDIA", error_message="synthetic private detail"
    )
    assert service.get(first.id, settings.local_user_id).status == "FAILED"
    unaffected = service.get(second.id, settings.local_user_id)
    assert unaffected.status == "ANALYZING" and unaffected.progress == 50
    assert service.heartbeat(second.id, second_claim.token)
    assert (
        "synthetic private detail"
        not in service.get(first.id, settings.local_user_id).error_message
    )
    with sessions() as session:
        assert session.get(Video, second.video_id).status == "QUARANTINED"


def age_publication(sessions, job_id, settings):
    with sessions.begin() as session:
        session.execute(
            update(OutboxEvent)
            .where(
                OutboxEvent.job_id == job_id,
                OutboxEvent.status == "PUBLISHED",
            )
            .values(
                published_at=utcnow() - timedelta(seconds=settings.broker_visibility_timeout + 1)
            )
        )


def test_lost_accepted_message_is_rearmed_once_with_same_idempotency_key(state):
    sessions, service, settings, *_ = state
    job = create_job(state)
    sent = []
    dispatcher = Dispatcher(sessions, settings, sent.append)
    assert dispatcher.tick() == 1
    assert service.reconcile_expired() == 0  # Accepted delivery still has its visibility window.
    with sessions() as session:
        original = session.scalar(select(OutboxEvent))
        original_id, original_key = original.id, original.idempotency_key
    age_publication(sessions, job.id, settings)
    assert service.reconcile_expired() == 1
    assert service.reconcile_expired() == 0  # Rearmed PENDING event is not recovered again.
    with sessions() as session:
        event = session.scalar(select(OutboxEvent))
        assert event.id == original_id and event.idempotency_key == original_key
        assert event.status == "PENDING" and event.published_at is None
        assert session.get(ProcessingJob, job.id).attempts == 0
        assert session.scalar(select(JobStep)).checkpoint["_dispatch_recoveries"] == 1
    assert dispatcher.tick() == 1
    assert sent == [str(job.id), str(job.id)]
    claim = service.claim(job.id)
    assert claim and claim.attempt == 1
    assert service.claim(job.id) is None


def test_lost_accepted_delivery_recovery_is_bounded_without_rejecting_source(state):
    sessions, service, settings, *_ = state
    job = create_job(state)
    sent = []
    dispatcher = Dispatcher(sessions, settings, sent.append)
    assert dispatcher.tick() == 1
    for expected_recovery in range(1, settings.max_job_attempts + 1):
        age_publication(sessions, job.id, settings)
        assert dispatcher.tick() == 1
        with sessions() as session:
            assert (
                session.scalar(select(JobStep)).checkpoint["_dispatch_recoveries"]
                == expected_recovery
            )
    age_publication(sessions, job.id, settings)
    assert dispatcher.tick() == 0
    assert service.get(job.id, settings.local_user_id).error_code == "BROKER_DELIVERY_EXHAUSTED"
    assert service.get(job.id, settings.local_user_id).status == "FAILED"
    assert len(sent) == settings.max_job_attempts + 1
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(OutboxEvent)) == 1
        assert session.get(Video, job.video_id).status == "QUARANTINED"


def test_failed_broker_publications_do_not_spend_lost_delivery_budget(state):
    sessions, service, settings, *_ = state
    job = create_job(state)

    def unavailable(job_id):
        raise ConnectionError("synthetic unavailable broker")

    for _ in range(settings.max_job_attempts + 1):
        make_due(sessions, job.id)
        assert Dispatcher(sessions, settings, unavailable).tick() == 0
    make_due(sessions, job.id)
    assert Dispatcher(sessions, settings, lambda job_id: None).tick() == 1
    age_publication(sessions, job.id, settings)
    assert service.reconcile_expired() == 1
    assert service.get(job.id, settings.local_user_id).status == "PENDING"
    with sessions() as session:
        assert session.scalar(select(OutboxEvent)).attempts > settings.max_job_attempts
        assert session.scalar(select(JobStep)).checkpoint["_dispatch_recoveries"] == 1


@pytest.mark.parametrize("latest_state", ["PENDING", "CLAIMED"])
def test_delivery_recovery_ignores_newer_unpublished_outbox(state, latest_state):
    sessions, service, settings, *_ = state
    job = create_job(state)
    dispatcher = Dispatcher(sessions, settings, lambda job_id: None)
    assert dispatcher.tick() == 1
    claim = service.claim(job.id)
    assert service.fail(job.id, claim.token, "TRANSIENT", retryable=True)
    age_publication(sessions, job.id, settings)
    if latest_state == "CLAIMED":
        make_due(sessions, job.id)
        assert dispatcher.claim() is not None
    assert service.reconcile_expired() == 0
    with sessions() as session:
        step = session.scalar(select(JobStep))
        assert "_dispatch_recoveries" not in step.checkpoint
        assert session.scalar(select(func.count()).select_from(OutboxEvent)) == 2


@pytest.mark.parametrize("step_status", ["RUNNING", "COMPLETED"])
def test_delivery_recovery_never_replaces_running_or_completed_step(state, step_status):
    sessions, service, settings, *_ = state
    job = create_job(state)
    assert Dispatcher(sessions, settings, lambda job_id: None).tick() == 1
    claim = service.claim(job.id)
    if step_status == "COMPLETED":
        assert service.complete(job.id, claim.token, [artifact(job.id)], {"duration_us": 1_000_000})
    age_publication(sessions, job.id, settings)
    # Exercise the step guard even if an inconsistent legacy job were PENDING.
    with sessions.begin() as session:
        session.execute(
            update(ProcessingJob).where(ProcessingJob.id == job.id).values(status="PENDING")
        )
    assert service.reconcile_pending_delivery() == 0
    with sessions() as session:
        assert session.scalar(select(JobStep)).status == step_status
        assert session.scalar(select(OutboxEvent)).status == "PUBLISHED"
