"""Speech-safe clip boundaries: never start or end inside an aligned word.

Pure planning over canonical microseconds. It proposes a nearby gap between
observed words, preferring sentence ends, breaths/pauses and scene changes, and
keeps a safety margin around speech. Nothing is applied here; callers decide.
"""

from __future__ import annotations

import re

VERSION = "smart-cut-v1"
SENTENCE_END = re.compile(r"[.!?…]+[\"'”’)\]]*$")
CLAUSE_END = re.compile(r"[,;:]+[\"'”’)\]]*$")
BREATH_US = 300_000
MAX_SHIFT_US = 1_500_000
MAX_CLIP_US = 120_000_000
MIN_CLIP_US = 1_000_000


def _words(transcript: dict, low: int, high: int) -> tuple[list[dict], bool]:
    words, complete = [], True
    for segment in transcript.get("segments", []) or []:
        if segment.get("end_us", 0) < low or segment.get("start_us", 0) > high:
            continue
        observed = segment.get("words") or []
        if not observed:
            complete = False
            # Without word alignment the whole segment is protected as one unit.
            words.append({"start_us": segment["start_us"], "end_us": segment["end_us"],
                          "text": segment.get("text", ""), "segment": True})
            continue
        for word in observed:
            start, end = word.get("start_us"), word.get("end_us")
            if type(start) is not int or type(end) is not int or end <= start:
                complete = False
                words.append({"start_us": segment["start_us"], "end_us": segment["end_us"],
                              "text": segment.get("text", ""), "segment": True})
                break
            words.append({"start_us": start, "end_us": end, "text": word.get("text", "")})
    words.sort(key=lambda w: (w["start_us"], w["end_us"]))
    merged = []
    for word in words:
        if merged and word["start_us"] < merged[-1]["end_us"]:
            merged[-1] = {**merged[-1], "end_us": max(merged[-1]["end_us"], word["end_us"]),
                          "text": merged[-1]["text"] + " " + word["text"]}
        else:
            merged.append(word)
    return merged, complete


def _gaps(words: list[dict], source_duration_us: int) -> list[dict]:
    """Silence between consecutive observed words, including source edges."""
    gaps, previous = [], {"end_us": 0, "text": "", "edge": True}
    for word in words:
        if word["start_us"] > previous["end_us"]:
            gaps.append({"start_us": previous["end_us"], "end_us": word["start_us"],
                         "before": previous, "after": word})
        previous = word
    if source_duration_us > previous["end_us"]:
        gaps.append({"start_us": previous["end_us"], "end_us": source_duration_us,
                     "before": previous, "after": {"text": "", "edge": True}})
    return gaps


def _score(gap: dict, point: int, target: int, scenes: list[int]) -> tuple[float, list[str]]:
    reasons = []
    cost = abs(point - target)
    if gap["before"].get("edge") or SENTENCE_END.search(gap["before"].get("text", "")):
        cost -= 600_000
        reasons.append("sentence_end")
    elif CLAUSE_END.search(gap["before"].get("text", "")):
        cost -= 250_000
        reasons.append("clause_end")
    if gap["end_us"] - gap["start_us"] >= BREATH_US:
        cost -= 300_000
        reasons.append("pause_or_breath")
    if any(gap["start_us"] <= scene <= gap["end_us"] for scene in scenes):
        cost -= 300_000
        reasons.append("scene_boundary")
    return cost, reasons


def _place(gap: dict, margin: int, *, start: bool) -> tuple[int, bool]:
    """Cut point inside the gap, ``margin`` away from the neighbouring speech."""
    width = gap["end_us"] - gap["start_us"]
    if width < 2 * margin:
        return gap["start_us"] + width // 2, True
    return (gap["end_us"] - margin if start else gap["start_us"] + margin), False


def plan_smart_cut(
    transcript: dict,
    *,
    start_us: int,
    end_us: int,
    source_duration_us: int,
    safe_margin_us: int = 120_000,
    scenes: list[dict] | None = None,
    max_shift_us: int = MAX_SHIFT_US,
) -> dict:
    if not (
        type(start_us) is int and type(end_us) is int and type(source_duration_us) is int
        and 0 <= start_us < end_us <= source_duration_us
        and type(safe_margin_us) is int and 0 <= safe_margin_us <= 1_000_000
    ):
        raise ValueError("Invalid smart cut request")
    window = (max(0, start_us - max_shift_us), min(source_duration_us, end_us + max_shift_us))
    words, complete = _words(transcript, *window)
    scene_points = [s["start_us"] for s in scenes or [] if type(s.get("start_us")) is int]
    result = {
        "version": VERSION,
        "requested": {"start_us": start_us, "end_us": end_us},
        "start_us": start_us,
        "end_us": end_us,
        "safe_margin_us": safe_margin_us,
        "changed": False,
        "word_alignment_complete": complete,
        "start_reasons": [],
        "end_reasons": [],
        "warnings": [] if complete else ["PARTIAL_WORD_ALIGNMENT_SEGMENTS_PROTECTED"],
    }
    if not words:
        result["warnings"].append("NO_SPEECH_EVIDENCE_BOUNDARIES_PRESERVED")
        return result
    gaps = _gaps(words, source_duration_us)

    def choose(target, *, start):
        inside = next((w for w in words if w["start_us"] < target < w["end_us"]), None)
        options = []
        for gap in gaps:
            # A start needs speech after it; an end needs speech before it.
            if gap["after" if start else "before"].get("edge"):
                continue
            point, tight = _place(gap, safe_margin_us, start=start)
            if abs(point - target) > max_shift_us:
                continue
            cost, reasons = _score(gap, point, target, scene_points)
            options.append((cost, point, [*reasons, *(["tight_gap_midpoint"] if tight else [])]))
        if not options:
            return target, ["no_gap_within_shift"], inside is not None
        _, point, reasons = min(options, key=lambda item: item[0])
        return point, reasons, False

    new_start, start_reasons, start_unsafe = choose(start_us, start=True)
    new_end, end_reasons, end_unsafe = choose(end_us, start=False)
    if new_end - new_start > MAX_CLIP_US or new_end - new_start < MIN_CLIP_US or new_end <= new_start:
        result["warnings"].append("ADJUSTED_DURATION_OUT_OF_BOUNDS_PRESERVED")
        return result
    if start_unsafe or end_unsafe:
        result["warnings"].append("BOUNDARY_INSIDE_WORD_NO_GAP_NEARBY")
    result.update(
        start_us=new_start,
        end_us=new_end,
        changed=(new_start, new_end) != (start_us, end_us),
        start_reasons=start_reasons,
        end_reasons=end_reasons,
        start_shift_us=new_start - start_us,
        end_shift_us=new_end - end_us,
    )
    return result


def cuts_inside_words(transcript: dict, start_us: int, end_us: int) -> list[str]:
    """Report (never fix) boundaries that split an aligned word."""
    issues = []
    words, _ = _words(transcript, start_us - 1, end_us + 1)
    for name, point in (("start", start_us), ("end", end_us)):
        if any(w["start_us"] < point < w["end_us"] for w in words):
            issues.append(f"{name.upper()}_INSIDE_WORD")
    return issues
