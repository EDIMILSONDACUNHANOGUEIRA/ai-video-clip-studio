"""Compile source proposals against trusted evidence, then project to output time."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field, model_serializer, model_validator

from backend.schemas.editing import EditDecisionList, EditingContext, EditingOptions, StrictModel
from workers.ai_editor.autonomy import validate_autonomous_decision
from workers.ai_editor.director import _evidence
from workers.ai_editor.profiles import editing_profile
from workers.ai_editor.registry import ToolRegistry, project_interval
from workers.ai_editor.rules import EditingRulesEngine, aligned_word
from workers.ai_editor.sounds import LocalSound
from workers.rendering.edl import edit_decision_list


class OutputEffect(StrictModel):
    start_us: int = Field(ge=0)
    end_us: int = Field(gt=0)
    type: Literal["zoom", "caption_emphasis", "transition"]
    scale: float = Field(default=1.0, ge=1, le=1.25)
    text: str | None = Field(default=None, max_length=500)
    decision_index: int | None = Field(default=None, ge=0, le=255)
    # Eased in/out duration for smart zoom; 0 keeps the legacy step zoom.
    ramp_us: int = Field(default=0, ge=0, le=1_000_000)

    @model_serializer(mode="wrap")
    def legacy_effect(self, handler):
        values = handler(self)
        if values.get("ramp_us") == 0:
            values.pop("ramp_us")
        return values

    @model_validator(mode="after")
    def ramp(self):
        if self.ramp_us and (self.type != "zoom" or 2 * self.ramp_us > self.end_us - self.start_us):
            raise ValueError("Ramp exceeds zoom")
        return self


class TimelineEffects(StrictModel):
    duration_us: int = Field(gt=0, le=120_000_000)
    items: list[OutputEffect] = Field(default_factory=list, max_length=44)

    @model_validator(mode="after")
    def bounds(self):
        previous_zoom, counts = 0, {}
        for effect in self.items:
            if not effect.start_us < effect.end_us <= self.duration_us:
                raise ValueError("Effect outside output")
            counts[effect.type] = counts.get(effect.type, 0) + 1
            if effect.type == "zoom":
                if effect.start_us < previous_zoom or effect.scale <= 1:
                    raise ValueError("Invalid output zoom")
                previous_zoom = effect.end_us
            if effect.type == "transition" and effect.end_us - effect.start_us > 300_000:
                raise ValueError("Transition exceeds discreet limit")
            if effect.type == "caption_emphasis" and not effect.text:
                raise ValueError("Missing emphasized word")
        if (
            counts.get("zoom", 0) > 12
            or counts.get("caption_emphasis", 0) > 24
            or counts.get("transition", 0) > 8
        ):
            raise ValueError("Effect budget exceeded")
        return self


@dataclass(frozen=True)
class SoundCue:
    start_us: int
    end_us: int
    volume: float
    sound: LocalSound


@dataclass(frozen=True)
class CompiledEdit:
    edl: dict
    effects: TimelineEffects
    sounds: tuple[SoundCue, ...]
    report: dict
    visuals: tuple = ()


def _project(edl, start, end):
    return project_interval(edl, start, end)


def compile_edit(
    plan,
    context,
    options,
    *,
    library=None,
    expected_sounds=None,
    disabled_decisions=(),
    tool_calls=None,
):
    plan = EditDecisionList.model_validate(plan.model_dump())
    context = EditingContext.model_validate(context.model_dump())
    options = EditingOptions.model_validate(options.model_dump())
    if any(type(i) is not int or not 0 <= i < len(plan.timeline) for i in disabled_decisions):
        raise ValueError("Invalid manual decision")
    disabled = set(disabled_decisions)
    for key in ("video_id", "clip_id", "source_duration_us", "start_us", "end_us"):
        if getattr(plan, key) != getattr(context, key):
            raise ValueError("Plan source identity mismatch")
    if plan.profile != editing_profile(plan.category.category, options.intensity):
        raise ValueError("Untrusted preset")
    if options.category and plan.category.category != options.category:
        raise ValueError("Category differs from explicit choice")
    if {e.ref: e for e in plan.evidence} != {e.ref: e for e in _evidence(context, plan.timeline)}:
        raise ValueError("Evidence differs from canonical source")
    rules = EditingRulesEngine()
    allowed, _ = rules.plan(context, options, plan.profile)
    # Recompute each eligible accent from its retained grounded zoom. Validate the
    # actual sound subset rather than selecting again, preserving legitimate saved
    # plans whose optional accent selection predates this planner.
    allowed = [decision for decision in allowed if decision.action.type != "sound_effect"]
    if options.sound_effects and options.zoom:
        sounds = [decision for decision in plan.timeline if decision.action.type == "sound_effect"]
        maximum = 1 if plan.profile.sfx_frequency == "rare" else 3
        if len(sounds) > maximum or any(
            after.start_us - before.start_us < 5_000_000
            for before, after in zip(sounds, sounds[1:], strict=False)
        ):
            raise ValueError("Unsafe deterministic sound budget")
        pauses = [decision for decision in plan.timeline if decision.action.type == "pause_removal"]
        for decision in plan.timeline:
            if decision.action.type == "zoom":
                allowed.extend(
                    rules.canonical_sound_effects([decision, *pauses], context, plan.profile)
                )
    safe = {(d.start_us, d.end_us, d.action.model_dump_json()) for d in allowed}
    retained_us = (
        context.end_us
        - context.start_us
        - sum(d.end_us - d.start_us for d in plan.timeline if d.action.type == "pause_removal")
    )
    removed = []
    for index, decision in enumerate(plan.timeline):
        action = decision.action
        enabled = {
            "caption": options.captions,
            "caption_emphasis": options.captions and options.caption_emphasis,
            "zoom": options.zoom,
            "pause_removal": options.remove_pauses,
            "transition": options.transitions,
            "sound_effect": options.sound_effects,
            "creative_preset": options.creative_presets,
            "visual_asset": options.local_visual_assets,
        }[action.type]
        if not enabled:
            raise ValueError("Plan contains a disabled action")
        validate_autonomous_decision(decision, context, options, plan.profile, retained_us)
        if action.type in {"caption", "pause_removal", "transition", "sound_effect"}:
            if (decision.start_us, decision.end_us, action.model_dump_json()) not in safe:
                raise ValueError("Unsafe deterministic decision")
        if action.type == "zoom":
            refs = [e for e in plan.evidence if e.ref in action.evidence_refs]
            segment_grounded = any(
                e.ref.startswith("segment:")
                and e.start_us <= decision.start_us < decision.end_us <= e.end_us
                for e in refs
            )
            measured_grounded = (
                decision.start_us,
                decision.end_us,
                action.model_dump_json(),
            ) in safe and any(e.ref.startswith("audio:") for e in refs)
            if not segment_grounded and not measured_grounded:
                raise ValueError("Zoom must lie inside a trusted segment")
        if action.type == "caption_emphasis":
            for ref in action.evidence_refs:
                if ref.startswith("word:"):
                    _, segment_index, word_index = ref.split(":")
                    aligned_word(context, int(segment_index), int(word_index))
        if action.type == "pause_removal" and index not in disabled:
            removed.append(decision)
    cursor, keep = context.start_us, []
    for pause in removed:
        if cursor < pause.start_us:
            keep.append({"start_us": cursor, "end_us": pause.start_us})
        cursor = pause.end_us
    if cursor < context.end_us:
        keep.append({"start_us": cursor, "end_us": context.end_us})
    edl = edit_decision_list(context.start_us, context.end_us, keep)
    effects, sound_values, applied, skipped, tools = ToolRegistry().execute(
        plan,
        edl,
        calls=tool_calls,
        library=library,
        expected_sounds=expected_sounds,
        disabled=disabled,
    )
    sounds = [SoundCue(*values) for values in sound_values]
    autonomous = tools.pop("autonomous_controls", None)
    if options.smart_zoom:
        from workers.ai_editor.smart_zoom import ramp_for

        effects = [
            {**e, "ramp_us": ramp_for(e["start_us"], e["end_us"])} if e["type"] == "zoom" else e
            for e in effects
        ]
    timeline = TimelineEffects(
        duration_us=edl["output_duration_us"],
        items=[OutputEffect.model_validate(effect) for effect in effects],
    )
    return CompiledEdit(
        edl,
        timeline,
        tuple(sounds),
        {
            "version": "ffmpeg-ai-compiler-v1",
            "executed": False,
            "tools": tools,
            "applied_decisions": applied,
            "skipped_decisions": skipped,
            "output_duration_us": edl["output_duration_us"],
            "effects": timeline.model_dump(),
            "sounds": [
                {
                    **cue.sound.attribution,
                    "start_us": cue.start_us,
                    "end_us": cue.end_us,
                    "volume": cue.volume,
                }
                for cue in sounds
            ],
            **({"autonomous_controls": autonomous} if autonomous else {}),
        },
    )
