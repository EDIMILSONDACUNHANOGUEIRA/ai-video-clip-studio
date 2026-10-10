"""Category direction from actual moments, with per-item opt-ins and exact EDL projection."""

import re

from backend.schemas.moments import (
    MomentAnalysis,
    MomentEditingOptions,
    MomentOperation,
    MomentTimeline,
)
from workers.ai_editor.registry import project_interval
from workers.ai_editor.thumbnail_text import shorten

CATEGORY_FEATURES = {
    "gameplay": ("punch_in", "shake", "flash", "slow_replay", "progress", "category_layout"),
    "podcast": ("punch_in", "hook", "progress", "keywords", "waveform", "category_layout"),
    "interview": ("punch_in", "hook", "progress", "keywords", "waveform", "category_layout"),
    "vlog": ("punch_in", "reactions", "keywords", "cta", "transitions"),
    "storytelling": ("hook", "keywords", "progress", "cta"),
    "motivational": ("punch_in", "hook", "keywords", "cta"),
    "educational": ("hook", "keywords", "progress"),
    "technology": ("hook", "keywords", "progress"),
    "tutorial": ("hook", "keywords", "progress"),
    "product": ("hook", "keywords", "cta"),
    "news": ("hook", "keywords", "progress"),
}
PROFANITY = frozenset({"porra", "caralho", "merda", "foda", "fuck", "shit"})


def safe_plain(text, maximum=80):
    return shorten("".join(c for c in text if ord(c) >= 32 and c not in "{}<>\\"), maximum)


def describe_moment_categories():
    return {
        "version": "moment-categories-v1",
        "categories": CATEGORY_FEATURES,
        "catalog": [
            "punch_in",
            "shake",
            "flash",
            "speed_ramp",
            "freeze_text",
            "whip",
            "glitch",
            "flash_transition",
            "slow_replay",
            "hook",
            "progress",
            "cta",
            "loop",
            "keyword",
            "reaction",
            "profanity_beep",
            "waveform",
        ],
        "all_features_opt_in": True,
        "stickers": "original_procedural_owned",
        "sfx": "verified_local_library_only",
    }


