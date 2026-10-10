"""Worker-only planning/replay. Revisions are published after verified rendering."""

import copy
import json
from dataclasses import replace
from uuid import UUID, uuid5

from sqlalchemy import select

from backend.models import MediaArtifact, Scene
from backend.schemas.editing import EditDecisionList, EditingOptions
from backend.schemas.understanding import VideoUnderstanding, VisualContext
from storage import create_storage
from workers.ai_editor import DirectorAgent, ReviewerAgent, build_editing_context
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.editor_controls import (
    boundary_locked,
    editor_locks,
    locked_decisions,
    restore_locked_fields,
    smart_caption_settings,
    with_editor,
)
from workers.ai_editor.effects_registry import (
    ColorAgent,
    EffectsAgent,
    EffectsRegistry,
    MotionAgent,
    TransitionAgent,
)
from workers.ai_editor.specialized import SpecializedEditingAgents
from workers.ai_editor.understanding import VideoUnderstandingAgent
from workers.ai_editor.visual_context import VisualContextBuilder
from workers.assets.editing import ProjectSoundLibrary, compile_visuals, own_visual_catalog
from workers.pacing.audio import AudioAnalyzer
from workers.rendering.media import FFmpegRunner, MediaError
from workers.scoring.control import Budget


def finalize_ai_report(report, result):
    """Distinguish renderable proposals from effects actually applied to captions."""
    compilation = report["compilation"]
    highlights = result["captions"].get("emphasis_applied", [])
    output_effects = compilation["effects"]["items"]
    applied = list(compilation["applied_decisions"])
    skipped = list(compilation["skipped_decisions"])
    for index in list(applied):
        decision = report["proposal"]["timeline"][index]
        kind = decision["action"]["type"]
        missing = kind == "caption" and result["captions"]["cue_count"] == 0
        if kind == "caption_emphasis":
            text = decision["action"]["words"][0]
            # Canonical->output projection has already been checked by the compiler.
            missing = not any(
                e["decision_index"] == index
                and e["type"] == kind
                and e["text"] == text
                and {"start_us": e["start_us"], "end_us": e["end_us"], "text": text} in highlights
                for e in output_effects
            )
        if missing:
            applied.remove(index)
            skipped.append({"decision": index, "code": "CAPTION_NOT_PRESENT_OR_NOT_ALIGNED"})
    compilation.update(
        executed=True,
        applied_decisions=applied,
        skipped_decisions=skipped,
        render_warnings=result.get("warnings", []),
        output_duration_us=result["output_duration_us"],
        caption_cue_count=result["captions"]["cue_count"],
    )
    if result.get("moment_editing") is not None:
        compilation["moment_render"] = result["moment_editing"]
        compilation["base_output_duration_us"] = compilation["moment_timeline"]["duration_us"]
    if compilation.get("tools"):
        codes = {item["decision"]: item["code"] for item in skipped}
        for call in compilation["tools"]["calls"]:
            if call["decision"] in codes:
                call.update(status="skipped", code=codes[call["decision"]])


def _load_plan(sessions, verified_path, plan_id, project_id, clip_id):
    """A saved plan of this clip: (options, proposal, stored document)."""
    with sessions() as session:
        artifact = session.get(MediaArtifact, UUID(plan_id))
        if (
            not artifact
            or artifact.project_id != project_id
            or artifact.kind != "AI_EDIT_PLAN"
            or artifact.metadata_json.get("clip_id") != clip_id
        ):
            raise ValueError("Plan ownership mismatch")
        plan_path = verified_path(artifact.storage_key, artifact.checksum)
    if plan_path.stat().st_size > 512 * 1024:
        raise ValueError("Plan size")
    stored = json.loads(plan_path.read_text(encoding="utf-8"))
    return (
        EditingOptions.model_validate(stored["options"]),
        EditDecisionList.model_validate_json(json.dumps(stored["proposal"])),
        stored,
    )


def _trim_captions(document, start, end):
    if document.get("captions"):
        document["captions"] = [
            c for c in document["captions"] if c["start_us"] >= start and c["end_us"] <= end
        ]


