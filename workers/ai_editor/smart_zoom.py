"""Contextual, sparse zoom planning (opt-in ``smart_zoom``).

Zoom is proposed only where the transcript, measured audio energy and sampled
framing agree that emphasis helps; never on a fixed clock. Spacing, budget and
scene-cut guards are stricter than the category profile, and the compiler
adds eased ramps so the movement is never an abrupt jump.
"""

from __future__ import annotations

import statistics

from backend.schemas.editing import EditingDecision, ZoomAction
from workers.ai_editor.category_detector import intersects, normalized_text

MIN_SPACING_US = 6_000_000
ZOOMS_PER_MINUTE = 4
MIN_DURATION_US = 1_200_000
MAX_DURATION_US = 2_400_000
SCENE_GUARD_US = 600_000
CLOSE_UP_FACE_HEIGHT = 0.45
WIDE_FACE_HEIGHT = 0.15
RAMP_US = 350_000


def ramp_for(start_us: int, end_us: int) -> int:
    return min(RAMP_US, (end_us - start_us) // 3)


class SmartZoomPlanner:
    def plan(self, context, profile, visual=None, keywords=frozenset()):
        visible = [
            (index, item) for index, item in enumerate(context.segments) if intersects(item, context)
        ]
        bins = context.audio.bins if context.audio and context.audio.available else []
        median = statistics.median([b.rms for b in bins]) if bins else None
        frames = list(visual.frames) if visual is not None else []
        scenes = [s.start_us for s in context.scenes if context.start_us < s.start_us < context.end_us]
        report = {"version": "smart-zoom-v1", "selected": [], "skipped": {}}

        def skip(reason):
            report["skipped"][reason] = report["skipped"].get(reason, 0) + 1

        candidates = []
        for index, segment in visible:
            start = max(context.start_us, segment.start_us)
            end = min(context.end_us, segment.end_us)
            reasons, score = [], 0.0
            words = {normalized_text(w.text) for w in segment.words}
            if index in context.key_segment_indices or words & keywords:
                score += 2
                reasons.append("key_phrase")
            if "!" in segment.text or "?" in segment.text:
                score += 1
                reasons.append("exclamation_or_question")
            if median:
                energy = [b.rms for b in bins if b.start_us < end and b.end_us > start]
                if energy:
                    ratio = statistics.fmean(energy) / max(median, 1e-6)
                    if ratio >= 1.3:
                        score += 1
                        reasons.append("energy_peak")
                    elif ratio <= 0.7:
                        score -= 1
                        reasons.append("calm_delivery")
            nearby = [f for f in frames if start - 1_000_000 <= f.time_us <= end + 1_000_000]
            heights = [face.height for f in nearby for face in f.faces] + [
                box.height for f in nearby if f.landmarks for box in f.landmarks.boxes
                if box.kind in {"face", "head"}
            ]
            if heights and max(heights) >= CLOSE_UP_FACE_HEIGHT:
                skip("already_close_up")
                continue
            if heights and max(heights) <= WIDE_FACE_HEIGHT:
                score += 0.5
                reasons.append("wide_framing")
            if score < 2:
                skip("insufficient_emphasis")
                continue
            # Never start right after a cut nor run across the next one.
            for boundary in scenes:
                # A cut just before or shortly after the start moves the zoom past it.
                if start - SCENE_GUARD_US < boundary < start + MIN_DURATION_US + 200_000:
                    start = boundary + SCENE_GUARD_US
            end = min(end, start + MAX_DURATION_US)
            for boundary in scenes:
                if start < boundary < end:
                    end = boundary - 200_000
            if end - start < MIN_DURATION_US:
                skip("scene_cut_too_close")
                continue
            candidates.append((score, start, end, index, reasons))
        duration = context.end_us - context.start_us
        budget = min(12, max(1, duration * ZOOMS_PER_MINUTE // 60_000_000))
        spacing = max(profile.zoom_interval_us, MIN_SPACING_US)
        chosen = []
        for score, start, end, index, reasons in sorted(candidates, key=lambda c: (-c[0], c[1])):
            if len(chosen) >= budget:
                skip("budget")
                continue
            if any(abs(start - other[1]) < spacing or (start < other[2] and end > other[1])
                   for other in chosen):
                skip("spacing")
                continue
            chosen.append((score, start, end, index, reasons))
        decisions = []
        for score, start, end, index, reasons in sorted(chosen, key=lambda c: c[1]):
            strong = score >= 3
            scale = profile.max_zoom_scale if strong else round(1 + (profile.max_zoom_scale - 1) * 0.6, 3)
            if scale <= 1:
                continue
            decisions.append(
                EditingDecision(
                    start_us=start,
                    end_us=end,
                    action=ZoomAction(
                        scale=scale,
                        evidence_refs=[f"segment:{index}"],
                        reason="Zoom contextual: "
                        + ", ".join(reasons)
                        + "; espaçamento, cortes de cena e enquadramento verificados.",
                    ),
                )
            )
            report["selected"].append(
                {"segment": index, "start_us": start, "end_us": end, "scale": scale, "reasons": reasons}
            )
        return decisions, report
