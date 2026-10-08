"""Only short, lease-fenced database publication; no model or media I/O here."""

from uuid import UUID, uuid4

from sqlalchemy import select, update

from backend.core.errors import DomainError
from backend.models import (
    Clip,
    ClipCandidate,
    ClipRevision,
    MediaArtifact,
    MusicAsset,
    Project,
    RenderJob,
    Scene,
    Transcript,
    TranscriptSegment,
    TranscriptWord,
    Video,
)


def publish_editorial(session, job, data):
    transcript = data.get("transcript")
    if transcript is not None:
        row = Transcript(
            id=uuid4(),
            job_id=job.id,
            video_id=job.video_id,
            status=transcript.get("status", "NO_SPEECH"),
            text=transcript.get("text", ""),
            language=transcript.get("language"),
            language_probability=transcript.get("language_probability"),
            model_metadata=transcript.get("model", transcript.get("model_metadata", {})),
            quality=transcript.get("quality", {}),
        )
        session.add(row)
        session.flush()
        for ordinal, item in enumerate(transcript.get("segments", [])):
            segment = TranscriptSegment(
                id=uuid4(),
                transcript_id=row.id,
                ordinal=ordinal,
                start_us=item["start_us"],
                end_us=item["end_us"],
                text=item["text"],
                avg_logprob=item.get("avg_logprob"),
                no_speech_prob=item.get("no_speech_prob"),
            )
            session.add(segment)
            session.flush()
            for index, word in enumerate(item.get("words", [])):
                session.add(
                    TranscriptWord(
                        segment_id=segment.id,
                        ordinal=index,
                        start_us=word["start_us"],
                        end_us=word["end_us"],
                        text=word.get("text", word.get("word", "")),
                        probability=word.get("probability"),
                        timestamp_source=word.get("timestamp_source", "asr_word"),
                    )
                )
    analysis = data.get("analysis", {})
    for item in analysis.get("scenes", []):
        session.add(
            Scene(
                job_id=job.id,
                video_id=job.video_id,
                start_us=item["start_us"],
                end_us=item["end_us"],
                change_score=item.get("change_score", 0),
                detector_version="opencv-hsv-v1",
            )
        )
    for item in analysis.get("candidates", []):
        candidate_id = UUID(item["id"])
        session.add(
            ClipCandidate(
                id=candidate_id,
                job_id=job.id,
                video_id=job.video_id,
                start_us=item["start_us"],
                end_us=item["end_us"],
                text=item.get("text", ""),
                score=item.get("score"),
                coverage=item.get("coverage", 0),
                explanation={
                    **({"producer": item["producer"]} if "producer" in item else {}),
                    **{k: item.get(k)
                    for k in (
                        "metrics",
                        "weights",
                        "effective_weights",
                        "reasons",
                        "version",
                        "selected",
                        "llm",
                    )}
                },
            )
        )
        session.flush()
        if item.get("selected"):
            clip_id, revision_id = UUID(item["clip_id"]), UUID(item["revision_id"])
            session.add(
                Clip(
                    id=clip_id,
                    project_id=job.project_id,
                    video_id=job.video_id,
                    job_id=job.id,
                    candidate_id=candidate_id,
                )
            )
            session.flush()
            session.add(
                ClipRevision(id=revision_id, clip_id=clip_id, revision=1, document=item["document"])
            )
            session.flush()
            artifact_id = item.get("artifact_id")
            if artifact_id:
                session.add(
                    RenderJob(
                        processing_job_id=job.id,
                        clip_revision_id=revision_id,
                        artifact_id=UUID(artifact_id),
                        status="COMPLETED",
                    )
                )
    rerender = data.get("rerender")
    if rerender:
        if rerender.get("ai_new_revision"):
            expected = job.configuration["expected_revision"]
            result = session.execute(
                update(Clip)
                .where(
                    Clip.id == UUID(rerender["clip_id"]),
                    Clip.project_id == job.project_id,
                    Clip.video_id == job.video_id,
                    Clip.current_revision == expected,
                )
                .values(current_revision=expected + 1)
            )
            if result.rowcount != 1:
                raise DomainError(
                    "REVISION_CONFLICT", "O clip foi alterado durante a edição automática.", 409
                )
            session.add(
                ClipRevision(
                    id=UUID(rerender["revision_id"]),
                    clip_id=UUID(rerender["clip_id"]),
                    revision=expected + 1,
                    document=rerender["document"],
                )
            )
            session.flush()
        session.add(
            RenderJob(
                processing_job_id=job.id,
                clip_revision_id=UUID(rerender["revision_id"]),
                artifact_id=UUID(rerender["artifact_id"]),
                status="COMPLETED",
            )
        )


def transcript_document(session, transcript):
    segments = []
    for row in session.scalars(
        select(TranscriptSegment)
        .where(TranscriptSegment.transcript_id == transcript.id)
        .order_by(TranscriptSegment.ordinal)
    ):
        words = [
            {
                "start_us": w.start_us,
                "end_us": w.end_us,
                "text": w.text,
                "probability": w.probability,
                "timestamp_source": w.timestamp_source,
            }
            for w in session.scalars(
                select(TranscriptWord)
                .where(TranscriptWord.segment_id == row.id)
                .order_by(TranscriptWord.ordinal)
            )
        ]
        segments.append(
            {
                "start_us": row.start_us,
                "end_us": row.end_us,
                "text": row.text,
                "avg_logprob": row.avg_logprob,
                "no_speech_prob": row.no_speech_prob,
                "words": words,
            }
        )
    return {
        "id": str(transcript.id),
        "job_id": str(transcript.job_id),
        "status": transcript.status,
        "text": transcript.text,
        "language": transcript.language,
        "language_probability": transcript.language_probability,
        "model": transcript.model_metadata,
        "quality": transcript.quality,
        "segments": segments,
    }