def _scene_globals(document, before, intent, report, plan, options, project_id, sessions):
    """Scene edits keep whole-clip settings unless the intent is explicitly global."""
    from backend.schemas.editor_controls import EditorLocks
    from workers.ai_editor.asset_agents import MusicAgent
    from workers.ai_editor.scene_edit import next_crop_mode

    restore_locked_fields(
        document,
        before,
        EditorLocks(
            captions=intent != "better_captions",
            crop=intent != "change_framing",
            audio=intent != "change_music",
        ),
    )
    changes = []
    if intent == "change_framing":
        mode = next_crop_mode(before.get("crop_mode", "auto"))
        document.update(crop_mode=mode, crop_x=None, crop_y=None)
        changes.append({"field": "crop_mode", "value": mode})
    elif intent == "change_music":
        music, selection = MusicAgent().choose(
            document,
            project_id,
            sessions,
            plan.profile,
            enabled=True,
            replace=True,
        )
        document.update(music)
        changes.append({"field": "music_asset_id", "code": selection.get("code")})
    elif intent == "better_captions":
        speakers = bool((document.get("advanced") or {}).get("speaker_analysis"))
        settings = smart_caption_settings(
            plan.profile.category, subject_layout=options.subject_aware_layout, speakers=speakers
        )
        document["editor"] = with_editor(
            document, smart_captions={**settings, "keyword_emphasis": True}
        )
        changes.append({"field": "editor.smart_captions", "value": "enabled"})
    return {
        **(report or {}),
        "global_changes": changes,
        "applies_to_whole_clip": intent in {"change_framing", "change_music", "better_captions"},
    }


def _brand_captions(document, project_id, sessions):
    """The brand caption preset wins over the category profile's style."""
    from backend.models import Project
    from backend.schemas.brand import BrandKit

    with sessions() as session:
        project = session.get(Project, project_id)
        kit = (project.config or {}).get("brand_kit") if project is not None else None
    if not kit:
        return {"applied": False, "code": "BRAND_KIT_NOT_CONFIGURED"}
    brand = BrandKit.model_validate(kit)
    if brand.caption_preset:
        document["caption_style"] = brand.caption_preset
    return {
        "applied": True,
        "name": brand.name,
        "caption_preset": brand.caption_preset,
        "colors_applied_at_render": True,
    }


def _beat_sync(document, compiled, plan, project_id, sessions, locks):
    """Slide owned music so measured beats meet existing cuts; cuts never move."""
    from backend.models import MusicAsset
    from workers.ai_editor.beat_sync import beat_grid, edit_events, plan_beat_sync

    if locks is not None and locks.audio:
        return {"applied": False, "code": "AUDIO_LOCKED"}
    if not document.get("music_asset_id"):
        return {"applied": False, "code": "NO_MUSIC_SELECTED"}
    if "__ai_music" not in document and document.get("music_offset_us", 0) != 0:
        return {"applied": False, "code": "MANUAL_MUSIC_OFFSET_PRESERVED"}
    with sessions() as session:
        asset = session.get(MusicAsset, UUID(document["music_asset_id"]))
        if asset is None or asset.project_id != project_id or not asset.duration_us:
            return {"applied": False, "code": "MUSIC_UNAVAILABLE"}
        rhythm, music_duration = (asset.media_metadata or {}).get("rhythm"), asset.duration_us
    report = plan_beat_sync(
        beat_grid(rhythm),
        edit_events(compiled.edl, compiled.report["effects"]["items"]),
        category=plan.profile.category,
        output_duration_us=compiled.edl["output_duration_us"],
        music_duration_us=music_duration,
    )
    if report["applied"]:
        document["music_offset_us"] = report["music_offset_us"]
    return report


