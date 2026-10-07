"""Re-edit one scene: keep the saved plan outside it, change only the inside.

The merged plan keeps the base category/profile, is re-bounded by the same
rules engine (spacing, budgets, sound derivation) and is validated as a whole,
so a scene edit can never exceed the limits of a full automatic edit.
"""

from __future__ import annotations

from backend.schemas.editing import (
    EditDecisionList,
    EditingDecision,
    EditingOptions,
    ZoomAction,
)
from workers.ai_editor.director import _evidence
from workers.ai_editor.rules import EditingRulesEngine

SCENE_INTENTS = (
    "more_dynamic", "cleaner", "remove_effects", "swap_broll", "change_sfx",
    "better_captions", "change_framing", "change_music",
)
# Intents that change whole-clip settings; they cannot be limited to one scene.
GLOBAL_INTENTS = frozenset({"change_framing", "change_music"})
REMOVE_IN_SCENE = {
    "cleaner": {"zoom", "sound_effect", "transition", "creative_preset", "visual_asset"},
    "remove_effects": {
        "zoom", "caption_emphasis", "sound_effect", "transition", "creative_preset",
        "visual_asset",
    },
    "swap_broll": {"visual_asset"},
    "change_sfx": {"sound_effect"},
    "more_dynamic": {"zoom", "caption_emphasis", "sound_effect", "transition"},
    "better_captions": {"caption_emphasis"},
}
ADD_FROM_NEW = {
    "more_dynamic": {"zoom", "caption_emphasis", "transition"},
    "better_captions": {"caption_emphasis"},
}
REQUIRES_BASE_PLAN = frozenset({"cleaner", "remove_effects", "swap_broll", "change_sfx"})
MORE_INTENSE = {
    "soft": "professional", "natural": "professional", "professional": "dynamic",
    "dynamic": "high", "high": "high", "high_energy": "high_energy",
}


def intent_options(base: EditingOptions, intent: str) -> EditingOptions:
    """Options for the fresh proposal whose in-scene decisions may be adopted."""
    values = base.model_dump()
    if intent == "more_dynamic":
        values.update(intensity=MORE_INTENSE[base.intensity], zoom=True, captions=True,
                      caption_emphasis=True, smart_zoom=True)
    elif intent == "better_captions":
        values.update(captions=True, caption_emphasis=True, smart_captions=True)
    return EditingOptions.model_validate(values)


def compile_options(base: EditingOptions, timeline) -> EditingOptions:
    """Base intensity/category with every action type of the merged plan enabled."""
    present = {d.action.type for d in timeline}
    values = base.model_dump()
    for kind, flag in (("zoom", "zoom"), ("caption_emphasis", "caption_emphasis"),
                       ("transition", "transitions"), ("sound_effect", "sound_effects")):
        if kind in present:
            values[flag] = True
    if "caption_emphasis" in present:
        values["captions"] = True
    return EditingOptions.model_validate(values)


def merge_scene(base_plan, new_plan, context, *, start_us, end_us, intent, options):
    if intent not in SCENE_INTENTS:
        raise ValueError("Unknown scene intent")
    if not context.start_us <= start_us < end_us <= context.end_us:
        raise ValueError("Scene outside clip")
    reference = base_plan or new_plan
    profile = reference.profile

    def inside(decision):
        return decision.start_us < end_us and decision.end_us > start_us

    remove = REMOVE_IN_SCENE.get(intent, set())
    base_timeline = (
        list(base_plan.timeline)
        if base_plan is not None
        else [d for d in new_plan.timeline if d.action.type == "caption"]
    )
    kept = [d for d in base_timeline if not (inside(d) and d.action.type in remove)]
    added = []
    for decision in new_plan.timeline:
        if (
            decision.action.type in ADD_FROM_NEW.get(intent, set())
            and start_us <= decision.start_us < decision.end_us <= end_us
        ):
            if decision.action.type == "zoom" and decision.action.scale > profile.max_zoom_scale:
                decision = EditingDecision(
                    start_us=decision.start_us, end_us=decision.end_us,
                    action=ZoomAction(**{**decision.action.model_dump(),
                                         "scale": profile.max_zoom_scale}),
                )
            added.append(decision)
    merged = [d for d in kept + added if d.action.type != "sound_effect"]
    options = compile_options(options, merged)
    rules = EditingRulesEngine()
    timeline = rules.merge_suggestions([], merged, context, options, profile)
    if intent in {"cleaner", "remove_effects", "change_sfx"}:
        timeline = [d for d in timeline if not (d.action.type == "sound_effect" and inside(d))]
    # Base accents are kept only where their deterministic zoom still exists.
    timeline = sorted(timeline, key=lambda d: (d.start_us, d.end_us))
    plan = EditDecisionList(
        video_id=context.video_id,
        clip_id=context.clip_id,
        source_duration_us=context.source_duration_us,
        start_us=context.start_us,
        end_us=context.end_us,
        category=reference.category,
        profile=profile,
        audio_policy=reference.audio_policy,
        evidence=_evidence(context, timeline),
        timeline=timeline,
        llm_status=new_plan.llm_status,
        warnings=sorted(set(reference.warnings) | {"SCENE_EDIT_MERGED_PLAN"}),
    )
    report = {
        "version": "scene-edit-v1",
        "intent": intent,
        "scene": {"start_us": start_us, "end_us": end_us},
        "removed_in_scene": sum(1 for d in base_timeline if inside(d) and d.action.type in remove),
        "added_in_scene": sum(1 for d in timeline if inside(d) and d.action.type in ADD_FROM_NEW.get(intent, set())),
        "outside_preserved": sum(1 for d in base_timeline if not inside(d)),
        "base_plan": base_plan is not None,
        "partial_render": False,
    }
    return plan, options, report


def next_crop_mode(mode: str) -> str:
    return {"auto": "center", "center": "fit", "fit": "auto"}.get(mode, "auto")
