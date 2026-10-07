"""Database outages must remain recoverable without leaking exception details."""

import hashlib
from uuid import UUID

import pytest
from sqlalchemy import select

from backend.models import JobStep, ProcessingJob, Video
from workers.rendering.media import MediaAbort, MediaError
from workers.tasks import processing


def enqueue(client, auth, project_id, mp4_header):
    video = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        data={"authorized": "true"},
        files={"file": ("synthetic.mp4", mp4_header, "video/mp4")},
    ).json()
    job = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        headers=auth | {"Idempotency-Key": "worker-outage"},
        json={"video_id": video["id"]},
    ).json()
    return UUID(job["id"]), UUID(video["id"])


def test_claim_database_outage_does_not_escape_to_task_logger(
    application, client, auth, project_id, mp4_header, monkeypatch, caplog
):
    job_id, _ = enqueue(client, auth, project_id, mp4_header)
    detail = "synthetic-private-database-detail"

    def unavailable(*args, **kwargs):
        raise RuntimeError(detail)

    monkeypatch.setattr(processing.JobService, "claim", unavailable)
    processing.process_job(
        job_id, application.state.settings, session_factory=application.state.session_factory
    )
    with application.state.session_factory() as session:
        assert session.get(ProcessingJob, job_id).status == "PENDING"
    assert detail not in caplog.text


def test_failure_persistence_outage_retains_lease_for_reconciliation(
    application, client, auth, project_id, mp4_header, monkeypatch, caplog
):
    job_id, video_id = enqueue(client, auth, project_id, mp4_header)
    with application.state.session_factory() as session:
        source = application.state.storage.resolve(session.get(Video, video_id).storage_key)
    source.write_bytes(b"synthetic tamper: trigger media integrity error")
    detail = "synthetic-private-failure-persistence-detail"

    def unavailable(*args, **kwargs):
        raise RuntimeError(detail)

    monkeypatch.setattr(processing.JobService, "fail", unavailable)
    processing.process_job(
        job_id, application.state.settings, session_factory=application.state.session_factory
    )
    with application.state.session_factory() as session:
        assert session.get(ProcessingJob, job_id).status == "ANALYZING"
        step = session.scalar(select(JobStep).where(JobStep.job_id == job_id))
        assert step.status == "RUNNING" and step.lease_token is not None
    assert detail not in caplog.text


def test_slow_last_copy_cannot_publish_after_job_budget(
    application, client, auth, project_id, mp4_header, monkeypatch
):
    from backend.models import MediaArtifact
    from storage import LocalStorageProvider

    job_id, video_id = enqueue(client, auth, project_id, mp4_header)
    clock = [100.0]
    monkeypatch.setattr(processing.time, "monotonic", lambda: clock[0])

    def prepare(self, source, workspace, progress=None):
        output = workspace / "fixture.mp4"
        output.write_bytes(b"fictitious proxy fixture")
        return {
            "source_metadata": {"duration_us": 1_000_000},
            "timeline": {},
            "artifacts": [
                {"kind": "proxy", "path": str(output), "mime_type": "video/mp4", "metadata": {}}
            ],
        }

    monkeypatch.setattr(processing.MediaPipeline, "prepare", prepare)
    original_copy = LocalStorageProvider.copy_from

    def slow_copy(self, key, path, max_bytes):
        result = original_copy(self, key, path, max_bytes)
        clock[0] += application.state.settings.execution_timeout + 1
        return result

    monkeypatch.setattr(LocalStorageProvider, "copy_from", slow_copy)
    processing.process_job(
        job_id, application.state.settings, session_factory=application.state.session_factory
    )
    with application.state.session_factory() as session:
        job = session.get(ProcessingJob, job_id)
        assert job.status == "FAILED" and job.error_code == "JOB_TIMEOUT"
        assert session.scalar(select(MediaArtifact).where(MediaArtifact.job_id == job_id)) is None
        assert session.get(Video, video_id).duration_us is None