def prepare_ai_edit(
    target,
    transcript,
    prepared_audio,
    *,
    configuration,
    settings,
    sessions,
    duration,
    video_id,
    original_job_id,
    job_id,
    project_id,
    workspace,
    verified_path,
    remaining,
    cancelled,
    audio_origin_us,
    source=None,
    source_metadata=None,
):
    if not settings.ai_editor_enabled:
        raise MediaError("AI_EDITOR_DISABLED", "A edição automática está desativada.")
    document = target["document"]
    saved = document.get("__ai_edit")
    new = "ai_edit_options" in configuration
    expected_sounds = None
    saved_audio_processing = None
    controls = configuration.get("ai_edit_controls", {}) if new else {}
    if new:
        # A new automatic edit is a new state, not a copy made by undo/redo.
        document.pop("__history", None)
    before_ai = copy.deepcopy(document)
    smart_cut_report, lock_report, thumbnail_text = None, [], None
    samples = None
    vision_report = None
    try:
        locks = editor_locks(document)
        if new and not controls.get("source_plan_id"):
            options = EditingOptions.model_validate(configuration["ai_edit_options"])
        else:
            with sessions() as session:
                artifact = session.get(
                    MediaArtifact,
                    UUID(controls["source_plan_id"] if new else saved["plan_artifact_id"]),
                )
                allowed = {target["revision_id"]}
                restored = (document.get("__history") or {}).get("restored_revision_id")
                if not new and restored:
                    # Undo/redo copies keep the plan of the revision they restore.
                    from backend.models import ClipRevision

                    origin = session.get(ClipRevision, UUID(restored))
                    if (
                        origin is not None
                        and str(origin.clip_id) == target["clip_id"]
                        and origin.document.get("__ai_edit") == saved
                    ):
                        allowed.add(restored)
                if (
                    not artifact
                    or artifact.project_id != project_id
                    or artifact.kind != "AI_EDIT_PLAN"
                    or artifact.metadata_json.get("clip_id") != target["clip_id"]
                    or (not new and artifact.metadata_json.get("revision_id") not in allowed)
                ):
                    raise ValueError("Plan ownership mismatch")
                plan_path = verified_path(artifact.storage_key, artifact.checksum)
            if plan_path.stat().st_size > 512 * 1024:
                raise ValueError("Plan size")
            stored = json.loads(plan_path.read_text(encoding="utf-8"))
            options = EditingOptions.model_validate(stored["options"])
            plan = EditDecisionList.model_validate_json(json.dumps(stored["proposal"]))
            if new:
                if options != EditingOptions.model_validate(configuration["ai_edit_options"]):
                    raise ValueError("Manual replay options mismatch")
                if (plan.start_us, plan.end_us) != (document["start_us"], document["end_us"]):
                    # Adopting a previewed plan keeps its speech-safe boundaries.
                    document["start_us"], document["end_us"] = plan.start_us, plan.end_us
                    _trim_captions(document, plan.start_us, plan.end_us)
            else:
                controls = stored.get("controls", {})
                saved_audio_processing = stored["compilation"].get("audio_processing")
                expected_sounds = {
                    s["asset_id"]: s["sha256"] for s in stored["compilation"]["sounds"]
                }
        with sessions() as session:
            scenes = [
                {"start_us": s.start_us, "end_us": s.end_us, "change_score": float(s.change_score)}
                for s in session.scalars(
                    select(Scene)
                    .where(Scene.job_id == original_job_id)
                    .order_by(Scene.start_us)
                    .limit(15000)
                )
            ]
        scene_edit = (
            configuration.get("scene_edit") if new and not controls.get("source_plan_id") else None
        )
        base_plan = scene_report = None
        if scene_edit:
            from workers.ai_editor.scene_edit import REQUIRES_BASE_PLAN

            if saved:
                options, base_plan, _ = _load_plan(
                    sessions,
                    verified_path,
                    saved["plan_artifact_id"],
                    project_id,
                    target["clip_id"],
                )
            elif scene_edit["intent"] in REQUIRES_BASE_PLAN:
                raise ValueError("Scene removal requires a saved automatic plan")
        if new and not controls.get("source_plan_id") and options.smart_cut and not scene_edit:
            from workers.pacing.smart_cut import plan_smart_cut

            smart_cut_report = plan_smart_cut(
                transcript,
                start_us=document["start_us"],
                end_us=document["end_us"],
                source_duration_us=duration,
                safe_margin_us=getattr(settings, "cut_safe_margin_ms", 120) * 1000,
                scenes=scenes,
            )
            start, end = smart_cut_report["start_us"], smart_cut_report["end_us"]
            if boundary_locked(locks, document["start_us"], start):
                start = document["start_us"]
                smart_cut_report["warnings"].append("START_KEPT_FOR_LOCKED_SCENE")
            if boundary_locked(locks, document["end_us"], end):
                end = document["end_us"]
                smart_cut_report["warnings"].append("END_KEPT_FOR_LOCKED_SCENE")
            smart_cut_report["applied"] = (start, end) != (document["start_us"], document["end_us"])
            smart_cut_report.update(start_us=start, end_us=end)
            if smart_cut_report["applied"]:
                document["start_us"], document["end_us"] = start, end
                if document.get("captions"):
                    document["captions"] = [
                        c
                        for c in document["captions"]
                        if c["start_us"] >= start and c["end_us"] <= end
                    ]
        audio = None
        if prepared_audio:
            audio_path = (
                verified_path(prepared_audio["storage_key"], prepared_audio["checksum"])
                if prepared_audio
                else None
            )
            audio = AudioAnalyzer(min_pause_us=700_000).analyze(
                audio_path,
                duration_us=duration,
                offset_us=audio_origin_us,
                budget=Budget.start(
                    seconds=remaining(settings.analysis_timeout_seconds), cancelled=cancelled
                ),
            )
        context = build_editing_context(
            transcript,
            {"scenes": scenes},
            video_id=video_id,
            source_duration_us=duration,
            start_us=document["start_us"],
            end_us=document["end_us"],
            clip_id=UUID(target["clip_id"]),
            audio_result=audio,
        )
        if new and not controls.get("source_plan_id"):
            samples = None
            from workers.ai_editor.landmarks import VisualLandmarkService
            from workers.semantic.indexer import SemanticMediaIndexer

            if source is not None and source_metadata is not None:
                samples = VisualContextBuilder().build(
                    source,
                    source_metadata,
                    context,
                    runner=FFmpegRunner(
                        settings.ffmpeg_path,
                        settings.ffprobe_path,
                        timeout_seconds=min(20, remaining(settings.analysis_timeout_seconds)),
                    ),
                    check=lambda: remaining(settings.analysis_timeout_seconds),
                    landmarks=VisualLandmarkService.from_settings(settings)
                    if options.subject_aware_layout
                    or (
                        getattr(settings, "mediapipe_enabled", True)
                        and getattr(settings, "visual_offline_verified", False)
                        and getattr(settings, "mediapipe_face_model_path", None)
                    )
                    else None,
                )
            semantic = SemanticMediaIndexer.from_settings(
                settings,
                create_storage(settings) if getattr(settings, "openclip_enabled", False) else None,
                project_id,
                lambda: remaining(settings.analysis_timeout_seconds),
            )
            if samples is not None and getattr(settings, "openclip_enabled", False):
                from backend.schemas.semantic_visual import SemanticVisualSummary

                summary = SemanticVisualSummary.model_validate(
                    semantic.describe_samples(
                        samples.images, tuple(f.time_us for f in samples.context.frames)
                    )
                )
                samples = replace(
                    samples,
                    context=VisualContext.model_validate(
                        {
                            **samples.context.model_dump(),
                            "semantic": summary.model_dump(),
                        }
                    ),
                )
            understanding = VideoUnderstandingAgent().analyze(
                context, visual=samples.context if samples else None, category=options.category
            )
            director = DirectorAgent.from_settings(settings)
            director.timeout_seconds = min(
                director.timeout_seconds, remaining(settings.analysis_timeout_seconds)
            )
            visual_catalog = (
                own_visual_catalog(
                    context,
                    project_id,
                    sessions,
                    semantic_indexer=semantic,
                    verified_path=verified_path,
                )
                if options.local_visual_assets and not controls.get("visual_assets")
                else ()
            )
            if options.moment_editing is not None:
                from workers.ai_editor.moment_vision import MomentVisionAdapter

                vision_report = MomentVisionAdapter(settings).suggest(
                    images=samples.images if samples else (),
                    catalog=visual_catalog,
                    transcript_text=" ".join(
                        segment.text
                        for segment in context.segments
                        if segment.start_us < context.end_us and segment.end_us > context.start_us
                    ),
                    check=lambda: remaining(settings.analysis_timeout_seconds),
                )
                selected_id = (vision_report.get("direction") or {}).get("broll_artifact_id")
                if (
                    selected_id
                    and not controls.get("visual_assets")
                    and not (locks and locks.broll)
                ):
                    asset = next(
                        (item for item in visual_catalog if item.artifact_id == selected_id), None
                    )
                    if asset:
                        for segment_index in asset.eligible_segment_indices:
                            segment = context.segments[segment_index]
                            start, end = (
                                max(segment.start_us, context.start_us),
                                min(segment.end_us, context.end_us),
                            )
                            end = min(
                                end,
                                start + min(2_000_000, (context.end_us - context.start_us) // 4),
                            )
                            if start < end:
                                controls = {
                                    **controls,
                                    "visual_assets": [
                                        {
                                            "artifact_id": selected_id,
                                            "start_us": start,
                                            "end_us": end,
                                        }
                                    ],
                                }
                                vision_report["broll_application"] = (
                                    "owned_asset_proposed_requires_compile_validation"
                                )
                                break
            if getattr(settings, "openclip_enabled", False):
                from backend.schemas.semantic_visual import SemanticCatalogMatch

                understanding = VideoUnderstanding.model_validate(
                    {
                        **understanding.model_dump(),
                        "semantic_catalog": [
                            SemanticCatalogMatch.model_validate(item).model_dump()
                            for item in semantic.catalog_report()
                        ],
                    }
                )
            if scene_edit:
                from workers.ai_editor.scene_edit import intent_options

                direct_options = intent_options(options, scene_edit["intent"])
            else:
                direct_options = options
            directed = director.direct(
                context,
                EditingOptions.model_validate(
                    {
                        **direct_options.model_dump(),
                        "creative_presets": direct_options.creative_presets
                        and not controls.get("creative_effects"),
                        "local_visual_assets": direct_options.local_visual_assets
                        and not controls.get("visual_assets"),
                    }
                ),
                understanding=understanding,
                images=samples.images if samples else (),
                visual_catalog=visual_catalog,
            )
            plan = directed.plan
            from workers.ai_editor.thumbnail_text import ThumbnailTextAgent

            spoken = " ".join(
                s.text
                for s in context.segments
                if s.start_us < context.end_us and s.end_us > context.start_us
            )
            wants_thumbnails = bool((document.get("advanced") or {}).get("thumbnails"))
            thumbnail_text = ThumbnailTextAgent(
                director.provider if wants_thumbnails else None,
                getattr(director.provider, "selected_model", director.model),
                timeout_seconds=max(1, min(15, remaining(settings.analysis_timeout_seconds))),
            ).suggest(understanding, spoken)
            if scene_edit:
                from workers.ai_editor.scene_edit import merge_scene

                plan, options, scene_report = merge_scene(
                    base_plan,
                    plan,
                    context,
                    start_us=scene_edit["start_us"],
                    end_us=scene_edit["end_us"],
                    intent=scene_edit["intent"],
                    options=options,
                )
                directed = DirectorAgent.replay(plan)
        else:
            directed = DirectorAgent.replay(plan)
            understanding = None
        # Explicit placements/presets take precedence over saved autonomous choices.
        overridden = [
            index
            for index, decision in enumerate(plan.timeline)
            if decision.action.type == "visual_asset"
            and controls.get("visual_assets")
            or decision.action.type == "creative_preset"
            and controls.get("creative_effects")
        ]
        locked, lock_report = locked_decisions(plan, locks) if new else ([], [])
        if overridden or locked:
            controls = {
                **controls,
                "disabled_decisions": sorted(
                    set(controls.get("disabled_decisions", [])).union(overridden, locked)
                ),
            }
        compiled = compile_edit(
            plan,
            context,
            options,
            library=ProjectSoundLibrary(
                settings.sfx_library_root,
                controls.get("sound_asset_ids", []),
                project_id,
                sessions,
                verified_path,
            ),
            expected_sounds=expected_sounds,
            disabled_decisions=controls.get("disabled_decisions", []),
            tool_calls=directed.calls,
        )
        if saved_audio_processing is not None and not new:
            compiled.report["audio_processing"] = saved_audio_processing
        autonomous = compiled.report.get("autonomous_controls", {}).get("items", [])
        auto_visuals = [item["control"] for item in autonomous if item["type"] == "visual_asset"]
        auto_creative = [
            item["control"] for item in autonomous if item["type"] == "creative_preset"
        ]
        expected_assets = {
            action.artifact_id: {
                "sha256": action.sha256,
                "kind": action.kind,
                "topic": action.topic,
                "duration_us": action.asset_duration_us,
            }
            for item in autonomous
            if item["type"] == "visual_asset"
            for action in [plan.timeline[item["decision"]].action]
        }
        if vision_report and vision_report.get("broll_application"):
            from workers.ai_editor.registry import project_interval

            selected_id = (vision_report.get("direction") or {}).get("broll_artifact_id")
            placements = controls.get("visual_assets", [])
            valid = all(
                len(project_interval(compiled.edl, p["start_us"], p["end_us"])) == 1
                and project_interval(compiled.edl, p["start_us"], p["end_us"])[0][1]
                - project_interval(compiled.edl, p["start_us"], p["end_us"])[0][0]
                == p["end_us"] - p["start_us"]
                for p in placements
            )
            if not valid:
                controls = {**controls, "visual_assets": []}
                vision_report["broll_application"] = "skipped_removed_interval"
            else:
                asset = next(item for item in visual_catalog if item.artifact_id == selected_id)
                expected_assets[selected_id] = {
                    "sha256": asset.sha256,
                    "kind": asset.kind,
                    "topic": asset.topic,
                    "duration_us": asset.duration_us,
                }
        visuals = compile_visuals(
            [*controls.get("visual_assets", []), *auto_visuals],
            compiled,
            context,
            project_id,
            sessions,
            verified_path,
            expected_assets=expected_assets,
        )
        compiled = replace(compiled, visuals=visuals)
        compiled.report["visuals"] = [
            {
                **cue.provenance,
                "start_us": cue.start_us,
                "end_us": cue.end_us,
                "decision": "LOCAL_LLM_OWNED_ASSET"
                if cue.provenance["artifact_id"] in expected_assets
                else "USER_SELECTED_PUBLIC_ASSET",
            }
            for cue in visuals
        ]
        compiled.report["creative_effects"] = (
            EffectsAgent()
            .compile([*controls.get("creative_effects", []), *auto_creative], compiled.edl)
            .model_dump(mode="json")
        )
        if options.moment_editing is not None:
            from backend.schemas.moments import MomentAnalysis
            from workers.ai_editor.moment_direction import compile_moment_timeline
            from workers.ai_editor.moments import MomentDetector

            if not new and stored.get("compilation", {}).get("moment_analysis"):
                moment_analysis = MomentAnalysis.model_validate(
                    stored["compilation"]["moment_analysis"]
                )
            else:
                moment_analysis = MomentDetector().analyze(
                    duration_us=duration,
                    transcript=transcript,
                    audio=audio,
                    scenes=scenes,
                    provider=director.provider
                    if new and not controls.get("source_plan_id")
                    else None,
                    model=getattr(director.provider, "selected_model", director.model)
                    if new and not controls.get("source_plan_id")
                    else "",
                    timeout_seconds=max(1, min(15, remaining(settings.analysis_timeout_seconds))),
                    check=lambda: remaining(settings.analysis_timeout_seconds),
                )
            compiled.report["moment_analysis"] = moment_analysis.model_dump(mode="json")
            moment_options = options.moment_editing
            direction = (vision_report or {}).get("direction") or {}
            if direction.get("title") and moment_options.hook and not moment_options.hook_text:
                moment_options = moment_options.model_copy(update={"hook_text": direction["title"]})
            moment_timeline = compile_moment_timeline(
                moment_analysis,
                moment_options,
                edl=compiled.edl,
                transcript=transcript,
                category=plan.category.category,
                allow_zoom=options.zoom and not (locks and locks.crop),
                allow_transitions=options.transitions,
                audio_locked=bool(locks and locks.audio),
                captions_locked=bool(locks and locks.captions),
            )
            if direction.get("reaction") and moment_options.reactions:
                from backend.schemas.moments import MomentTimeline

                values = moment_timeline.model_dump(mode="json")
                values["items"] = [
                    {**item, "reaction": direction["reaction"]}
                    if item["name"] == "reaction"
                    else item
                    for item in values["items"]
                ]
                moment_timeline = MomentTimeline.model_validate(values)
            compiled.report["moment_timeline"] = moment_timeline.model_dump(mode="json")
            compiled.report["moment_vision"] = (
                vision_report
                or (stored.get("compilation", {}).get("moment_vision") if not new else None)
                or {"applied": False, "code": "NOT_REQUESTED"}
            )
            from workers.ai_editor.category_layout import detect_category_layout

            if not new and stored.get("compilation", {}).get("moment_layout"):
                compiled.report["moment_layout"] = stored["compilation"]["moment_layout"]
                compiled.report["moment_layout_report"] = stored["compilation"].get(
                    "moment_layout_report", {}
                )
            else:
                layout, layout_report = detect_category_layout(
                    plan.category.category,
                    options.moment_editing,
                    samples.context if samples else None,
                    images=samples.images if samples else (),
                    manual_crop=document.get("crop_mode", "auto"),
                    crop_locked=bool(locks and locks.crop),
                )
                compiled.report["moment_layout_report"] = layout_report
                if layout:
                    compiled.report["moment_layout"] = layout.model_dump(mode="json")
        review = ReviewerAgent().review_compilation(
            plan,
            context,
            options,
            compiled,
            disabled=controls.get("disabled_decisions", []),
        )
    except (ValueError, KeyError, TypeError, IndexError, OSError, AttributeError):
        raise MediaError(
            "AI_PLAN_INVALID", "O plano de edição não corresponde às evidências da fonte."
        ) from None
    if new:
        target["revision_id"] = str(uuid5(job_id, "ai-clip-revision"))
        target["ai_new_revision"] = True
        plan_id = str(uuid5(job_id, "ai-edit-plan"))
        values, agent_report = SpecializedEditingAgents().configure(
            document,
            plan,
            options,
            understanding or VideoUnderstandingAgent().analyze(context, category=options.category),
            context,
            controls.get("disabled_decisions", []),
        )
        document.update(values)
        if options.moment_editing is not None:
            moment_options = options.moment_editing
            if moment_options.color != "preserve":
                advanced = dict(document.get("advanced") or {})
                if advanced.get("color") is None:
                    from backend.schemas.color import ColorProfile

                    preset = {
                        "cinema": "cinematic_soft",
                        "vibrant": "vibrant",
                        "vintage": "vintage",
                    }[moment_options.color]
                    document["advanced"] = {
                        **advanced,
                        "color": ColorProfile(preset=preset).model_dump(mode="json"),
                    }
                    agent_report["moment_color"] = {
                        "requested": preset,
                        "applied_at_render": False,
                        "requires": "existing_enabled_ocio",
                    }
                else:
                    agent_report["moment_color"] = {
                        "applied": False,
                        "code": "MANUAL_COLOR_PRESERVED",
                    }
        from workers.ai_editor.asset_agents import MusicAgent

        music_document, music_selection = MusicAgent().choose(
            document,
            project_id,
            sessions,
            plan.profile,
            enabled=options.auto_music and not controls.get("source_plan_id"),
        )
        document.update(music_document)
        agent_report["music"] = music_selection
        if options.smart_captions:
            smart_settings = smart_caption_settings(
                plan.profile.category,
                subject_layout=options.subject_aware_layout,
                speakers=bool((document.get("advanced") or {}).get("speaker_analysis")),
            )
            smart_settings["keyword_emphasis"] = (
                smart_settings["keyword_emphasis"] and options.caption_emphasis
            )
            document["editor"] = with_editor(
                document,
                smart_captions=smart_settings,
            )
        elif new:
            editor = dict(document.get("editor") or {})
            editor.pop("smart_captions", None)
            if editor:
                document["editor"] = editor
            else:
                document.pop("editor", None)
        brand_report = None
        if (document.get("editor") or {}).get("brand_kit"):
            brand_report = _brand_captions(document, project_id, sessions)
        color_template = None
        if options.template_color:
            from workers.ai_editor.templates import template_color

            advanced = dict(document.get("advanced") or {})
            color_template = {"applied": False, "preset": None}
            if advanced.get("color") is not None:
                color_template["code"] = "MANUAL_COLOR_PRESERVED"
            elif (profile_color := template_color(plan.profile.category)) is None:
                color_template["code"] = "NO_SAFE_COLOR_FOR_CATEGORY"
            else:
                document["advanced"] = {**advanced, "color": profile_color}
                color_template.update(
                    applied=True, preset=profile_color["preset"], code="TEMPLATE_COLOR_SELECTED"
                )
        beat_report = None
        if options.beat_sync:
            beat_report = _beat_sync(document, compiled, plan, project_id, sessions, locks)
        if scene_edit:
            agent_report["scene_edit"] = _scene_globals(
                document,
                before_ai,
                scene_edit["intent"],
                scene_report,
                plan,
                options,
                project_id,
                sessions,
            )
        restored = restore_locked_fields(document, before_ai, locks)
        agent_report["editor_controls"] = {
            "version": "editor-controls-report-v1",
            "smart_cut": smart_cut_report,
            "smart_zoom": getattr(director.rules, "smart_zoom_report", None)
            if options.smart_zoom and not controls.get("source_plan_id")
            else None,
            "smart_captions": (document.get("editor") or {}).get("smart_captions"),
            "beat_sync": beat_report,
            "template_color": color_template,
            "brand_kit": brand_report,
            "thumbnail_text": thumbnail_text,
            "locks": {"disabled_decisions": lock_report, "restored_fields": restored},
        }
        agent_report.update(
            motion=MotionAgent().assess(plan, compiled.report["creative_effects"]["items"]),
            color=ColorAgent().assess(understanding or VideoUnderstandingAgent().analyze(context)),
            transitions=TransitionAgent().assess(plan),
            effects={
                "catalog_version": EffectsRegistry.version,
                "presets": len(compiled.report["creative_effects"]["items"]),
            },
        )
        agent_report["color"]["auto_grade_applied"] = any(
            value.get("name") == "color_grade" for value in auto_creative
        ) and any(
            value.get("name") == "color_grade"
            for value in compiled.report["creative_effects"]["items"]
        )
        document["__ai_edit"] = {
            "plan_artifact_id": plan_id,
            "content_url": f"/v1/artifacts/{plan_id}/content",
            "category": plan.category.category,
            "intensity": plan.profile.intensity,
        }
    else:
        plan_id = saved["plan_artifact_id"]
        agent_report = {"mode": "saved_revision_replay"}
    return (
        compiled,
        {
            "version": "ai-edit-export-v1",
            "options": options.model_dump(mode="json"),
            "controls": controls,
            "proposal": plan.model_dump(mode="json"),
            "compilation": compiled.report,
            "specialized_agents": agent_report,
            "workflow": {
                "version": "director-tools-reviewer-v1",
                "director": "generated" if new and not controls.get("source_plan_id") else "replay",
                "compilation_review": review.model_dump(mode="json"),
            },
            **(
                {
                    "understanding": understanding.model_dump(mode="json"),
                    "director_runtime": {
                        "provider": director.provider.name
                        if director.provider
                        else "deterministic",
                        "model": getattr(director.provider, "selected_model", director.model),
                        "visual_mode": getattr(director.provider, "vision_status", "text_features"),
                        "llm_status": plan.llm_status,
                    },
                }
                if understanding
                else {}
            ),
        },
        plan_id,
        new,
    )
