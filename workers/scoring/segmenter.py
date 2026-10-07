"""Build source intervals only at observed word/segment boundaries."""

import re
from dataclasses import dataclass

from workers.scoring.control import AnalysisError, Budget, interval, positive_duration

PRESETS = {
    "15_30": (15_000_000, 30_000_000),
    "30_60": (30_000_000, 60_000_000),
    "60_90": (60_000_000, 90_000_000),
    "auto": (15_000_000, 90_000_000),
}
VERSION = "boundary-segmenter-v1"


@dataclass(frozen=True)
class Unit:
    start: int
    end: int
    text: str
    start_boundary: bool
    end_boundary: bool
    timed_word: bool


class Segmenter:
    def __init__(self, *, max_anchors=128, max_candidates=384, max_units=100_000):
        if any(
            not isinstance(value, int) or isinstance(value, bool) or value <= 0
            for value in (max_anchors, max_candidates, max_units)
        ):
            raise AnalysisError("INVALID_SEGMENT_CONFIGURATION")
        self.max_anchors, self.max_candidates, self.max_units = (
            max_anchors,
            max_candidates,
            max_units,
        )

    def units(self, transcript: dict, duration_us: int, budget: Budget) -> list[Unit]:
        if not isinstance(transcript, dict) or not isinstance(transcript.get("segments", []), list):
            raise AnalysisError("INVALID_TRANSCRIPT")
        units = []
        previous_segment_start = -1
        for segment in transcript.get("segments", []):
            budget.check()
            if not isinstance(segment, dict):
                raise AnalysisError("INVALID_TRANSCRIPT")
            start, end = segment.get("start_us"), segment.get("end_us")
            interval(start, end, duration_us)
            if start < previous_segment_start:
                raise AnalysisError("UNORDERED_TRANSCRIPT")
            previous_segment_start = start
            text = segment.get("text", "")
            if not isinstance(text, str):
                raise AnalysisError("INVALID_TRANSCRIPT")
            words = segment.get("words") or []
            if not isinstance(words, list):
                raise AnalysisError("INVALID_TRANSCRIPT")
            if words:
                previous_word_start = start
                for index, word in enumerate(words):
                    budget.check()
                    if not isinstance(word, dict):
                        raise AnalysisError("INVALID_TRANSCRIPT")
                    ws, we = word.get("start_us"), word.get("end_us")
                    interval(ws, we, duration_us)
                    if ws < start or we > end or ws < previous_word_start:
                        raise AnalysisError("INVALID_WORD_INTERVAL")
                    previous_word_start = ws
                    wt = word.get("text", word.get("word", ""))
                    if not isinstance(wt, str):
                        raise AnalysisError("INVALID_TRANSCRIPT")
                    if wt.strip():
                        units.append(
                            Unit(
                                ws,
                                we,
                                wt.strip(),
                                index == 0,
                                index == len(words) - 1 or bool(re.search(r"[.!?]$", wt.strip())),
                                True,
                            )
                        )
            elif text.strip():
                # Missing word timestamps remain missing. A whole ASR segment is
                # the smallest legal unit; never invent internal word times.
                units.append(Unit(start, end, text.strip(), True, True, False))
            if len(units) > self.max_units:
                raise AnalysisError("TRANSCRIPT_ANALYSIS_LIMIT")
        for index, unit in enumerate(units):
            if index and (unit.start < units[index - 1].start or unit.end < units[index - 1].end):
                raise AnalysisError("UNORDERED_TRANSCRIPT")
        return units

    def generate(
        self, transcript: dict, *, duration_us: int, preset="auto", budget: Budget | None = None
    ) -> list[dict]:
        duration_us = positive_duration(duration_us)
        if not isinstance(preset, str) or preset not in PRESETS:
            raise AnalysisError("INVALID_DURATION_PRESET")
        budget = budget or Budget.start()
        units = self.units(transcript, duration_us, budget)
        minimum, maximum = PRESETS[preset]
        if duration_us < minimum or not units:
            return []
        anchors = [
            index
            for index, unit in enumerate(units)
            if unit.start_boundary
            or index == 0
            or units[index - 1].end_boundary
            or unit.start - units[index - 1].end >= 600_000
        ]
        if len(anchors) > self.max_anchors:
            # Sample across the entire recording rather than exhausting a cap
            # on the first minutes and losing regional diversity.
            anchors = sorted(
                {
                    anchors[round(index * (len(anchors) - 1) / max(1, self.max_anchors - 1))]
                    for index in range(self.max_anchors)
                }
            )
        targets = (
            [22_500_000, 45_000_000, 75_000_000] if preset == "auto" else [(minimum + maximum) // 2]
        )
        result, seen = [], set()
        for anchor in anchors:
            budget.check()
            first = units[anchor]
            endings = []
            for index in range(anchor, len(units)):
                budget.check()
                duration = units[index].end - first.start
                if duration > maximum:
                    break
                if duration >= minimum:
                    endings.append(index)
            if not endings:
                continue
            natural = [
                index
                for index in endings
                if units[index].end_boundary
                or index == len(units) - 1
                or units[index + 1].start - units[index].end >= 400_000
            ]
            allowed = natural or [index for index in endings if units[index].timed_word]
            for target in targets:
                if not allowed:
                    continue
                last_index = min(
                    allowed,
                    key=lambda index: (
                        abs(units[index].end - first.start - target),
                        units[index].end,
                    ),
                )
                last = units[last_index]
                key = (first.start, last.end)
                if key in seen:
                    continue
                # Reject a boundary if another overlapping ASR word would be
                # partially severed. Intervals remain half-open and canonical.
                if any(
                    unit.start < first.start < unit.end or unit.start < last.end < unit.end
                    for unit in units[max(0, anchor - 1) : last_index + 2]
                ):
                    continue
                seen.add(key)
                text = " ".join(unit.text for unit in units[anchor : last_index + 1])
                result.append(
                    {
                        "start_us": first.start,
                        "end_us": last.end,
                        "text": text,
                        "starts_at_boundary": first.start_boundary
                        or anchor == 0
                        or units[anchor - 1].end_boundary,
                        "ends_at_boundary": last_index in natural,
                        "boundary_quality": "segment"
                        if not first.timed_word or not last.timed_word
                        else "word",
                        "segmentation_version": VERSION,
                    }
                )
                if len(result) >= self.max_candidates:
                    return result
        return sorted(result, key=lambda item: (item["start_us"], item["end_us"]))
