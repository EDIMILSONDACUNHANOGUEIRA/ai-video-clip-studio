"""Explicit adapter for existing canonical analysis, without guessing missing signals."""

from uuid import UUID

from backend.schemas.editing import EditingContext


def build_editing_context(
    transcript: dict,
    analysis: dict,
    *,
    video_id: UUID,
    source_duration_us: int,
    start_us: int,
    end_us: int,
    clip_id: UUID | None = None,
    audio_result: dict | None = None,
    people_count: int | None = None,
    dramatic_pauses: list[dict] | None = None,
    key_segment_indices: list[int] | None = None,
) -> EditingContext:
    timeline = transcript.get("timeline", {})
    if (
        timeline.get("unit", "microseconds") != "microseconds"
        or timeline.get("basis", "canonical_video") != "canonical_video"
        or timeline.get("source_duration_us", source_duration_us) != source_duration_us
    ):
        raise ValueError("Expected canonical source timestamps")
    segments = []
    for item in transcript.get("segments", []):
        if item["start_us"] >= end_us or item["end_us"] <= start_us:
            continue
        segments.append(
            {
                "start_us": item["start_us"],
                "end_us": item["end_us"],
                "text": item["text"],
                "words": [
                    {
                        "text": word["text"],
                        "start_us": word.get("start_us"),
                        "end_us": word.get("end_us"),
                        "timestamp_source": "asr_word"
                        if word.get("timestamp_source") == "asr_word"
                        else "unknown",
                    }
                    for word in item.get("words") or []
                ],
            }
        )
    quality = transcript.get("quality", {})
    complete = (
        transcript.get("status") == "COMPLETED"
        and quality.get("word_timestamps") == "complete"
        and not quality.get("segment_text_may_include_clipped_audio", False)
        and not any(
            quality.get(key, 0)
            for key in (
                "words_without_timestamps",
                "segments_without_word_timestamps",
                "zero_duration_words",
            )
        )
    )
    audio = None
    if audio_result is not None:
        audio = {
            "available": audio_result["available"],
            "bins": audio_result["bins"],
            "pauses": [
                {"start_us": item["start_us"], "end_us": item["end_us"]}
                for item in audio_result.get("suggestions", [])
                if item.get("kind") == "LOW_ENERGY_PAUSE"
            ],
        }
    return EditingContext.model_validate(
        {
            "video_id": video_id,
            "clip_id": clip_id,
            "source_duration_us": source_duration_us,
            "start_us": start_us,
            "end_us": end_us,
            "segments": segments,
            "scenes": [
                {key: item[key] for key in ("start_us", "end_us", "change_score")}
                for item in analysis.get("scenes", [])
            ],
            "audio": audio,
            "people_count": people_count,
            "word_timestamps_complete": complete,
            "dramatic_pauses": dramatic_pauses or [],
            "key_segment_indices": key_segment_indices or [],
        }
    )


def transcript_for_pacing(context: EditingContext) -> dict:
    """Preserve canonical source origin; never shift timestamps a second time."""
    return {
        "status": "COMPLETED" if context.segments else "NO_SPEECH",
        "timeline": {
            "source_duration_us": context.source_duration_us,
            "unit": "microseconds",
            "basis": "canonical_video",
        },
        "quality": {
            "word_timestamps": "complete" if context.word_timestamps_complete else "partial"
        },
        "segments": [item.model_dump() for item in context.segments],
    }
