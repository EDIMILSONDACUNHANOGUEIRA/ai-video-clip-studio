"""Editor control routes over a fictitious SQLite clip; no media or models."""

from uuid import UUID, uuid4

from backend.models import (
    Clip,
    ClipCandidate,
    ClipRevision,
    ProcessingJob,
    Project,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
    Video,
)

DOCUMENT = {
    "start_us": 0, "end_us": 15_000_000, "caption_style": "Bold", "font_size": 64,
    "caption_x": 0.5, "caption_y": 0.82, "max_words": 5, "crop_mode": "center", "zoom": 1,
    "crop_x": None, "crop_y": None, "volume": 1, "captions": None,
}


def seeded_clip(application, project_id, transcript=None, document=None, duration=20_000_000):
    """Insert one analysed clip and its canonical transcript; returns the clip id."""
    with application.state.session_factory.begin() as session:
        project = session.get(Project, UUID(project_id))
        video = Video(
            project_id=project.id, storage_key=f"sources/{uuid4().hex}.mp4", checksum="0" * 64,
            bytes=1, mime_type="video/mp4", original_name="ficticio.mp4", status="READY",
            duration_us=duration,
        )
        session.add(video)
        session.flush()
        job = ProcessingJob(
            project_id=project.id, video_id=video.id, owner_id=project.user_id,
            idempotency_key=uuid4().hex, payload_hash="0" * 64, configuration={"pipeline": "clips"},
            status="COMPLETED",
        )
        session.add(job)
        session.flush()
        row = Transcript(job_id=job.id, video_id=video.id, status="COMPLETED", text="ficticio")
        session.add(row)
        session.flush()
        for ordinal, item in enumerate((transcript or {"segments": []})["segments"]):
            segment = TranscriptSegment(
                transcript_id=row.id, ordinal=ordinal, start_us=item["start_us"],
                end_us=item["end_us"], text=item["text"],
            )
            session.add(segment)
            session.flush()
            for index, word in enumerate(item.get("words", [])):
                session.add(TranscriptWord(
                    segment_id=segment.id, ordinal=index, start_us=word["start_us"],
                    end_us=word["end_us"], text=word["text"],
                    timestamp_source=word.get("timestamp_source", "asr_word"),
                ))
        candidate = ClipCandidate(job_id=job.id, video_id=video.id, start_us=0,
                                  end_us=15_000_000, score=70, coverage=0.8)
        session.add(candidate)
        session.flush()
        clip = Clip(project_id=project.id, video_id=video.id, job_id=job.id,
                    candidate_id=candidate.id)
        session.add(clip)
        session.flush()
        session.add(ClipRevision(clip_id=clip.id, revision=1, document=dict(document or DOCUMENT)))
        return str(clip.id)


def manual(client, auth, clip_id, expected, **changes):
    body = {"expected_revision": expected, **{k: v for k, v in DOCUMENT.items()}, **changes}
    response = client.patch(f"/v1/clips/{clip_id}", json=body, headers=auth)
    assert response.status_code == 200, response.text
    return response.json()


def test_history_undo_redo_are_append_only(client, auth, application, project_id):
    clip_id = seeded_clip(application, project_id)
    manual(client, auth, clip_id, 1, font_size=80)
    manual(client, auth, clip_id, 2, font_size=80, zoom=1.2)
    history = client.get(f"/v1/clips/{clip_id}/history", headers=auth).json()
    assert [e["action"] for e in history["entries"]] == ["initial", "manual_edit", "manual_edit"]
    assert history["entries"][2]["changes"] == [
        {"field": "zoom", "before": 1, "after": 1.2, "agent": "Usuário"}
    ]
    assert history["can_undo"] and not history["can_redo"] and history["undo_restores"] == 2
    undone = client.post(f"/v1/clips/{clip_id}/undo", json={"expected_revision": 3}, headers=auth)
    assert undone.status_code == 200, undone.text
    body = undone.json()
    assert body["revision"] == 4 and body["document"]["zoom"] == 1 and body["document"]["font_size"] == 80
    assert body["history"] == {"action": "undo", "restores": 2}
    assert "__history" not in body["document"]
    undone = client.post(f"/v1/clips/{clip_id}/undo", json={"expected_revision": 4}, headers=auth).json()
    assert undone["revision"] == 5 and undone["document"]["font_size"] == 64
    assert client.post(f"/v1/clips/{clip_id}/undo", json={"expected_revision": 5},
                       headers=auth).status_code == 409
    redone = client.post(f"/v1/clips/{clip_id}/redo", json={"expected_revision": 5}, headers=auth).json()
    assert redone["revision"] == 6 and redone["document"]["font_size"] == 80
    assert client.post(f"/v1/clips/{clip_id}/redo", json={"expected_revision": 5},
                       headers=auth).status_code == 409  # stale expected revision
    manual(client, auth, clip_id, 6, font_size=80, zoom=1.2, max_words=3)
    history = client.get(f"/v1/clips/{clip_id}/history", headers=auth).json()
    assert not history["can_redo"] and len(history["entries"]) == 7
    assert all(client.get(f"/v1/clips/{clip_id}/revisions/{n}", headers=auth).status_code == 200
               for n in range(1, 8))


def test_history_attributes_automatic_edits_to_agents(client, auth, application, project_id):
    clip_id = seeded_clip(application, project_id)
    with application.state.session_factory.begin() as session:
        clip = session.get(Clip, UUID(clip_id))
        clip.current_revision = 2
        session.add(ClipRevision(clip_id=clip.id, revision=2, document={
            **DOCUMENT, "caption_style": "Podcast", "start_us": 120_000,
            "__ai_edit": {"plan_artifact_id": str(uuid4()), "category": "podcast",
                          "intensity": "professional", "content_url": "/x"},
        }))
    entry = client.get(f"/v1/clips/{clip_id}/history", headers=auth).json()["entries"][1]
    assert entry["action"] == "ai_edit" and "podcast" in entry["reason"]
    agents = {c["field"]: c["agent"] for c in entry["changes"]}
    assert agents == {"caption_style": "CaptionAgent", "start_us": "ClipAgent"}
    assert set(entry["agents"]) == {"CaptionAgent", "ClipAgent"}


def test_templates_describe_every_category_control(client, auth):
    body = client.get("/v1/editor/templates", headers=auth).json()
    categories = {t["category"]: t for t in body["templates"]}
    assert {"podcast", "gameplay", "educational", "storytelling", "motivational", "product",
            "vlog", "interview", "technology", "tutorial"} <= set(categories)
    assert categories["podcast"]["music"]["beat_sync_eligible"] is False
    assert categories["gameplay"]["music"]["beat_sync_eligible"] is True
    assert categories["gameplay"]["color"] is None and categories["product"]["color"] == "product"
    assert len({(t["pacing"], t["captions"]["style"], t["color"]) for t in body["templates"]}) > 5
