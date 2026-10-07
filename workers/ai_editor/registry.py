"""Explicit editorial capabilities; no dynamic imports, shell, network or LLM code."""

from dataclasses import dataclass
from types import MappingProxyType

from backend.schemas.agents import DirectedEdit, ToolCall
from workers.ai_editor.asset_agents import SoundEffectAgent
from workers.ai_editor.autonomy import autonomous_control
from workers.ai_editor.sounds import LocalSoundLibrary


def project_interval(edl, start, end):
    result = []
    for span in edl["intervals"]:
        a, b = max(start, span["source_start_us"]), min(end, span["source_end_us"])
        if a < b:
            offset = span["output_start_us"] - span["source_start_us"]
            result.append((a + offset, b + offset))
    return result


def disabled_sound_dependencies(plan, disabled):
    """A manually omitted zoom also omits its matching deterministic accent."""
    omitted = {
        (decision.start_us, tuple(decision.action.evidence_refs))
        for index, decision in enumerate(plan.timeline)
        if index in disabled and decision.action.type == "zoom"
    }
    return {
        index
        for index, decision in enumerate(plan.timeline)
        if decision.action.type == "sound_effect"
        and (decision.start_us, tuple(decision.action.evidence_refs)) in omitted
    }


@dataclass(frozen=True)
class ToolResult:
    effect: dict | None = None
    sound: tuple | None = None
    skipped: str | None = None
    control: dict | None = None


def _record(decision, intervals, library, expected_sounds):
    # Captions and approved pause intervals are consumed by the existing renderer/EDL.
    return ToolResult()


def _effect(decision, intervals, library, expected_sounds):
    if len(intervals) != 1 or (
        intervals[0][1] - intervals[0][0] != decision.end_us - decision.start_us
    ):
        raise ValueError("Effect overlaps a removed interval")
    start, end = intervals[0]
    action = decision.action
    return ToolResult(
        effect={
            "start_us": start,
            "end_us": end,
            "type": action.type,
            "scale": action.scale if action.type == "zoom" else 1.0,
            "text": action.words[0] if action.type == "caption_emphasis" else None,
        }
    )


def _sound(decision, intervals, library, expected_sounds):
    action = decision.action
    expected = expected_sounds.get(action.asset_id) if expected_sounds is not None else None
    sound = (
        SoundEffectAgent().resolve(library, action.asset_id, expected)
        if isinstance(library, LocalSoundLibrary)
        and (expected_sounds is None or expected is not None)
        else None
    )
    if not sound:
        return ToolResult(skipped="SFX_UNAVAILABLE_OR_UNAUTHORIZED")
    if not intervals:
        raise ValueError("Sound outside retained source")
    return ToolResult(
        sound=(
            intervals[0][0],
            min(intervals[0][1], intervals[0][0] + sound.duration_us),
            action.volume,
            sound,
        )
    )


def _autonomous(decision, intervals, library, expected_sounds):
    if (
        len(intervals) != 1
        or intervals[0][1] - intervals[0][0] != decision.end_us - decision.start_us
    ):
        raise ValueError("Autonomous control overlaps removed source")
    return ToolResult(control=autonomous_control(decision))


class EditingToolRegistry:
    version = "editor-tools-v1"
    # Extension is a reviewed source change, never a name supplied to eval/importlib.
    _handlers = MappingProxyType(
        {
            "caption": _record,
            "pause_removal": _record,
            "zoom": _effect,
            "caption_emphasis": _effect,
            "transition": _effect,
            "sound_effect": _sound,
            "creative_preset": _autonomous,
            "visual_asset": _autonomous,
        }
    )

    def names(self):
        return tuple(self._handlers)

    def execute(self, plan, edl, *, calls=None, library=None, expected_sounds=None, disabled=()):
        directed = DirectedEdit(
            plan=plan,
            calls=calls
            if calls is not None
            else [ToolCall(tool=d.action.type, decision=i) for i, d in enumerate(plan.timeline)],
        )
        # Strict models contain mutable lists; validate again at the execution boundary.
        directed = DirectedEdit.model_validate(directed.model_dump())
        dependent_sounds = disabled_sound_dependencies(directed.plan, disabled)
        effects, sounds, applied, skipped, audit, controls = [], [], [], [], [], []
        for call in directed.calls:
            index, decision = call.decision, directed.plan.timeline[call.decision]
            handler = self._handlers.get(call.tool)
            if handler is None:
                raise ValueError("Unsupported editorial tool")
            result = (
                ToolResult(skipped="DISABLED_BY_USER")
                if index in disabled
                else ToolResult(skipped="ZOOM_DEPENDENCY_DISABLED")
                if index in dependent_sounds
                else handler(
                    decision,
                    project_interval(edl, decision.start_us, decision.end_us),
                    library,
                    expected_sounds,
                )
            )
            record = {"tool": call.tool, "decision": index, "status": "applied"}
            if result.skipped:
                skipped.append({"decision": index, "code": result.skipped})
                record.update(status="skipped", code=result.skipped)
            else:
                applied.append(index)
                if result.effect:
                    effects.append({**result.effect, "decision_index": index})
                if result.sound:
                    sounds.append(result.sound)
                    if len(sounds) > 3:
                        raise ValueError("Sound effect budget exceeded")
                if result.control:
                    controls.append(
                        {"decision": index, "type": call.tool, "control": result.control}
                    )
            audit.append(record)
        result = {"version": self.version, "calls": audit}
        if controls:
            result["autonomous_controls"] = {"version": "local-autonomy-v1", "items": controls}
        return effects, sounds, applied, skipped, result


# Historical import remains compatible with saved plans and integrations.
ToolRegistry = EditingToolRegistry
