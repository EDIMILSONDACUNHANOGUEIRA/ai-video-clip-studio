"""Independent deterministic checks; approval is required before publishing a revision."""

import re
from fractions import Fraction

from backend.schemas.agents import AgentReview
from backend.schemas.editing import EditDecisionList, EditingContext, EditingOptions
from backend.schemas.effects import CreativeTimeline
from workers.ai_editor.autonomy import autonomous_control, validate_autonomous_decision
from workers.ai_editor.compiler import CompiledEdit, TimelineEffects
from workers.ai_editor.director import _evidence
from workers.ai_editor.profiles import editing_profile
from workers.ai_editor.registry import disabled_sound_dependencies, project_interval
from workers.rendering.edl import edit_decision_list
from workers.rendering.media import MediaError


def require(condition):
    if not condition:
        raise ValueError("Editorial invariant failed")


class ReviewerAgent:
    def review_compilation(self, plan, context, options, compiled, *, disabled=()):
        try:
            plan = EditDecisionList.model_validate(plan.model_dump())
            context = EditingContext.model_validate(context.model_dump())
            options = EditingOptions.model_validate(options.model_dump())
            require(isinstance(compiled, CompiledEdit))
            require(all(type(i) is int and 0 <= i < len(plan.timeline) for i in disabled))
            require(
                all(
                    getattr(plan, key) == getattr(context, key)
                    for key in ("video_id", "clip_id", "start_us", "end_us", "source_duration_us")
                )
            )
            require(plan.profile == editing_profile(plan.category.category, options.intensity))
            require(not options.category or options.category == plan.category.category)
            require(
                {e.ref: e for e in plan.evidence}
                == {e.ref: e for e in _evidence(context, plan.timeline)}
            )
            cursor, keep = context.start_us, []
            for index, decision in enumerate(plan.timeline):
                if decision.action.type == "pause_removal" and index not in disabled:
                    if cursor < decision.start_us:
                        keep.append({"start_us": cursor, "end_us": decision.start_us})
                    cursor = decision.end_us
            if cursor < context.end_us:
                keep.append({"start_us": cursor, "end_us": context.end_us})
            require(compiled.edl == edit_decision_list(context.start_us, context.end_us, keep))
            effects = TimelineEffects.model_validate(compiled.effects.model_dump())
            require(effects.duration_us == compiled.edl["output_duration_us"])
            applied = compiled.report["applied_decisions"]
            skipped = compiled.report["skipped_decisions"]
            covered = applied + [item["decision"] for item in skipped]
            require(
                all(type(i) is int for i in covered)
                and sorted(covered) == list(range(len(plan.timeline)))
            )
            dependent_sounds = disabled_sound_dependencies(plan, disabled)
            require(not set(applied).intersection(set(disabled) | dependent_sounds))
            codes = {item["decision"]: item["code"] for item in skipped}
            require(all(codes.get(i) == "DISABLED_BY_USER" for i in disabled))
            require(
                all(
                    codes.get(i) == "ZOOM_DEPENDENCY_DISABLED"
                    for i in dependent_sounds - set(disabled)
                )
            )
            require(
                all(
                    item["code"] == "DISABLED_BY_USER"
                    and item["decision"] in disabled
                    or item["code"] == "ZOOM_DEPENDENCY_DISABLED"
                    and item["decision"] in dependent_sounds - set(disabled)
                    or item["code"] == "SFX_UNAVAILABLE_OR_UNAUTHORIZED"
                    and plan.timeline[item["decision"]].action.type == "sound_effect"
                    for item in skipped
                )
            )
            expected_effects, sound_decisions, audit, autonomous = [], [], [], []
            retained_us = (
                context.end_us
                - context.start_us
                - sum(
                    d.end_us - d.start_us for d in plan.timeline if d.action.type == "pause_removal"
                )
            )
            for index, decision in enumerate(plan.timeline):
                kind = decision.action.type
                if kind == "zoom" and any(
                    ref.startswith("audio:") for ref in decision.action.evidence_refs
                ):
                    from workers.ai_editor.rules import EditingRulesEngine

                    canonical, _ = EditingRulesEngine().plan(context, options, plan.profile)
                    require(decision in canonical)
                validate_autonomous_decision(decision, context, options, plan.profile, retained_us)
                audit.append(
                    {"tool": kind, "decision": index, "status": "applied"}
                    if index in applied
                    else {
                        "tool": kind,
                        "decision": index,
                        "status": "skipped",
                        "code": codes[index],
                    }
                )
                if index not in applied:
                    continue
                spans = project_interval(compiled.edl, decision.start_us, decision.end_us)
                if kind in {"zoom", "caption_emphasis", "transition"}:
                    require(
                        len(spans) == 1
                        and spans[0][1] - spans[0][0] == decision.end_us - decision.start_us
                    )
                    expected_effects.append(
                        {
                            "start_us": spans[0][0],
                            "end_us": spans[0][1],
                            "type": kind,
                            "scale": decision.action.scale if kind == "zoom" else 1.0,
                            "text": decision.action.words[0]
                            if kind == "caption_emphasis"
                            else None,
                            "decision_index": index,
                        }
                    )
                if kind == "sound_effect":
                    sound_decisions.append((decision, spans))
                if kind in {"creative_preset", "visual_asset"}:
                    require(
                        len(spans) == 1
                        and spans[0][1] - spans[0][0] == decision.end_us - decision.start_us
                    )
                    autonomous.append(
                        {"decision": index, "type": kind, "control": autonomous_control(decision)}
                    )
            require(effects.model_dump()["items"] == expected_effects)
            require(compiled.report["effects"] == effects.model_dump())
            require(compiled.report["output_duration_us"] == effects.duration_us)
            require(compiled.report["tools"] == {"version": "editor-tools-v1", "calls": audit})
            require(
                compiled.report.get("autonomous_controls")
                == ({"version": "local-autonomy-v1", "items": autonomous} if autonomous else None)
            )
            for item in autonomous:
                decision = plan.timeline[item["decision"]]
                action = decision.action
                spans = project_interval(compiled.edl, decision.start_us, decision.end_us)
                if item["type"] == "creative_preset":
                    timeline = CreativeTimeline.model_validate(compiled.report["creative_effects"])
                    require(timeline.duration_us == effects.duration_us)
                    matching = [
                        effect
                        for effect in timeline.items
                        if effect.start_us == spans[0][0] and effect.end_us == spans[0][1]
                    ]
                    require(
                        len(matching) == 1
                        and matching[0].name == action.name
                        and matching[0].strength == 0.15
                        and matching[0].region is None
                    )
                else:
                    cues = [
                        cue
                        for cue in compiled.visuals
                        if cue.provenance.get("artifact_id") == action.artifact_id
                    ]
                    require(len(cues) == 1)
                    cue = cues[0]
                    require(
                        (cue.start_us, cue.end_us) == spans[0]
                        and cue.checksum == action.sha256
                        and cue.provenance.get("sha256") == action.sha256
                        and cue.provenance.get("provider") == "local"
                        and cue.provenance.get("license") == "owned"
                        and cue.provenance.get("authorization_declared") is True
                        and cue.provenance.get("normalization") == "asset-normalization-v1"
                        and cue.provenance.get("kind") == action.kind
                        and cue.provenance.get("topic") == action.topic
                        and cue.provenance.get("duration_us") == action.asset_duration_us
                    )
            require(len(compiled.sounds) == len(sound_decisions) <= 3)
            for cue, (decision, spans) in zip(compiled.sounds, sound_decisions, strict=True):
                require(bool(spans))
                require(
                    cue.start_us == spans[0][0]
                    and cue.end_us == min(spans[0][1], spans[0][0] + cue.sound.duration_us)
                    and cue.volume == decision.action.volume
                    and 0 <= cue.start_us < cue.end_us <= effects.duration_us
                    and bool(re.fullmatch(r"[a-f0-9]{64}", cue.sound.checksum))
                )
            require(len(compiled.visuals) <= 3)
            if compiled.report.get("moment_timeline") is not None:
                from backend.schemas.moments import MomentAnalysis, MomentTimeline

                moments = MomentAnalysis.model_validate(compiled.report["moment_analysis"])
                moment_timeline = MomentTimeline.model_validate(compiled.report["moment_timeline"])
                require(options.moment_editing is not None)
                require(moments.duration_us == context.source_duration_us)
                require(moment_timeline.duration_us == compiled.edl["output_duration_us"])
                flags = {
                    "keyword": "keywords",
                    "reaction": "reactions",
                    "whip": "transitions",
                    "glitch": "transitions",
                    "flash_transition": "transitions",
                }
                for item in moment_timeline.items:
                    flag = flags.get(item.name, item.name)
                    enabled = getattr(options.moment_editing, flag)
                    require(enabled == item.name if flag == "transitions" else enabled is True)
                    if item.name == "cta":
                        require(item.text == options.moment_editing.cta_text)
            previous, total = 0, 0
            for cue in compiled.visuals:
                require(
                    0 <= previous <= cue.start_us < cue.end_us <= effects.duration_us
                    and cue.end_us - cue.start_us <= 4_000_000
                    and bool(re.fullmatch(r"[a-f0-9]{64}", cue.checksum))
                )
                total += cue.end_us - cue.start_us
                previous = cue.end_us
            require(total <= effects.duration_us // 4)
            return AgentReview(
                stage="compilation",
                checks=[
                    "source_identity",
                    "canonical_evidence",
                    "source_output_map",
                    "decision_coverage",
                    "tool_results",
                    "asset_budgets",
                ],
            )
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise MediaError(
                "AI_REVIEW_COMPILATION_REJECTED",
                "A revisão técnica encontrou uma inconsistência no plano. Nenhuma nova revisão foi publicada.",
            ) from None

    def review_render(self, compiled, result, *, expected_audio, expected_size=(1080, 1920)):
        try:
            require(type(expected_audio) is bool)
            metadata = result["metadata"]
            expected = compiled.edl["output_duration_us"]
            if compiled.report.get("moment_timeline") is not None:
                from workers.rendering.moment_timing import temporal_map

                mapping = temporal_map(compiled.report["moment_timeline"])
                timeline_items = compiled.report["moment_timeline"]["items"]
                if timeline_items:
                    require(result.get("moment_editing", {}).get("time_map") == mapping)
                    expected = mapping["output_duration_us"]
                    applied = result["moment_editing"]["applied"]
                    skipped = result["moment_editing"]["skipped"]
                    require(
                        sorted(item["operation"] for item in [*applied, *skipped])
                        == list(range(len(timeline_items)))
                    )
                    require(
                        all(
                            item["name"] == timeline_items[item["operation"]]["name"]
                            for item in [*applied, *skipped]
                        )
                    )
            require(result["edit_decision_list"] == compiled.edl)
            require(result["output_duration_us"] == expected)
            require(
                type(metadata["duration_us"]) is int
                and abs(metadata["duration_us"] - expected) <= 70_000
            )
            require(
                (metadata["width"], metadata["height"]) == tuple(expected_size)
                and metadata["video_codec"] == "h264"
                and Fraction(metadata["avg_frame_rate"]) == 30
                and metadata["has_audio"] is expected_audio
                and (not expected_audio or metadata["audio_codec"] == "aac")
            )
            captions = result["captions"]
            require(type(captions["cue_count"]) is int and captions["cue_count"] >= 0)
            allowed_highlights = [
                {"start_us": item.start_us, "end_us": item.end_us, "text": item.text}
                for item in compiled.effects.items
                if item.type == "caption_emphasis"
            ]
            require(
                all(item in allowed_highlights for item in captions.get("emphasis_applied", []))
            )
            return AgentReview(
                stage="render",
                checks=[
                    "rendered_source_output_map",
                    "encoded_duration",
                    "vertical_format",
                    "audio_presence",
                    "caption_alignment",
                ],
            )
        except (ValueError, TypeError, KeyError, AttributeError, ZeroDivisionError):
            raise MediaError(
                "AI_REVIEW_RENDER_REJECTED",
                "A revisão técnica encontrou uma inconsistência no vídeo. Nenhuma nova revisão foi publicada.",
            ) from None
