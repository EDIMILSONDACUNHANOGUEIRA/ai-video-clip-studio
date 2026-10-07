"""Conservative, opt-in silence EDL in absolute canonical video microseconds.

Only measured LOW_ENERGY_PAUSE suggestions are eligible. Word protection never
uses guessed timings: incomplete/non-ASR alignment protects the entire segment.
The minimum applies to removal fragments *after* margins and speech protection.
This module plans intervals only; it does not alter suggestions, text or media.
"""

from workers.scoring.control import AnalysisError, finite_number

VERSION = "silence-edl-v1"
MAX_KEEP_INTERVALS = 64
MIN_OUTPUT_US = 1_000_000
MAX_BINS = 150_000
MAX_SUGGESTIONS = 10_000
MAX_SEGMENTS = 5_000
MAX_WORDS = 100_000


class _UnsafeInput(Exception):
    def __init__(self, warning):
        self.warning = warning


def _integer(value):
    return type(value) is int


def _interval(item):
    if not isinstance(item, dict):
        raise ValueError
    start, end = item.get("start_us"), item.get("end_us")
    if not _integer(start) or not _integer(end) or not 0 <= start < end:
        raise ValueError
    return start, end


def _merge(intervals):
    merged = []
    for start, end in sorted(intervals):
        if start >= end:
            raise ValueError
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _subtract(intervals, protected):
    """Subtract sorted disjoint protected intervals without rounding or guesses."""
    output, first = [], 0
    for start, end in intervals:
        cursor = start
        while first < len(protected) and protected[first][1] <= start:
            first += 1
        index = first
        while index < len(protected) and protected[index][0] < end:
            ps, pe = protected[index]
            if cursor < ps:
                output.append((cursor, min(ps, end)))
            cursor = max(cursor, pe)
            if cursor >= end:
                break
            index += 1
        if cursor < end:
            output.append((cursor, end))
    return output


def _documents(intervals):
    return [{"start_us": start, "end_us": end} for start, end in intervals]


def _speech_protection(transcript, start_us, end_us, padding_us, warnings):
    try:
        if not isinstance(transcript, dict):
            raise ValueError
        segments = transcript.get("segments")
        if not isinstance(segments, list):
            raise ValueError
        if not segments:
            raise _UnsafeInput("transcript_empty_preserved")
        if len(segments) > MAX_SEGMENTS:
            raise _UnsafeInput("transcript_limit_preserved")
        if transcript.get("status", "COMPLETED") != "COMPLETED":
            raise ValueError
        timeline = transcript.get("timeline", {})
        if not isinstance(timeline, dict):
            raise ValueError
        origin = timeline.get("source_origin_us", 0)
        duration = timeline.get("source_duration_us")
        if (
            not _integer(origin)
            or (duration is not None and (not _integer(duration) or duration < end_us))
            or timeline.get("unit", "microseconds") != "microseconds"
            or timeline.get("basis", "canonical_video") != "canonical_video"
        ):
            raise ValueError
        quality = transcript.get("quality", {})
        if not isinstance(quality, dict):
            raise ValueError
        alignment = quality.get("word_timestamps", "complete")
        if alignment not in {"complete", "partial", "absent"}:
            raise ValueError
        incomplete = alignment != "complete"
        for key in (
            "words_without_timestamps",
            "segments_without_word_timestamps",
            "zero_duration_words",
        ):
            count = quality.get(key, 0)
            if not _integer(count) or count < 0:
                raise ValueError
            incomplete |= count > 0

        protection, word_count = [], 0
        for segment in segments:
            ss, se = _interval(segment)
            if duration is not None and se > duration:
                raise ValueError
            if not isinstance(segment.get("text"), str) or not segment["text"].strip():
                raise ValueError
            words = segment.get("words")
            if words is not None and not isinstance(words, list):
                raise ValueError
            protect_segment = incomplete or not words
            observed = []
            for word in words or []:
                word_count += 1
                if word_count > MAX_WORDS:
                    raise _UnsafeInput("transcript_limit_preserved")
                if not isinstance(word, dict):
                    raise ValueError
                ws, we = word.get("start_us"), word.get("end_us")
                if ws is None or we is None:
                    protect_segment = True
                    continue
                if not _integer(ws) or not _integer(we) or not ss <= ws <= we <= se:
                    raise ValueError
                if (
                    ws == we
                    or word.get("timestamp_source") != "asr_word"
                    or not isinstance(word.get("text"), str)
                    or not word["text"].strip()
                ):
                    protect_segment = True
                else:
                    observed.append((ws, we))
            if protect_segment:
                warnings.append("segment_without_complete_asr_words_protected")
                observed = [(ss, se)]
            for ws, we in observed:
                left, right = max(start_us, ws - padding_us), min(end_us, we + padding_us)
                if left < right:
                    protection.append((left, right))
        return _merge(protection)
    except (ValueError, TypeError, KeyError):
        raise _UnsafeInput("transcript_invalid_preserved") from None


