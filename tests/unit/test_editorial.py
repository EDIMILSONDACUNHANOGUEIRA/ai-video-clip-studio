"""Publication must be atomic, owned and fenced; edits retain old revisions."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from backend.models import Clip, ClipRevision, MediaArtifact, ProcessingJob, Transcript, Video
from backend.services.editorial import publish_editorial
from workers.tasks.editorial import caption_entries_for_interval


@pytest.mark.parametrize(
    "change",
    [
        {"caption_x": 0},
        {"caption_y": 1},
        {
            "captions": [
                {"start_us": 2_000_000, "end_us": 3_000_000, "text": "Depois"},
                {"start_us": 0, "end_us": 1_000_000, "text": "Antes"},
            ]
        },
    ],
)
def test_invalid_editor_controls_are_rejected_before_persistence(change):
    from pydantic import ValidationError

    from backend.schemas.api import RevisionDocument

    with pytest.raises(ValidationError):
        RevisionDocument(expected_revision=1, start_us=0, end_us=15_000_000, **change)


def test_long_transcript_is_filtered_without_changing_word_timing():
    words = [
        {"start_us": i * 500_000, "end_us": (i + 1) * 500_000, "text": "fixture"}
        for i in range(6000)
    ]
    chosen = caption_entries_for_interval(words, 1_000_000_000, 1_015_000_000)
    assert len(chosen) == 30
    assert chosen[0]["start_us"] == 1_000_000_000
    assert chosen[-1]["end_us"] == 1_015_000_000
    assert len(words) == 6000 and chosen[0] is words[2000]


def test_manual_revision_keeps_internal_package_and_manual_captions(client,auth,project_id,mp4_header,application):
    job,claim,data,artifact,clip_id,_=seeded(client,auth,project_id,mp4_header,application)
    from backend.schemas.api import RevisionDocument
    from backend.services.editorial import save_revision
    assert application.state.jobs.complete(UUID(job["id"]),claim.token,[artifact],
        {"duration_us":30_000_000},publish=lambda s,j:publish_editorial(s,j,data))
    marker={"version":"category-packages-v1","category":"podcast","settings":{"caption_style":"Hormozi"}}
    with application.state.session_factory.begin() as session:
        row=session.scalar(select(ClipRevision).where(ClipRevision.clip_id==clip_id))
        row.document={**row.document,"__category_package":marker}
        clip=session.get(Clip,clip_id)
        saved=save_revision(session,clip,RevisionDocument(expected_revision=1,start_us=0,end_us=15_000_000,caption_style="Caixa",font_size=52,max_words=3))
        assert "__category_package" not in saved["document"]
        revision=session.scalar(select(ClipRevision).where(ClipRevision.clip_id==clip_id,ClipRevision.revision==2))
        assert revision.document["__category_package"]==marker
        assert revision.document["caption_style"]=="Caixa" and revision.document["max_words"]==3


def seeded(client, auth, project_id, mp4_header, application):
    video = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        files={"file": ("synthetic.mp4", mp4_header, "video/mp4")},
        data={"authorized": "true"},
    ).json()
    job = client.post(
        f"/v1/projects/{project_id}/processing-jobs",
        headers=auth | {"Idempotency-Key": "editorial"},
        json={"video_id": video["id"], "pipeline": "clips"},
    ).json()
    claim = application.state.jobs.claim(UUID(job["id"]))
    candidate_id, clip_id, revision_id, artifact_id = [uuid4() for _ in range(4)]
    document = {
        "start_us": 0,
        "end_us": 15_000_000,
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
    data = {
        "transcript": {
            "status": "COMPLETED",
            "text": "Fictitious fixture",
            "language": "en",
            "segments": [
                {
                    "start_us": 0,
                    "end_us": 1_000_000,
                    "text": "Fixture",
                    "words": [{"start_us": 0, "end_us": 500_000, "text": "Fixture"}],
                }
            ],
        },
        "analysis": {
            "candidates": [
                {
                    "id": str(candidate_id),
                    "start_us": 0,
                    "end_us": 15_000_000,
                    "score": 70,
                    "coverage": 0.8,
                    "selected": True,
                    "clip_id": str(clip_id),
                    "revision_id": str(revision_id),
                    "artifact_id": str(artifact_id),
                    "document": document,
                }
            ]
        },
    }
    artifact = {
        "id": str(artifact_id),
        "kind": "CLIP_1",
        "storage_key": f"test/{artifact_id}.mp4",
        "checksum": "a" * 64,
        "bytes": 100,
        "mime_type": "video/mp4",
    }
    return job, claim, data, artifact, clip_id, video["id"]


def test_publication_rollback_and_fence(client, auth, project_id, mp4_header, application):
    job, claim, data, artifact, _, video_id = seeded(
        client, auth, project_id, mp4_header, application
    )
    service = application.state.jobs
    assert not service.complete(
        UUID(job["id"]),
        uuid4(),
        [artifact],
        {"duration_us": 30_000_000},
        publish=lambda s, j: publish_editorial(s, j, data),
    )

    def broken(session, row):
        publish_editorial(session, row, data)
        raise RuntimeError("synthetic rollback")

    with pytest.raises(RuntimeError, match="synthetic rollback"):
        service.complete(
            UUID(job["id"]), claim.token, [artifact], {"duration_us": 30_000_000}, publish=broken
        )
    with application.state.session_factory() as session:
        for model in (Transcript, Clip, ClipRevision, MediaArtifact):
            assert session.scalar(select(func.count()).select_from(model)) == 0
        assert session.get(Video, UUID(video_id)).duration_us is None
        assert session.get(ProcessingJob, UUID(job["id"])).status != "COMPLETED"


def test_editorial_api_immutable_revision_and_conflict(
    client, auth, project_id, mp4_header, application
):
    job, claim, data, artifact, clip_id, _ = seeded(
        client, auth, project_id, mp4_header, application
    )
    assert application.state.jobs.complete(
        UUID(job["id"]),
        claim.token,
        [artifact],
        {"duration_us": 30_000_000, "outcome": "rendered", "clip_count": 1},
        publish=lambda s, j: publish_editorial(s, j, data),
    )
    assert client.get(f"/v1/projects/{project_id}/jobs", headers=auth).json()[0]["clip_count"] == 1
    before = client.get(f"/v1/clips/{clip_id}", headers=auth).json()
    assert before["score_scope"] == "original_selection"
    body = before["document"] | {
        "expected_revision": 1,
        "crop_x": 0,
        "captions": [
            {
                "start_us": 0,
                "end_us": 1_000_000,
                "text": "Texto editado",
                "timestamp_source": "asr_word",
            }
        ],
    }
    edited = client.patch(f"/v1/clips/{clip_id}", headers=auth, json=body)
    assert edited.status_code == 200
    assert edited.json()["revision"] == 2 and edited.json()["artifacts"] == []
    assert edited.json()["document"]["captions"][0]["timestamp_source"] == "manual"
    assert edited.json()["document"]["crop_x"] == 0
    assert client.get(f"/v1/clips/{clip_id}/revisions/1", headers=auth).json() == before
    assert client.patch(f"/v1/clips/{clip_id}", headers=auth, json=body).status_code == 409
    assert (
        client.get(f"/v1/jobs/{job['id']}/transcript", headers=auth).json()["language_probability"]
        is None
    )
    assert client.get(f"/v1/clips/{uuid4()}", headers=auth).status_code == 404
    assert client.get(f"/v1/projects/{uuid4()}/jobs", headers=auth).status_code == 404
    assert client.get(f"/v1/clips/{clip_id}").status_code == 401
    queued = client.post(
        f"/v1/clips/{clip_id}/renders", headers=auth | {"Idempotency-Key": "render-rev-2"}
    )
    assert queued.status_code == 202 and queued.json()["scope"] == "render"


def test_pipeline_configuration_is_part_of_idempotency(client, auth, project_id, mp4_header):
    video = client.post(
        f"/v1/projects/{project_id}/videos",
        headers=auth,
        files={"file": ("synthetic.mp4", mp4_header, "video/mp4")},
        data={"authorized": "true"},
    ).json()
    route = f"/v1/projects/{project_id}/processing-jobs"
    headers = auth | {"Idempotency-Key": "same-config"}
    body = {"video_id": video["id"], "pipeline": "transcription", "language": "en"}
    first = client.post(route, headers=headers, json=body)
    assert first.status_code == 202
    assert client.post(route, headers=headers, json=body).json()["id"] == first.json()["id"]
    assert client.post(route, headers=headers, json=body | {"pipeline": "clips"}).status_code == 409
