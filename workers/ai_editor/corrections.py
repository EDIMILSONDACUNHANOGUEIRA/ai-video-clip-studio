"""Measured preview review and at most two conservative render retries."""

from dataclasses import replace
from pathlib import Path
from uuid import UUID

from backend.schemas.editing import EditingContext
from backend.schemas.review import MAX_REVIEW_ITERATIONS, CorrectionPlan, MediaReview, ReviewIssue
from workers.ai_editor.visual_context import VisualContextBuilder
from workers.pacing.audio import AudioAnalyzer
from workers.rendering.media import FFmpegRunner, MediaError
from workers.scoring.control import Budget


def assess_measured(result, report, document, compiled, visual=None, audio=None):
    issues = []
    original = report.get("understanding", {})
    frames = visual.frames if visual else []
    original_frames = original.get("visual", {}).get("frames", [])
    detected = sum(bool(f.faces) for f in frames)
    source_detected = sum(bool(f.get("faces")) for f in original_frames)
    if (
        visual
        and visual.face_detection_available
        and len(frames) >= 2
        and source_detected >= 2
        and not detected
    ):
        issues.append(
            ReviewIssue(
                code="FACE_NOT_REDETECTED_IN_OUTPUT",
                severity="correctable" if document.get("crop_mode") != "fit" else "warning",
                action="use_fit_crop" if document.get("crop_mode") != "fit" else None,
            )
        )
    if frames and original_frames:
        output_mean = sum(f.brightness for f in frames) / len(frames)
        source_mean = sum(f.get("brightness", 0) for f in original_frames) / len(original_frames)
        if output_mean < 0.015 and source_mean > 0.12:
            creative = bool(compiled.report.get("creative_effects", {}).get("items"))
            issues.append(
                ReviewIssue(
                    code="OUTPUT_NEAR_BLACK",
                    severity="correctable" if creative else "warning",
                    action="remove_creative_effects" if creative else None,
                )
            )
    bins = audio.get("bins", []) if audio else []
    saturation = sum(b["saturation"] for b in bins) / len(bins) if bins else None
    source_saturation = original.get("audio", {}).get("saturation_fraction")
    if saturation is not None and saturation > 0.01:
        correctable = bool(
            document.get("music_asset_id")
            and document.get("music_volume", 0) > 0.01
            and source_saturation is not None
            and source_saturation < 0.001
        )
        issues.append(
            ReviewIssue(
                code="OUTPUT_AUDIO_SATURATION",
                severity="correctable" if correctable else "warning",
                action="lower_background_audio" if correctable else None,
            )
        )
    warning_codes = set(result.get("warnings", []))
    warning_codes.update(report.get("specialized_agents", {}).get("clip", {}).get("warnings", []))
    for code in (
        "EDL_WORD_BOUNDARY_CLIPPED",
        "EDL_SEGMENT_PARTIAL_TEXT_UNALIGNED",
        "EMPHASIS_REQUIRES_MATCHING_ALIGNED_WORD",
        "START_INSIDE_TRANSCRIBED_SEGMENT",
        "END_INSIDE_TRANSCRIBED_SEGMENT",
    ):
        if code in warning_codes:
            issues.append(ReviewIssue(code=code, severity="warning"))
    if not frames:
        issues.append(ReviewIssue(code="RENDER_VISUAL_REVIEW_UNAVAILABLE", severity="warning"))
    if result["metadata"]["has_audio"] and not bins:
        issues.append(ReviewIssue(code="RENDER_AUDIO_REVIEW_UNAVAILABLE", severity="warning"))
    return MediaReview(
        status="needs_correction"
        if any(i.action for i in issues)
        else "approved_with_warnings"
        if issues
        else "approved",
        issues=issues,
        measured={
            "sampled_frames": len(frames),
            "near_black_samples": sum(f.brightness < 0.01 for f in frames),
            "face_sample_count": detected,
            "audio_bins": len(bins),
            "saturation_fraction": saturation,
            "caption_cues": result.get("captions", {}).get("cue_count", 0),
            "effect_count": len(compiled.effects.items)
            + len(compiled.report.get("creative_effects", {}).get("items", [])),
        },
    )


def measure_render(
    result, report, document, compiled, *, workspace, settings, remaining, cancelled, iteration
):
    duration = result["output_duration_us"]
    # No image bytes or local paths are persisted in the review record.
    context = EditingContext(
        video_id=UUID(report["proposal"]["video_id"]),
        source_duration_us=duration,
        start_us=0,
        end_us=duration,
    )
    runner = FFmpegRunner(
        settings.ffmpeg_path,
        settings.ffprobe_path,
        min(20, remaining(settings.analysis_timeout_seconds)),
    )
    samples = VisualContextBuilder().build(
        Path(result["path"]),
        result["metadata"],
        context,
        runner=runner,
        check=lambda: remaining(settings.analysis_timeout_seconds),
    )
    audio = None
    if result["metadata"]["has_audio"]:
        wav = workspace / f"review-audio-{iteration}.wav"
        runner.audio(
            Path(result["path"]), wav, audio_stream_index=result["metadata"]["audio_stream_index"]
        )
        audio = AudioAnalyzer().analyze(
            wav,
            duration_us=duration,
            budget=Budget.start(
                seconds=remaining(settings.analysis_timeout_seconds), cancelled=cancelled
            ),
        )
    return assess_measured(result, report, document, compiled, samples.context, audio)


def apply_correction(plan, document, compiled, report):
    plan = CorrectionPlan.model_validate(plan.model_dump())
    for action in plan.actions:
        if action == "use_fit_crop":
            document.update(crop_mode="fit", zoom=1, crop_x=None, crop_y=None)
        elif action == "lower_background_audio":
            document["music_volume"] = max(0, document.get("music_volume", 0) * 0.5)
        elif action == "remove_creative_effects":
            compilation = {
                **compiled.report,
                "creative_effects": {**compiled.report["creative_effects"], "items": []},
            }
            compiled = replace(compiled, report=compilation)
            report.setdefault("controls", {})["creative_effects"] = []
    report["compilation"] = compiled.report
    return compiled


def render_review_loop(render, review, correct):
    """Technical rejection propagates immediately; measured issues get bounded retries."""
    history = []
    for iteration in range(MAX_REVIEW_ITERATIONS + 1):
        result = render(iteration)
        assessment = MediaReview.model_validate(review(result, iteration).model_dump())
        record = {"iteration": iteration, "review": assessment.model_dump(mode="json")}
        history.append(record)
        if assessment.status != "needs_correction":
            return result, history
        if iteration == MAX_REVIEW_ITERATIONS:
            raise MediaError(
                "AI_REVIEW_CORRECTIONS_EXHAUSTED",
                "A revisão atingiu o limite de duas correções. A versão anterior foi preservada.",
            )
        plan = CorrectionPlan(
            iteration=iteration + 1,
            actions=list(dict.fromkeys(i.action for i in assessment.issues if i.action)),
        )
        record["correction"] = plan.model_dump(mode="json")
        correct(plan)
    raise AssertionError("Bounded review loop")