def _measured_pauses(audio_result, start_us, end_us, min_silence_us, padding_us, warnings):
    try:
        if not isinstance(audio_result, dict):
            raise ValueError
        if audio_result.get("available") is not True:
            raise _UnsafeInput("audio_unavailable_preserved")
        bins, suggestions = audio_result.get("bins"), audio_result.get("suggestions")
        if not isinstance(bins, list) or not isinstance(suggestions, list):
            raise ValueError
        if len(bins) > MAX_BINS or len(suggestions) > MAX_SUGGESTIONS:
            raise _UnsafeInput("audio_limit_preserved")
        if not bins:
            raise _UnsafeInput("audio_unavailable_preserved")
        silent, previous_end = [], -1
        for item in bins:
            bs, be = _interval(item)
            if bs < previous_end or type(item.get("silence")) is not bool:
                raise ValueError
            previous_end = be
            if any(
                not finite_number(item.get(key)) or not 0 <= item[key] <= 1
                for key in ("rms", "saturation")
            ):
                raise ValueError
            if item["silence"]:
                silent.append((bs, be))
        silent = _merge(silent)
        pauses, previous_start, run_index = [], -1, 0
        for item in suggestions:
            if not isinstance(item, dict):
                raise ValueError
            if item.get("kind") != "LOW_ENERGY_PAUSE":
                continue  # Hesitation text and other suggestions never authorize cuts.
            ps, pe = _interval(item)
            if ps < previous_start:
                raise ValueError
            previous_start = ps
            left, right = max(ps, start_us), min(pe, end_us)
            if right - left < min_silence_us:
                continue
            while run_index < len(silent) and silent[run_index][1] <= left:
                run_index += 1
            if (
                run_index >= len(silent)
                or silent[run_index][0] > left
                or silent[run_index][1] < right
            ):
                warnings.append("pause_without_continuous_low_energy_skipped")
                continue
            left += padding_us
            right -= padding_us
            if right - left >= min_silence_us:
                pauses.append((left, right))
        return _merge(pauses)
    except (ValueError, TypeError, KeyError):
        raise _UnsafeInput("audio_invalid_preserved") from None


def plan_silence_edits(
    audio_result: dict,
    transcript: dict,
    *,
    start_us: int,
    end_us: int,
    min_silence_us: int = 700_000,
    padding_us: int = 150_000,
) -> dict:
    """Return a new EDL; malformed evidence conservatively preserves the source.

    The clip interval and parameters must be valid integer microseconds or an
    AnalysisError is raised. Canonical ASR/audio times already include their
    origin; timeline.source_origin_us is deliberately never added again.
    Limit violations preserve the complete interval instead of selecting an
    arbitrary subset or shortening individual proposed removals.
    """
    if not _integer(start_us) or not _integer(end_us) or not 0 <= start_us < end_us:
        raise AnalysisError("INVALID_EDL_INTERVAL")
    if (
        not _integer(min_silence_us)
        or min_silence_us <= 0
        or not _integer(padding_us)
        or padding_us < 0
    ):
        raise AnalysisError("INVALID_EDL_CONFIGURATION")
    duration = end_us - start_us
    warnings = ["low_energy_is_not_speech_detection"]

    def document(keep, removed):
        return {
            "keep_intervals": _documents(keep),
            "removed_intervals": _documents(removed),
            "source_duration_us": duration,
            "output_duration_us": sum(end - start for start, end in keep),
            "warnings": list(dict.fromkeys(warnings)),
            "version": VERSION,
        }

    def preserve(warning):
        warnings.append(warning)
        return document([(start_us, end_us)], [])

    if duration < MIN_OUTPUT_US:
        return preserve("source_shorter_than_minimum_output_preserved")
    try:
        protected = _speech_protection(transcript, start_us, end_us, padding_us, warnings)
        pauses = _measured_pauses(
            audio_result, start_us, end_us, min_silence_us, padding_us, warnings
        )
        removed = [
            interval
            for interval in _subtract(pauses, protected)
            if interval[1] - interval[0] >= min_silence_us
        ]
        removed = _merge(removed)
        keep = _subtract([(start_us, end_us)], removed)
        removed_duration = sum(end - start for start, end in removed)
        if removed_duration * 2 > duration:
            return preserve("maximum_removal_ratio_exceeded_preserved")
        if duration - removed_duration < MIN_OUTPUT_US:
            return preserve("minimum_output_duration_preserved")
        if len(keep) > MAX_KEEP_INTERVALS:
            return preserve("maximum_keep_intervals_exceeded_preserved")
        return document(keep, removed)
    except _UnsafeInput as exc:
        return preserve(exc.warning)
