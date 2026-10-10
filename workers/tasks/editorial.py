"""Modular transcription, deterministic analysis and versioned clip rendering."""

import hashlib
import json
import time
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import select

from backend.core.errors import DomainError
from backend.models import Clip, ClipRevision, MediaArtifact, Transcript
from backend.services.editorial import transcript_document
from workers.ai_editor.asset_agents import MusicAgent
from workers.ai_editor.quality_gate import quality_gate
from workers.rendering.media import FFmpegRunner, MediaAbort, MediaError


def initial_document(candidate, configuration):
    return {
        "start_us": candidate["start_us"],
        "end_us": candidate["end_us"],
        "caption_style": configuration.get("caption_style", "Bold"),
        "font_size": 64,
        "caption_x": 0.5,
        "caption_y": 0.82,
        "max_words": 5,
        "crop_mode": configuration.get("crop_mode", "auto"),
        "zoom": 1,
        "crop_x": None,
        "crop_y": None,
        "volume": 1,
        "captions": None,
        "music_asset_id": None,
        "music_volume": 0.15,
        "music_offset_us": 0,
        "music_ducking": True,
        "remove_silence": False,
        "silence_min_us": 700_000,
        "silence_padding_us": 150_000,
        **({"font_family": configuration["font_family"]} if configuration.get("font_family") else {}),
        **({"font_size": configuration["font_size"], "max_words": configuration["max_words"],
            "__category_package": configuration["category_package"]}
           if configuration.get("category_package") else {}),
        **({"output_format": configuration["output_format"]} if configuration.get("output_format") not in (None, "9:16") else {}),
    }


def caption_entries_for_interval(entries, start_us, end_us):
    """Keep canonical timestamps, but hand the renderer only intersecting entries."""
    return [item for item in entries if item["start_us"] < end_us and item["end_us"] > start_us]


