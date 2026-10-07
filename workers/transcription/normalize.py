"""Convert actual ASR alignment to integer canonical video timestamps."""

import math
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from workers.transcription.model import TranscriptionError

TIMESTAMP_TOLERANCE_US = 20_000
MAX_SEGMENTS = 5000
MAX_WORDS = 100_000
MAX_TEXT_CHARACTERS = 2_000_000


def _seconds_us(value) -> int:
    try:
        if isinstance(value, bool):
            raise ValueError
        number = Decimal(str(value))
        if not number.is_finite() or abs(number) > 86400:
            raise ValueError
        return int((number * 1_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))
    except (ValueError, TypeError, InvalidOperation, OverflowError):
        raise TranscriptionError(
            "ASR_TIMESTAMPS_INVALID", "A transcrição contém tempos inválidos."
        ) from None


def _metric(value, *, probability=False):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) and (not probability or 0 <= result <= 1) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _interval(start, end, lower: int, upper: int, prior: int, quality: dict):
    start, end = _seconds_us(start), _seconds_us(end)
    if start > end or lower > upper:
        raise TranscriptionError(
            "ASR_TIMESTAMPS_INVALID", "A transcrição contém intervalos inválidos."
        )
    if start < max(lower, prior):
        if max(lower, prior) - start > TIMESTAMP_TOLERANCE_US:
            raise TranscriptionError(
                "ASR_TIMESTAMPS_INVALID", "A transcrição contém intervalos sobrepostos."
            )
        start = max(lower, prior)
        quality["tolerance_adjustments"] += 1
    if end > upper:
        if end - upper > TIMESTAMP_TOLERANCE_US:
            raise TranscriptionError(
                "ASR_TIMESTAMPS_INVALID", "A transcrição excede a duração do áudio."
            )
        end = upper
        quality["tolerance_adjustments"] += 1
    if end < start:
        raise TranscriptionError(
            "ASR_TIMESTAMPS_INVALID", "A transcrição contém intervalos inválidos."
        )
    return start, end


def normalize_transcription(
    segments,
    info,
    *,
    source_origin_us: int,
    source_duration_us: int,
    audio_duration_us: int,
    model: dict,
    requested_language=None,
    progress=None,
) -> dict:
    quality = {
        "timestamp_tolerance_us": TIMESTAMP_TOLERANCE_US,
        "tolerance_adjustments": 0,
        "canonical_boundary_clipping": 0,
        "dropped_segments_outside_video": 0,
        "dropped_words_outside_video": 0,
        "words_without_timestamps": 0,
        "segments_without_word_timestamps": 0,
        "zero_duration_words": 0,
        "word_timestamps": "complete",
        "scores_are_calibrated_confidence": False,
    }
    result_segments, prior_end, word_count, character_count = [], 0, 0, 0
    for index, segment in enumerate(segments):  # Materializes the provider's lazy inference.
        if index >= MAX_SEGMENTS:
            raise TranscriptionError(
                "ASR_OUTPUT_LIMIT", "A transcrição excedeu os limites de saída."
            )
        text = str(segment.text or "").strip()
        character_count += len(text)
        if character_count > MAX_TEXT_CHARACTERS or len(text) > 32768:
            raise TranscriptionError(
                "ASR_OUTPUT_LIMIT", "A transcrição excedeu os limites de saída."
            )
        start, end = _interval(segment.start, segment.end, 0, audio_duration_us, prior_end, quality)
        prior_end = end
        shifted_start, shifted_end = start + source_origin_us, end + source_origin_us
        canonical_start, canonical_end = max(0, shifted_start), min(source_duration_us, shifted_end)
        outside = canonical_end <= canonical_start
        if outside:
            quality["dropped_segments_outside_video"] += 1
        elif canonical_start != shifted_start or canonical_end != shifted_end:
            quality["canonical_boundary_clipping"] += 1
        words, prior_word_end = [], start
        raw_words = segment.words
        if not raw_words:
            quality["segments_without_word_timestamps"] += 1
        for word in raw_words or []:
            word_count += 1
            raw_text = str(word.word or "")
            character_count += len(raw_text)
            if (
                word_count > MAX_WORDS
                or len(raw_text) > 2048
                or character_count > MAX_TEXT_CHARACTERS
            ):
                raise TranscriptionError(
                    "ASR_OUTPUT_LIMIT", "A transcrição excedeu os limites de saída."
                )
            if word.start is None or word.end is None:
                quality["words_without_timestamps"] += 1
                continue  # Segment text remains available; no interpolation is invented.
            word_start, word_end = _interval(
                word.start, word.end, start, end, prior_word_end, quality
            )
            prior_word_end = word_end
            if word_end == word_start:
                quality["zero_duration_words"] += 1
                continue
            word_start += source_origin_us
            word_end += source_origin_us
            clipped_start, clipped_end = (
                max(canonical_start, word_start),
                min(canonical_end, word_end),
            )
            if outside or clipped_end <= clipped_start:
                quality["dropped_words_outside_video"] += 1
                continue
            if clipped_start != word_start or clipped_end != word_end:
                quality["canonical_boundary_clipping"] += 1
            words.append(
                {
                    "ordinal": len(words),
                    "start_us": clipped_start,
                    "end_us": clipped_end,
                    "text": raw_text,
                    "probability": _metric(word.probability, probability=True),
                    "timestamp_source": "asr_word",
                }
            )
        if not outside and text:
            result_segments.append(
                {
                    "ordinal": len(result_segments),
                    "start_us": canonical_start,
                    "end_us": canonical_end,
                    "text": text,
                    "avg_logprob": _metric(segment.avg_logprob),
                    "no_speech_prob": _metric(segment.no_speech_prob, probability=True),
                    "words": words,
                }
            )
        if progress:
            progress(
                {
                    "stage": "transcription",
                    "processed_us": min(max(0, shifted_end), source_duration_us),
                }
            )
    missing = (
        quality["words_without_timestamps"]
        + quality["segments_without_word_timestamps"]
        + quality["zero_duration_words"]
    )
    if missing:
        quality["word_timestamps"] = (
            "partial" if any(s["words"] for s in result_segments) else "absent"
        )
    quality["segment_text_may_include_clipped_audio"] = bool(quality["canonical_boundary_clipping"])
    has_speech = bool(result_segments)
    return {
        "status": "COMPLETED" if has_speech else "NO_SPEECH",
        "language": requested_language or (info.language if has_speech else None),
        "language_probability": _metric(info.language_probability, probability=True)
        if has_speech and not requested_language
        else None,
        "model": model,
        "text": " ".join(segment["text"] for segment in result_segments),
        "segments": result_segments,
        "timeline": {
            "source_origin_us": source_origin_us,
            "source_duration_us": source_duration_us,
            "audio_duration_us": audio_duration_us,
            "unit": "microseconds",
            "basis": "canonical_video",
        },
        "quality": quality,
    }