def owned_clip(session, clip_id, owner_id, lock=False):
    query = select(Clip).join(Project).where(Clip.id == clip_id, Project.user_id == owner_id)
    if lock:
        project = session.scalar(
            select(Project)
            .join(Clip)
            .where(Clip.id == clip_id, Project.user_id == owner_id)
            .with_for_update(of=Project)
        )
        if project and project.config.get("deletion_pending"):
            raise DomainError(
                "DELETION_PENDING", "A exclusão deste projeto está em andamento.", 409
            )
    if lock:
        query = query.with_for_update(of=Clip)
    clip = session.scalar(query)
    if clip is None:
        raise DomainError("NOT_FOUND", "Clip não encontrado.", 404)
    return clip


def clip_document(session, clip, revision=None):
    candidate = session.get(ClipCandidate, clip.candidate_id)
    row = session.scalar(
        select(ClipRevision).where(
            ClipRevision.clip_id == clip.id,
            ClipRevision.revision == (revision or clip.current_revision),
        )
    )
    if row is None:
        raise DomainError("NOT_FOUND", "Revisão não encontrada.", 404)
    renders = session.scalars(
        select(RenderJob).where(RenderJob.clip_revision_id == row.id).order_by(RenderJob.created_at)
    ).all()
    artifacts = [
        {
            "id": str(r.artifact_id),
            "content_url": f"/v1/artifacts/{r.artifact_id}/content",
            "render_id": str(r.id),
            "metadata": {
                key: value
                for key, value in session.get(MediaArtifact, r.artifact_id).metadata_json.items()
                if key
                in {
                    "duration_us",
                    "output_duration_us",
                    "edit_decision_list",
                    "music",
                    "pacing",
                    "warnings",
                    "ai_edit",
                    "professional_quality",
                    "voice_enhancement",
                    "speaker_analysis",
                    "color",
                    "thumbnails",
                    "advanced_video",
                    "smart_captions",
                    "brand",
                    "quality_gate",
                }
            },
        }
        for r in renders
        if r.artifact_id
    ]
    video = session.get(Video, clip.video_id)
    return {
        "id": str(clip.id),
        "project_id": str(clip.project_id),
        "job_id": str(clip.job_id),
        "revision": row.revision,
        "revision_id": str(row.id),
        "source_duration_us": video.duration_us,
        "score": candidate.score,
        "coverage": candidate.coverage,
        "reasons": candidate.explanation.get("reasons", []),
        "score_scope": "original_selection",
        **({"producer": candidate.explanation["producer"]} if "producer" in candidate.explanation else {}),
        "document": {
            k: v for k, v in row.document.items() if k not in {"__ai_edit", "__ai_music", "__history", "__category_package"}
        },
        **({"ai_edit": row.document["__ai_edit"]} if "__ai_edit" in row.document else {}),
        **(
            {"history": {k: row.document["__history"][k] for k in ("action", "restores")}}
            if "__history" in row.document
            else {}
        ),
        "artifacts": artifacts,
    }


def save_revision(session, clip, body):
    video = session.get(Video, clip.video_id)
    if not video.duration_us or body.end_us > video.duration_us:
        raise DomainError("INVALID_INTERVAL", "O trecho excede a duração da fonte.", 422)
    if body.music_asset_id is not None:
        asset = session.scalar(
            select(MusicAsset).where(
                MusicAsset.id == body.music_asset_id, MusicAsset.project_id == clip.project_id
            )
        )
        if asset is None:
            raise DomainError("NOT_FOUND", "Música não encontrada neste projeto.", 404)
        if asset.status != "READY" or not asset.media_metadata.get("authorization_declared"):
            raise DomainError("MUSIC_NOT_READY", "Escolha uma música autorizada e validada.", 422)
        if body.music_offset_us >= asset.duration_us:
            raise DomainError(
                "MUSIC_OFFSET_INVALID", "O início precisa estar dentro da duração da música.", 422
            )
    result = session.execute(
        update(Clip)
        .where(Clip.id == clip.id, Clip.current_revision == body.expected_revision)
        .values(current_revision=body.expected_revision + 1)
    )
    if result.rowcount != 1:
        raise DomainError(
            "REVISION_CONFLICT", "O clip foi alterado; recarregue antes de salvar.", 409
        )
    document = body.model_dump(exclude={"expected_revision"}, mode="json")
    previous = session.scalar(select(ClipRevision).where(
        ClipRevision.clip_id == clip.id, ClipRevision.revision == body.expected_revision
    ))
    if previous and previous.document.get("__category_package"):
        document["__category_package"] = previous.document["__category_package"]
    if document["captions"] is not None:
        for caption in document["captions"]:
            caption["timestamp_source"] = "manual"
    session.add(
        ClipRevision(clip_id=clip.id, revision=body.expected_revision + 1, document=document)
    )
    session.flush()
    clip.current_revision = body.expected_revision + 1
    return clip_document(session, clip)