def compile_moment_timeline(
    analysis,
    options,
    *,
    edl,
    transcript,
    category,
    allow_zoom=True,
    allow_transitions=True,
    audio_locked=False,
    captions_locked=False,
):
    analysis = MomentAnalysis.model_validate(
        analysis.model_dump() if hasattr(analysis, "model_dump") else analysis
    )
    options = MomentEditingOptions.model_validate(
        options.model_dump() if hasattr(options, "model_dump") else options
    )
    items, warnings = [], list(analysis.warnings)
    duration = edl["output_duration_us"]
    temporal = []

    def add(name, a, b, evidence, *, text=None, reaction=None, strength=0.2):
        a, b = max(0, a), min(duration, b)
        if a >= b or len(items) >= 24:
            return False
        if name in {"slow_replay", "speed_ramp", "freeze_text", "loop"}:
            if any(a < end and b > start for start, end in temporal):
                return False
            extra = sum(
                (i.end_us - i.start_us) * 2 for i in items if i.name == "slow_replay"
            ) + sum(i.end_us - i.start_us for i in items if i.name == "loop")
            extra += (b - a) * 2 if name == "slow_replay" else b - a if name == "loop" else 0
            if duration + extra > 120_000_000:
                warnings.append("TEMPORAL_EFFECT_SKIPPED_DURATION_BUDGET")
                return False
            temporal.append((a, b))
        items.append(
            MomentOperation(
                name=name,
                start_us=a,
                end_us=b,
                evidence=evidence,
                text=text,
                reaction=reaction,
                strength=strength,
            )
        )
        return True

    segments = transcript.get("segments", [])
    visible = [
        (index, s)
        for index, s in enumerate(segments)
        if s["start_us"] < edl["source_end_us"] and s["end_us"] > edl["source_start_us"]
    ]
    title = options.hook_text or next(
        (safe_plain(s["text"], 80) for _, s in visible if len(s["text"].strip()) >= 3), None
    )
    if options.hook and title and not captions_locked:
        add(
            "hook",
            0,
            min(duration, 4_000_000),
            ["manual_hook" if options.hook_text else "existing_transcript_opening"],
            text=title,
        )
    if options.progress:
        add("progress", 0, duration, ["exact_output_duration"])
    if options.waveform and not audio_locked:
        add("waveform", 0, duration, ["rendered_audio_waveform"])
    if options.cta and not captions_locked:
        add(
            "cta",
            max(0, duration - 2_000_000),
            duration,
            ["explicit_user_cta"],
            text=options.cta_text,
        )
    if options.loop:
        add("loop", 0, min(500_000, duration // 10), ["explicit_repeat_opening_audio_video"])
    priorities = (
        {"game_action": 0, "audio_peak": 1, "shout": 2, "punchline": 3, "laugh": 4}
        if category == "gameplay"
        else {"punchline": 0, "laugh": 1, "shout": 2, "audio_peak": 3, "game_action": 4}
    )
    ordered = sorted(
        analysis.items, key=lambda m: (priorities.get(m.type, 9), -m.intensity, m.start_us)
    )
    accents, replay_added = [], False
    for moment in ordered:
        spans = project_interval(edl, moment.start_us, moment.end_us)
        if len(spans) != 1:
            continue
        a, b = spans[0]
        if any(abs(a - other) < 6_000_000 for other in accents):
            continue
        if moment.type not in {"punchline", "laugh", "shout", "game_action", "audio_peak"}:
            continue
        ev = [f"moment:{moment.type}:{moment.start_us}", *moment.evidence[:3]]
        stop = min(duration, a + min(1_500_000, max(300_000, b - a)))
        if options.punch_in and allow_zoom:
            add("punch_in", a, stop, ev, strength=0.15)
        if category == "gameplay" and moment.type in {"game_action", "audio_peak", "shout"}:
            if options.shake:
                add("shake", a, min(duration, a + 300_000), ev, strength=0.15)
            if options.flash:
                add("flash", a, min(duration, a + 100_000), ev, strength=0.1)
            if options.slow_replay and not replay_added and not audio_locked:
                replay_added = add(
                    "slow_replay", a, min(duration, a + min(1_000_000, max(250_000, b - a))), ev
                )
        if options.speed_ramp and not audio_locked and stop - a >= 600_000:
            add("speed_ramp", a, stop, ev)
        segment = (
            segments[moment.segment_index]
            if moment.segment_index is not None and moment.segment_index < len(segments)
            else None
        )
        if segment is None:
            # Energy peaks are measured independently of ASR. Overlay text still comes only
            # from the existing sentence that actually overlaps the source moment.
            overlapping = [
                s
                for _, s in visible
                if s["start_us"] < moment.end_us and s["end_us"] > moment.start_us
            ]
            if overlapping:
                segment = max(
                    overlapping,
                    key=lambda s: (
                        min(s["end_us"], moment.end_us) - max(s["start_us"], moment.start_us)
                    ),
                )
        if options.freeze_text and segment and not captions_locked:
            add(
                "freeze_text",
                a,
                min(duration, a + 400_000),
                ev,
                text=safe_plain(segment["text"], 60),
            )
        if options.keywords and segment and not captions_locked:
            words = re.findall(r"[\wáéíóúâêôãõç]{4,}", segment["text"])
            if words:
                add(
                    "keyword",
                    a,
                    min(duration, a + 800_000),
                    ev,
                    text=safe_plain(max(words, key=len), 24),
                )
        if options.reactions and moment.type in {"laugh", "shout", "punchline"}:
            add(
                "reaction",
                a,
                min(duration, a + 700_000),
                ev,
                reaction="smile" if moment.type == "laugh" else "surprise",
            )
        accents.append(a)
        if len(accents) >= max(1, min(4, duration // 15_000_000)):
            break
    if options.transitions != "none" and allow_transitions:
        boundaries = [span["output_start_us"] for span in edl["intervals"][1:]]
        for source_time in analysis.scene_boundaries_us:
            projected = project_interval(edl, source_time, source_time + 1)
            if projected:
                boundaries.append(projected[0][0])
        for boundary in sorted(set(boundaries))[:4]:
            if 100_000 <= boundary <= duration - 100_000:
                add(
                    options.transitions,
                    boundary - 100_000,
                    boundary + 100_000,
                    ["measured_scene_or_retained_edl_cut"],
                )
    if options.profanity_beep and not audio_locked:
        count = 0
        for index, segment in visible:
            for word in segment.get("words", []):
                text = re.sub(r"\W", "", word.get("text", "").lower())
                if text not in PROFANITY:
                    continue
                a, b = word.get("start_us"), word.get("end_us")
                if (
                    word.get("timestamp_source") != "asr_word"
                    or type(a) is not int
                    or type(b) is not int
                    or b <= a
                ):
                    warnings.append("PROFANITY_WORD_ALIGNMENT_REQUIRED")
                    continue
                spans = project_interval(edl, a, b)
                if len(spans) == 1 and count < 8:
                    add("profanity_beep", spans[0][0], spans[0][1], [f"aligned_asr_word:{index}"])
                    count += 1
    if options.category_layout:
        warnings.append("LAYOUT_USES_ANONYMOUS_FACES_NOT_VERIFIED_ACTIVE_SPEAKER")
    if options.interpolate_replay:
        warnings.append("RIFE_REQUIRES_EXISTING_VERIFIED_WEIGHTS_AND_BOUNDED_REPLAY")
    return MomentTimeline(
        duration_us=duration,
        items=items,
        warnings=sorted(set(warnings))[:24],
        interpolation_requested=options.interpolate_replay,
    )