@pytest.mark.parametrize("failure", ["media_timeout", "JOB_TIMEOUT", "media_binary_unavailable"])
def test_operational_preparation_failure_preserves_source_and_allows_new_request(
    application, client, auth, project_id, mp4_header, monkeypatch, failure
):
    """A CPU deadline or missing binary is not evidence of corrupt input media."""
    from backend.models import MediaArtifact

    job_id, video_id = enqueue(client, auth, project_id, mp4_header)
    with application.state.session_factory() as session:
        video = session.get(Video, video_id)
        source = application.state.storage.resolve(video.storage_key)
        expected_hash = video.checksum

    def interrupted(self, source, workspace, progress=None):
        error = MediaAbort if failure == "JOB_TIMEOUT" else MediaError
        raise error(failure, "Fictitious operational interruption")

    monkeypatch.setattr(processing.MediaPipeline, "prepare", interrupted)
    processing.process_job(
        job_id, application.state.settings, session_factory=application.state.session_factory
    )
    with application.state.session_factory() as session:
        job = session.get(ProcessingJob, job_id)
        assert job.status == "FAILED" and job.error_code == failure.upper()
        video = session.get(Video, video_id)
        assert video.status == "QUARANTINED" and video.error_code is None
        assert video.duration_us is None  # No false READY publication after timeout.
        assert hashlib.sha256(source.read_bytes()).hexdigest() == expected_hash
        assert session.scalar(select(MediaArtifact).where(MediaArtifact.job_id == job_id)) is None

    retry = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        headers=auth | {"Idempotency-Key": "explicit-retry-after-operational-failure"},
        json={"video_id": str(video_id)},
    )
    assert retry.status_code == 202
    assert retry.json()["status"] == "PENDING"
    assert retry.json()["id"] != str(job_id)


@pytest.mark.parametrize(
    "failure", ["media_signature_invalid", "media_probe_failed", "media_decode_failed"]
)
def test_invalid_media_stays_rejected_after_preparation_failure(
    application, client, auth, project_id, mp4_header, monkeypatch, failure
):
    job_id, video_id = enqueue(client, auth, project_id, mp4_header)

    def rejected(self, source, workspace, progress=None):
        raise MediaError(failure, "Fictitious invalid media")

    monkeypatch.setattr(processing.MediaPipeline, "prepare", rejected)
    processing.process_job(
        job_id, application.state.settings, session_factory=application.state.session_factory
    )
    with application.state.session_factory() as session:
        video = session.get(Video, video_id)
        assert video.status == "FAILED" and video.error_code == failure.upper()
        assert application.state.storage.resolve(video.storage_key).read_bytes() == mp4_header

    retry = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        headers=auth | {"Idempotency-Key": "retry-corrupt-media-must-not-bypass-validation"},
        json={"video_id": str(video_id)},
    )
    assert retry.status_code == 409
    assert retry.json()["error"]["code"] == "VIDEO_NOT_PROCESSABLE"


def test_preparation_progress_is_visible_but_not_complete_before_validation(
    application, client, auth, project_id, mp4_header, monkeypatch
):
    job_id, video_id = enqueue(client, auth, project_id, mp4_header)
    observed = []
    settings = application.state.settings
    clock = [100.0]
    monkeypatch.setattr(processing.time, "monotonic", lambda: clock[0])

    def prepare(self, source, workspace, progress=None):
        for phase in (
            "source_validation",
            "audio",
            "audio_validation",
            "proxy",
            "proxy_validation",
        ):
            for ratio in (0, 0.5, 1):
                clock[0] += 2
                progress(
                    {
                        "phase": phase,
                        "duration_us": 500_000_000,
                        "processed_us": int(500_000_000 * ratio),
                        "complete": ratio == 1,
                    }
                )
                with application.state.session_factory() as session:
                    job = session.get(ProcessingJob, job_id)
                    observed.append((job.stage, job.progress, job.status))
        raise MediaError("media_decode_failed", "Fictitious invalid final proxy")

    monkeypatch.setattr(processing.MediaPipeline, "prepare", prepare)
    processing.process_job(job_id, settings, session_factory=application.state.session_factory)
    assert {stage for stage, _, _ in observed} == {
        "SOURCE_VALIDATION",
        "AUDIO_EXTRACTION",
        "AUDIO_VALIDATION",
        "PROXY_ENCODING",
        "PROXY_VALIDATION",
    }
    percentages = [percent for _, percent, _ in observed]
    assert percentages == sorted(percentages)
    assert max(percentages) == 99
    assert all(status != "COMPLETED" for _, _, status in observed)
    with application.state.session_factory() as session:
        assert session.get(ProcessingJob, job_id).status == "FAILED"
        assert session.get(Video, video_id).status == "FAILED"
