"""Real DB and worker publication fencing with explicitly fake media checks."""

import hashlib
from pathlib import Path
from uuid import UUID

import pytest
import test_editorial
from sqlalchemy import func, select

from backend.models import Clip, ClipRevision, MediaArtifact, ProcessingJob
from backend.schemas.advanced_quality import ProfessionalQualityReport, QualityCheck
from backend.schemas.output import OUTPUT_SIZES
from backend.services.editorial import publish_editorial
from storage import LocalStorageProvider
from workers.advanced import pipeline
from workers.rendering.clips import ClipRenderer
from workers.rendering.edl import edit_decision_list
from workers.tasks import processing


@pytest.mark.parametrize("output_format", list(OUTPUT_SIZES))
def test_failed_quality_rerender_preserves_previous_revision_and_publishes_nothing(
    application, client, auth, project_id, mp4_header, monkeypatch, output_format
):
    job, claim, data, artifact, clip_id, video_id = test_editorial.seeded(
        client, auth, project_id, mp4_header, application
    )
    previous = application.state.storage.resolve(artifact["storage_key"])
    previous.parent.mkdir(parents=True, exist_ok=True)
    previous.write_bytes(b"explicit fake previous exported media")
    artifact["checksum"] = hashlib.sha256(previous.read_bytes()).hexdigest()
    artifact["bytes"] = previous.stat().st_size
    assert application.state.jobs.complete(
        UUID(job["id"]),
        claim.token,
        [artifact],
        {"source_metadata": {"duration_us": 30_000_000, "has_audio": True}},
        publish=lambda session, row: publish_editorial(session, row, data),
    )
    before = client.get(f"/v1/clips/{clip_id}", headers=auth).json()
    updated = client.patch(
        f"/v1/clips/{clip_id}",
        headers=auth,
        json=before["document"] | {"expected_revision": 1, "advanced": {"quality_review": True},
                                  "output_format": output_format},
    )
    assert updated.status_code == 200, updated.text
    revision_two = client.get(f"/v1/clips/{clip_id}/revisions/2", headers=auth).json()
    queued = client.post(
        f"/v1/clips/{clip_id}/renders",
        headers=auth | {"Idempotency-Key": "quality-failure-retains-previous"},
    )
    assert queued.status_code == 202, queued.text
    calls = []

    def render(self, source, destination, **options):
        # Stub media encoder only; editorial/pipeline/worker/DB remain actual.
        calls.append(options)
        destination.write_bytes(b"explicit fake invalid new export")
        edl = edit_decision_list(options["start_us"], options["end_us"], None)
        return {
            "path": str(destination),
            "output_duration_us": edl["output_duration_us"],
            "edit_decision_list": edl,
            "caption_paths": {},
        }

    def quality(self, path, **options):
        assert Path(path).read_bytes() == b"explicit fake invalid new export"
        assert options["expected_size"] == OUTPUT_SIZES[output_format]
        return ProfessionalQualityReport(
            status="FAIL",
            decoded=False,
            checks=[
                QualityCheck(code="FIXTURE_DECODE_FAILED", status="FAIL", message="Falha simulada.")
            ],
        )

    def forbidden_publication(*args, **kwargs):
        raise AssertionError("Quality failure must precede artifact storage publication")

    monkeypatch.setattr(ClipRenderer, "render_clip", render)
    monkeypatch.setattr(pipeline.QualityAgent, "run", quality)
    monkeypatch.setattr(LocalStorageProvider, "copy_from", forbidden_publication)
    processing.process_job(
        queued.json()["id"],
        application.state.settings,
        session_factory=application.state.session_factory,
    )
    assert len(calls) == 1
    with application.state.session_factory() as session:
        failed = session.get(ProcessingJob, UUID(queued.json()["id"]))
        assert failed.status == "FAILED" and failed.error_code == "PROFESSIONAL_QUALITY_REJECTED"
        assert session.scalar(select(func.count()).select_from(MediaArtifact)) == 1
        assert session.scalar(select(func.count()).select_from(ClipRevision)) == 2
        assert session.get(Clip, clip_id).current_revision == 2
    assert hashlib.sha256(previous.read_bytes()).hexdigest() == artifact["checksum"]
    assert client.get(f"/v1/clips/{clip_id}/revisions/1", headers=auth).json() == before
    assert client.get(f"/v1/clips/{clip_id}/revisions/2", headers=auth).json() == revision_two