def prepare_editorial(
    source,
    workspace,
    media,
    configuration,
    project_config,
    settings,
    sessions,
    *,
    video_id,
    storage,
    update,
    cancelled,
    deadline,
    job_id=None,
):
    def remaining(limit):
        seconds = min(limit, deadline - time.monotonic())
        if seconds <= 0 or cancelled():
            raise MediaAbort(
                "LEASE_LOST" if cancelled() else "JOB_TIMEOUT", "A execução foi interrompida."
            )
        return seconds

    mode = configuration.get("pipeline", "media_preparation")
    preview = configuration.get("preview") if mode == "render" else None
    preview_size = None
    if preview is not None:
        if preview.get("width") not in (360, 540):
            raise MediaError("PREVIEW_SIZE_INVALID", "A prévia aceita 360p ou 540p.")
        preview_size = (preview["width"], preview["width"] * 16 // 9)
    items = list(media.get("artifacts", []))
    data = {}
    duration = media["source_metadata"]["duration_us"]
    prepared_audio = None
    project_id = None
    if mode == "render":
        with sessions() as session:
            revision = session.get(ClipRevision, UUID(configuration["revision_id"]))
            clip = session.get(Clip, UUID(configuration["clip_id"]))
            if not clip or not revision or revision.clip_id != clip.id or clip.video_id != video_id:
                raise MediaError("REVISION_INVALID", "Revisão de clip indisponível.")
            document = dict(revision.document)
            project_id = clip.project_id
            row = session.scalar(select(Transcript).where(Transcript.job_id == clip.job_id))
            transcript = transcript_document(session, row) if row else {"segments": []}
            original_job_id = clip.job_id
            if (
                document.get("remove_silence", False)
                or "ai_edit_options" in configuration
                or document.get("__ai_edit")
            ):
                prepared_audio = session.scalar(
                    select(MediaArtifact).where(
                        MediaArtifact.job_id == clip.job_id, MediaArtifact.kind == "AUDIO"
                    )
                )
                if prepared_audio:
                    prepared_audio = {
                        "storage_key": prepared_audio.storage_key,
                        "checksum": prepared_audio.checksum,
                    }
            render_targets = [
                {"document": document, "revision_id": str(revision.id), "clip_id": str(clip.id)}
            ]
        data["rerender"] = render_targets[0]
    else:
        from workers.transcription import FasterWhisperTranscriber

        audio = next((a for a in items if a["kind"] == "audio"), None)
        update("TRANSCRIBING", 12, "TRANSCRIBING")
        if audio:
            transcriber = FasterWhisperTranscriber(
                settings.asr_model_path,
                timeout_seconds=remaining(settings.asr_timeout_seconds),
                cpu_threads=settings.asr_cpu_threads,
            )
            transcript = transcriber.transcribe(
                Path(audio["path"]),
                source_origin_us=media["source_metadata"].get("audio_origin_us") or 0,
                source_duration_us=duration,
                language=configuration.get("language"),
                progress=lambda e: update(
                    "TRANSCRIBING",
                    min(34, 12 + int(22 * e.get("processed_us", 0) / max(1, duration))),
                    "TRANSCRIBING",
                ),
            )
        else:
            transcript = {
                "status": "NO_AUDIO",
                "language": None,
                "language_probability": None,
                "text": "",
                "segments": [],
                "model": {},
                "quality": {"reason": "no_audio_stream"},
                "timeline": {"source_origin_us": 0},
            }
        data["transcript"] = transcript
        path = workspace / "transcript.json"
        with path.open("x", encoding="utf-8") as stream:
            json.dump(transcript, stream, ensure_ascii=False, allow_nan=False)
        items.append(
            {
                "kind": "transcript",
                "path": str(path),
                "mime_type": "application/json",
                "metadata": {"language": transcript.get("language")},
            }
        )
        update("TRANSCRIBING", 35, "TRANSCRIBING")
        if mode == "transcription":
            return items, data, {"outcome": transcript["status"].lower()}

        from workers.scoring.pipeline import analyze

        proxy = next(a for a in items if a["kind"] == "proxy")
        update("ANALYZING", 40, "ANALYZING")
        analysis = analyze(
            Path(proxy["path"]),
            Path(audio["path"]) if audio else None,
            transcript,
            duration_us=duration,
            preset=configuration.get("duration_preset", project_config.get("duration_preset", "auto")),
            max_clips=configuration.get("max_clips", 3),
            cancelled=cancelled,
            timeout_seconds=remaining(settings.analysis_timeout_seconds),
            include_audio_bins=configuration.get("clip_producer", False),
            progress=lambda stage, percent: update(
                stage.upper(), 35 + int(percent * 0.25), "ANALYZING"
            ),
        )
        for candidate in analysis.get("candidates", []):
            candidate["id"] = str(uuid4())
        from workers.llm import LLMError, OllamaProvider, OpenAICompatibleProvider, enrich_analysis

        provider = None
        try:
            if settings.llm_provider == "ollama":
                provider = OllamaProvider(settings.ollama_url)
            elif settings.llm_provider == "openai_compatible":
                provider = OpenAICompatibleProvider(settings.llm_base_url)
            analysis = enrich_analysis(
                analysis, provider=provider, model=settings.llm_model, timeout_seconds=remaining(15)
            )
        except LLMError as exc:
            analysis["llm"] = {
                "status": "FALLBACK",
                "code": exc.code,
                "applied": False,
                "selection_recomputed": False,
            }
        if analysis["llm"]["applied"]:
            from workers.scoring.selector import ClipSelector

            analysis["candidates"] = ClipSelector().select(
                analysis["candidates"],
                duration_us=duration,
                max_clips=configuration.get("max_clips", 3),
            )
            analysis["llm"]["selection_recomputed"] = True
        if configuration.get("clip_producer", False):
            from workers.scoring.producer import produce_clips

            update("ANALYZING", 55, "AI_PRODUCING")
            producer = None
            model = ""
            if settings.clip_producer_enabled:
                if settings.director_ollama_enabled:
                    producer = OllamaProvider(settings.ollama_url, output_tokens=1024,
                                              cpu_threads=settings.director_cpu_threads)
                    model = settings.director_ollama_model
                elif settings.llm_provider == "ollama":
                    producer, model = provider, settings.llm_model
            bins = analysis.pop("producer_audio_bins", None)
            analysis = produce_clips(
                analysis, transcript, duration_us=duration,
                preset=configuration.get("duration_preset", project_config.get("duration_preset", "auto")),
                max_clips=configuration.get("max_clips", 3),
                provider=producer, model=model, audio_bins=bins, cancelled=cancelled,
                timeout_seconds=remaining(settings.clip_producer_timeout_seconds),
            )
        data["analysis"] = analysis
        render_targets = []
        for candidate in analysis.get("candidates", []):
            if candidate.get("selected"):
                candidate.update(
                    clip_id=str(uuid4()),
                    revision_id=str(uuid4()),
                    document=initial_document(candidate, configuration),
                )
                render_targets.append(candidate)
        report = workspace / "analysis.json"
        with report.open("x", encoding="utf-8") as stream:
            json.dump(analysis, stream, ensure_ascii=False, allow_nan=False)
        items.append(
            {
                "kind": "analysis",
                "path": str(report),
                "mime_type": "application/json",
                "metadata": {
                    "version": analysis.get("analysis_version"),
                    "llm_status": analysis["llm"]["status"],
                    **({"producer_status": analysis["producer"]["status"]} if "producer" in analysis else {}),
                },
            }
        )
        update("SELECTING", 60, "SELECTING")
        if mode == "analysis":
            return items, data, {"outcome": analysis.get("outcome", "selected")}

    from workers.rendering.clips import ClipRenderer

    words = [
        word for segment in transcript.get("segments", []) for word in segment.get("words", [])
    ]
    from workers.ai_editor.landmarks import VisualLandmarkService

    face_service = VisualLandmarkService.from_settings(settings)
    face_service.pose_model_path = None  # Reframing needs faces only.
    renderer = ClipRenderer(
        FFmpegRunner(
            settings.ffmpeg_path, settings.ffprobe_path, remaining(settings.render_timeout_seconds)
        ), landmark_service=face_service, moment_settings=settings,
    )

    def verified_path(key, expected_checksum):
        # No copy for local storage; object storage copies into this attempt (hash checked below).
        try:
            path = storage.materialize(key, workspace.parent)
        except (FileNotFoundError, DomainError):
            raise MediaError("EDITOR_MEDIA_MISSING", "Mídia da edição indisponível.") from None
        digest = hashlib.sha256()
        try:
            with path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    remaining(settings.render_timeout_seconds)
                    digest.update(chunk)
        except OSError:
            raise MediaError("EDITOR_MEDIA_MISSING", "Mídia da edição indisponível.") from None
        if digest.hexdigest() != expected_checksum:
            raise MediaError(
                "EDITOR_MEDIA_CHANGED", "A mídia da edição não corresponde ao upload validado."
            )
        return path

    for index, target in enumerate(render_targets):
        remaining(settings.render_timeout_seconds)
        document = target["document"]
        from backend.schemas.output import output_size

        canvas = output_size(document.get("output_format"))
        if preview is not None:
            preview_size = (preview["width"], round(preview["width"] * canvas[1] / canvas[0] / 2) * 2)
        compiled, ai_report, plan_id, new_ai = None, None, None, False
        if "ai_edit_options" in configuration or document.get("__ai_edit"):
            from workers.tasks.ai_editing import prepare_ai_edit

            update("AI_PLANNING", 62, "RENDERING")
            compiled, ai_report, plan_id, new_ai = prepare_ai_edit(
                target,
                transcript,
                prepared_audio,
                configuration=configuration,
                settings=settings,
                sessions=sessions,
                duration=duration,
                video_id=video_id,
                original_job_id=original_job_id,
                job_id=job_id,
                project_id=project_id,
                workspace=workspace,
                verified_path=verified_path,
                remaining=remaining,
                cancelled=cancelled,
                audio_origin_us=media["source_metadata"].get("audio_origin_us") or 0,
                source=source,
                source_metadata=media["source_metadata"],
            )
        pacing = None
        if document.get("remove_silence", False) and compiled is None:
            from workers.pacing.audio import AudioAnalyzer
            from workers.pacing.edl import plan_silence_edits
            from workers.scoring.control import Budget

            audio_path = (
                verified_path(prepared_audio["storage_key"], prepared_audio["checksum"])
                if prepared_audio
                else None
            )
            audio_result = AudioAnalyzer(
                min_pause_us=document.get("silence_min_us", 700_000)
            ).analyze(
                audio_path,
                duration_us=duration,
                offset_us=media["source_metadata"].get("audio_origin_us") or 0,
                budget=Budget.start(
                    seconds=remaining(settings.analysis_timeout_seconds), cancelled=cancelled
                ),
            )
            pacing = plan_silence_edits(
                audio_result,
                transcript,
                start_us=document["start_us"],
                end_us=document["end_us"],
                min_silence_us=document.get("silence_min_us", 700_000),
                padding_us=document.get("silence_padding_us", 150_000),
            )
        caption_words = document.get("captions") if document.get("captions") is not None else words
        caption_words = caption_entries_for_interval(
            caption_words, document["start_us"], document["end_us"]
        )
        caption_segments = (
            caption_entries_for_interval(
                transcript.get("segments", []), document["start_us"], document["end_us"]
            )
            if document.get("captions") is None
            else []
        )
        style = {
            "preset": document.get("caption_style", "Bold"),
            "font_size": document.get("font_size", 64),
            "x": document.get("caption_x", 0.5),
            "y": document.get("caption_y", 0.82),
            "max_words": document.get("max_words", 5),
            **({"font_family": document["font_family"]} if document.get("font_family") else {}),
        }
        crop = {
            "mode": document.get("crop_mode", "auto"),
            "zoom": document.get("zoom", 1),
            "x": document["crop_x"] if document.get("crop_x") is not None else 0.5,
            "y": document["crop_y"] if document.get("crop_y") is not None else 0.5,
        }
        brand, branding, lower_third_engine = None, None, None
        if (document.get("editor") or {}).get("brand_kit") and (project_config or {}).get(
            "brand_kit"
        ):
            from workers.rendering.brand_assets import prepare_brand

            brand, branding = prepare_brand(
                project_config["brand_kit"], project_id, sessions, verified_path, workspace
            )
            style = brand.caption_style(style)
            if brand.lower_third is not None and brand.lower_third.style == "animated":
                # HyperFrames overlay from the motion worker, or the static FFmpeg card.
                from workers.motion.lower_third import resolve_lower_third

                motion, lower_third_engine = resolve_lower_third(
                    branding["lower_third"], brand.lower_third.style, settings, storage, workspace,
                    budget_seconds=remaining(settings.render_timeout_seconds) / 2,
                    probe_json=FFmpegRunner(settings.ffmpeg_path, settings.ffprobe_path, 30).probe_json,
                )
                if motion is not None:
                    branding["motion_lower_third"] = motion
        update("RENDERING", 65 + int(30 * index / max(1, len(render_targets))), "RENDERING")

        render_state = {"compiled": compiled}
        professional = None
        if document.get("advanced") is not None:
            from backend.schemas.advanced_editing import AdvancedEditingOptions
            from workers.advanced.pipeline import ProfessionalPipeline

            advanced_options = AdvancedEditingOptions.model_validate(document["advanced"])
            if preview is not None:
                # A preview shows look and sound only; derived exports wait for the final.
                advanced_options = AdvancedEditingOptions(
                    voice_enhancement=advanced_options.voice_enhancement,
                    color=advanced_options.color,
                )
            if advanced_options.requested():
                professional = ProfessionalPipeline(
                    advanced_options,
                    settings,
                    workspace,
                    check=lambda: remaining(settings.analysis_timeout_seconds),
                )

        def render_attempt(
            iteration,
            document=document,
            crop=crop,
            index=index,
            caption_words=caption_words,
            caption_segments=caption_segments,
            style=style,
            pacing=pacing,
            state=render_state,
            ai_report=ai_report,
            professional=professional,
            branding=branding,
        ):
            compiled = state["compiled"]
            remaining(settings.render_timeout_seconds)
            if ai_report and not state.get("audio_processing_prepared"):
                from backend.schemas.audio_processing import (
                    AudioProcessingOptions,
                    AudioProcessingPlan,
                )
                from workers.ai_editor.specialized import AudioAgent

                cached_audio = compiled.report.get("audio_processing")
                if cached_audio is not None:
                    audio_plan = AudioProcessingPlan.model_validate(cached_audio)
                else:
                    requested_audio = AudioProcessingOptions(
                        normalize_audio=ai_report["options"].get("normalize_audio", False),
                        reduce_noise=ai_report["options"].get("reduce_noise", False),
                    )
                    # Canonical evidence remains available on manual-plan replay,
                    # even when no new understanding report is generated.
                    complete = (
                        AudioAgent.alignment_complete(
                            transcript,
                            compiled.edl,
                            video_id=video_id,
                            source_duration_us=duration,
                        )
                        if requested_audio.normalize_audio or requested_audio.reduce_noise
                        else False
                    )
                    audio_plan = AudioAgent.prepare_processing(
                        source,
                        workspace,
                        media["source_metadata"],
                        compiled.edl,
                        transcript.get("segments", []),
                        requested_audio,
                        runner=FFmpegRunner(
                            settings.ffmpeg_path,
                            settings.ffprobe_path,
                            min(20, remaining(settings.analysis_timeout_seconds)),
                            cpu_threads=2,
                        ),
                        complete=complete,
                        volume=document.get("volume", 1),
                        check=lambda: remaining(settings.analysis_timeout_seconds),
                    )
                if audio_plan is not None:
                    compiled.report["audio_processing"] = audio_plan.model_dump(mode="json")
                    agents = ai_report["specialized_agents"]
                    agents["audio"] = AudioAgent.processing_report(
                        agents.get("audio", {}), audio_plan
                    )
                state.update(audio_processing=audio_plan, audio_processing_prepared=True)
            crop.update(
                mode=document.get("crop_mode", "auto"),
                zoom=document.get("zoom", 1),
                x=document.get("crop_x") if document.get("crop_x") is not None else 0.5,
                y=document.get("crop_y") if document.get("crop_y") is not None else 0.5,
            )
            music = MusicAgent().resolve(document, project_id, sessions, verified_path)
            keep_intervals = (
                [
                    {"start_us": s["source_start_us"], "end_us": s["source_end_us"]}
                    for s in compiled.edl["intervals"]
                ]
                if compiled
                else pacing["keep_intervals"]
                if pacing
                else None
            )
            professional_kwargs = {}
            if professional is not None:
                from workers.rendering.edl import edit_decision_list

                professional_edl = edit_decision_list(
                    document["start_us"], document["end_us"], keep_intervals
                )
                state["professional_prepared"] = professional.prepare(
                    source,
                    media["source_metadata"],
                    professional_edl,
                    transcript.get("segments", []),
                    manual_volume=document.get("volume", 1),
                    audio_processing=state.get("audio_processing"),
                )
                professional_kwargs = state["professional_prepared"].render_kwargs
            smart_kwargs = {}
            smart = (document.get("editor") or {}).get("smart_captions")
            if smart is not None:
                speakers = (
                    state["professional_prepared"].public_metadata.get("speaker_analysis") or {}
                    if state.get("professional_prepared") is not None
                    else {}
                )
                smart_kwargs = {
                    "smart_captions": smart,
                    "speaker_turns": speakers.get("turns", []) if speakers.get("available") else [],
                }
            result = renderer.render_clip(
                source,
                workspace
                / (
                    f"clip-{index + 1}.mp4"
                    if iteration == 0
                    else f"clip-{index + 1}-review-{iteration}.mp4"
                ),
                start_us=document["start_us"],
                end_us=document["end_us"],
                words=caption_words,
                segments=caption_segments,
                style=style,
                crop=crop,
                **({"output_format": document["output_format"]} if document.get("output_format") else {}),
                volume=document.get("volume", 1),
                keep_intervals=keep_intervals,
                music=music,
                effects=compiled.effects if compiled else None,
                sounds=compiled.sounds if compiled else (),
                visuals=compiled.visuals if compiled else (),
                creative_effects=compiled.report.get("creative_effects") if compiled else None,
                **({"moment_timeline": compiled.report["moment_timeline"]} if compiled and compiled.report.get("moment_timeline") else {}),
                **({"moment_layout": compiled.report["moment_layout"]} if compiled and compiled.report.get("moment_layout") else {}),
                **({"commercial_watermark": True} if configuration.get("commercial_watermark") else {}),
                timeout=remaining(settings.render_timeout_seconds),
                progress=lambda e: remaining(settings.render_timeout_seconds),
                **(
                    {"subject_visual": ai_report["understanding"]["visual"]}
                    if ai_report
                    and ai_report["options"].get("subject_aware_layout", False)
                    and ai_report.get("understanding")
                    and document.get("captions") != []
                    and not ((document.get("editor") or {}).get("locks") or {}).get("captions")
                    else {}
                ),
                **(
                    {
                        "audio_processing": professional_kwargs.get(
                            "audio_processing", state["audio_processing"]
                        )
                    }
                    if state.get("audio_processing") is not None
                    and "audio_processing" not in professional_kwargs
                    else {}
                ),
                **professional_kwargs,
                **smart_kwargs,
                **({"preview_width": preview["width"]} if preview is not None else {}),
                **({"branding": branding} if branding else {}),
            )
            if result.get("subject_layout") is not None and ai_report:
                layout = result["subject_layout"]
                ai_report["compilation"]["subject_layout"] = layout
                ai_report["specialized_agents"].setdefault("caption", {})["subject_layout"] = layout
                if layout["changed"]:
                    document["caption_x"] = layout["style"]["x"]
                    document["caption_y"] = layout["style"]["y"]
            return result

        if ai_report:
            from workers.ai_editor import ReviewerAgent
            from workers.ai_editor.corrections import (
                apply_correction,
                measure_render,
                render_review_loop,
            )

            def review_attempt(
                result, iteration, document=document, ai_report=ai_report, state=render_state,
                expected_size=preview_size or canvas,
            ):
                compiled = state["compiled"]
                update("AI_REVIEWING", 95, "RENDERING")
                ReviewerAgent().review_render(
                    compiled,
                    result,
                    expected_audio=bool(
                        media["source_metadata"]["has_audio"]
                        or document.get("music_asset_id")
                        or compiled.sounds
                    ),
                    expected_size=expected_size,
                )
                return measure_render(
                    result,
                    ai_report,
                    document,
                    compiled,
                    workspace=workspace,
                    settings=settings,
                    remaining=remaining,
                    cancelled=cancelled,
                    iteration=iteration,
                )

            def correct_attempt(plan, document=document, ai_report=ai_report, state=render_state):
                state["compiled"] = apply_correction(plan, document, state["compiled"], ai_report)
                update("AI_CORRECTING", 95, "RENDERING")

            result, history = render_review_loop(render_attempt, review_attempt, correct_attempt)
            compiled = render_state["compiled"]
            ai_report["workflow"]["measured_reviews"] = history
            ai_report["workflow"]["max_corrections"] = 2
        else:
            result = render_attempt(0)
        professional_metadata = {}
        if professional is not None and preview is not None:
            professional_metadata = dict(render_state["professional_prepared"].public_metadata)
        elif professional is not None:
            professional_items, professional_metadata = professional.finish(
                result,
                render_state["professional_prepared"],
                clip_id=target["clip_id"],
                revision_id=target["revision_id"],
                clip_index=index + 1,
                expected_size=canvas,
                expected_audio=bool(
                    media["source_metadata"]["has_audio"]
                    or document.get("music_asset_id")
                    or compiled
                    and compiled.sounds
                ),
            )
            items.extend(professional_items)
        artifact_id = str(uuid4())
        if ai_report:
            from workers.ai_editor import ReviewerAgent
            from workers.tasks.ai_editing import finalize_ai_report

            update("AI_REVIEWING", 95, "RENDERING")
            ai_report["workflow"]["render_review"] = (
                ReviewerAgent()
                .review_render(
                    compiled,
                    result,
                    expected_audio=bool(
                        media["source_metadata"]["has_audio"]
                        or document.get("music_asset_id")
                        or compiled.sounds
                    ),
                    expected_size=preview_size or canvas,
                )
                .model_dump(mode="json")
            )
            finalize_ai_report(ai_report, result)
            if new_ai:
                from backend.services.ai_runtime import director_observation

                plan_path = workspace / "ai-edit-plan.json"
                with plan_path.open("x", encoding="utf-8") as stream:
                    json.dump(ai_report, stream, ensure_ascii=False, allow_nan=False)
                items.append(
                    {
                        "kind": "ai_edit_plan",
                        "id": plan_id,
                        "path": str(plan_path),
                        "mime_type": "application/json",
                        "metadata": {
                            "clip_id": target["clip_id"],
                            "revision_id": target["revision_id"],
                            "version": ai_report["version"],
                            "director_runtime_summary": director_observation(ai_report),
                            **({"preview": True} if preview is not None else {}),
                        },
                    }
                )
        target["artifact_id"] = artifact_id
        if preview is not None:
            from workers.tasks.previews import preview_item

            items.append(
                preview_item(
                    result, target, configuration, document, ai_report, plan_id if new_ai else None,
                    artifact_id=artifact_id, index=index,
                )
            )
            continue
        branded_meta = None
        if brand is not None and (brand.intro_asset_id or brand.outro_asset_id):
            from workers.rendering.brand_assets import brand_clips
            from workers.rendering.branding import branded_export

            update("BRANDED_EXPORT", 97, "RENDERING")
            intro, outro = brand_clips(brand, project_id, sessions, verified_path)
            branded = branded_export(
                FFmpegRunner(settings.ffmpeg_path, settings.ffprobe_path,
                             remaining(settings.render_timeout_seconds)),
                Path(result["path"]), workspace / f"clip-{index + 1}-branded.mp4",
                intro=intro, outro=outro, output_format=document.get("output_format"),
            )
            branded_id = str(uuid4())
            items.append(
                {
                    "kind": f"clip_{index + 1}_branded",
                    "id": branded_id,
                    "path": branded.pop("path"),
                    "mime_type": "video/mp4",
                    "metadata": {"clip_id": target["clip_id"],
                                 "revision_id": target["revision_id"], "branded_export": branded},
                }
            )
            branded_meta = {**branded, "id": branded_id,
                            "content_url": f"/v1/artifacts/{branded_id}/content"}
        items.append(
            {
                "kind": f"clip_{index + 1}",
                "path": result["path"],
                "mime_type": "video/mp4",
                "id": artifact_id,
                "metadata": {
                    **result.get("metadata", {}),
                    "clip_id": target["clip_id"],
                    "revision_id": target["revision_id"],
                    "crop_track": result.get("crop_track", {}),
                    "warnings": sorted(
                        set(
                            result.get("warnings", [])
                            + (pacing.get("warnings", []) if pacing else [])
                        )
                    ),
                    "source_interval": result.get("source_interval", {}),
                    "edit_decision_list": result.get("edit_decision_list", {}),
                    "output_duration_us": result.get("output_duration_us"),
                    "music": result.get("music"),
                    "pacing": pacing,
                    **professional_metadata,
                    "quality_gate": quality_gate(
                        result, document, ai_report, professional_metadata.get("professional_quality")
                    ),
                    **(
                        {"smart_captions": result["captions"]["smart"]}
                        if (result.get("captions") or {}).get("smart")
                        else {}
                    ),
                    **(
                        {"brand": {
                            "name": brand.name,
                            "caption_colors": True,
                            "watermark": brand.watermark is not None,
                            "lower_third": brand.lower_third is not None,
                            **({"lower_third_engine": lower_third_engine} if lower_third_engine else {}),
                            "branded_export": branded_meta,
                        }}
                        if brand is not None
                        else {}
                    ),
                    **(
                        {
                            "ai_edit": {
                                **document["__ai_edit"],
                                "compilation": ai_report["compilation"],
                                "workflow": ai_report["workflow"],
                            }
                        }
                        if ai_report
                        else {}
                    ),
                },
            }
        )
        # Sidecar export paths are returned by the caption module when captions exist.
        for extension in ("srt", "vtt", "ass"):
            returned_path = result.get("caption_paths", {}).get(extension)
            if not returned_path:
                continue
            sidecar = Path(returned_path)
            if sidecar.is_file() and sidecar.stat().st_size:
                items.append(
                    {
                        "kind": f"captions_{index + 1}_{extension}",
                        "path": str(sidecar),
                        "mime_type": {
                            "srt": "application/x-subrip",
                            "vtt": "text/vtt",
                            "ass": "text/plain",
                        }[extension],
                        "metadata": {},
                    }
                )
    if preview is not None:
        # Previews never publish a revision or a render of an existing revision.
        data.pop("rerender", None)
    return (
        items,
        data,
        {
            "outcome": "rendered" if render_targets else "no_eligible_candidates",
            "clip_count": len(render_targets),
            **({"producer": {k: data["analysis"]["producer"][k] for k in ("status", "code")
                            if k in data["analysis"]["producer"]}}
               if "producer" in data.get("analysis", {}) else {}),
        },
    )
