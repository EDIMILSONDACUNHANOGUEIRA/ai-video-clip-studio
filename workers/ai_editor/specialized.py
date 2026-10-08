"""Small, deterministic agents around the existing editing modules."""

from backend.schemas.editing import EditingContext, EditingOptions
from workers.ai_editor.asset_agents import BrollAgent
from workers.reframing.tracking import ReframePlanner


class ClipAgent:
    def review_boundaries(self, context):
        context = EditingContext.model_validate(context.model_dump())
        issues = []
        for segment in context.segments:
            if segment.start_us < context.start_us < segment.end_us:
                issues.append("START_INSIDE_TRANSCRIBED_SEGMENT")
            if segment.start_us < context.end_us < segment.end_us:
                issues.append("END_INSIDE_TRANSCRIBED_SEGMENT")
        return {
            "method": "canonical_transcript_boundaries",
            "warnings": sorted(set(issues)),
            "automatic_reselection": False,
        }


class CaptionAgent:
    def configure(self, document, plan, options, disabled=()):
        options = EditingOptions.model_validate(options.model_dump())
        values = dict(document)
        if not document.get("__category_package"):
            values.update(
                caption_style=plan.profile.caption_style,
                font_size=plan.profile.font_size,
                max_words=plan.profile.max_words,
            )
        if not options.captions or any(
            i in disabled and d.action.type == "caption" for i, d in enumerate(plan.timeline)
        ):
            values["captions"] = []
        return values


class ReframeAgent:
    def __init__(self, runner, *, landmark_service=None):
        self.planner = ReframePlanner(runner, landmark_service=landmark_service)

    def plan(self, source, metadata, **options):
        return self.planner.plan(source, metadata, **options)


class AudioAgent:
    @staticmethod
    def alignment_complete(transcript, edl, *, video_id, source_duration_us):
        from workers.ai_editor.context import build_editing_context

        return build_editing_context(
            transcript,
            {},
            video_id=video_id,
            source_duration_us=source_duration_us,
            start_us=edl["source_start_us"],
            end_us=edl["source_end_us"],
        ).word_timestamps_complete

    @staticmethod
    def prepare_processing(*args, **kwargs):
        from workers.rendering.audio_processing import prepare_audio_processing

        return prepare_audio_processing(*args, **kwargs)

    @staticmethod
    def processing_report(report, plan):
        if plan is None:
            return report
        from backend.schemas.audio_processing import AudioProcessingPlan

        plan = AudioProcessingPlan.model_validate(plan.model_dump())
        return {
            **report,
            "normalization_applied": plan.normalization_applied,
            "noise_removal_applied": plan.noise_removal_applied,
            "processing": plan.model_dump(mode="json"),
        }

    def configure(self, document, profile):
        # Existing voice gain is preserved. Normalization/noise removal require measurement.
        if document.get("__category_package") and document.get("music_asset_id") and not document.get("__ai_music"):
            return dict(document)
        return {
            **document,
            "music_volume": min(document.get("music_volume", 0.15), profile.music_volume),
            "music_ducking": True,
        }

    def assess(self, understanding):
        measured = understanding.audio
        return {
            "method": "measured_rms_and_saturation",
            "available": measured.available,
            "normalization_applied": False,
            "noise_removal_applied": False,
            "voice_priority": True,
            "warnings": ["SOURCE_AUDIO_SATURATION"]
            if measured.saturation_fraction and measured.saturation_fraction > 0.005
            else [],
        }


class PacingAgent:
    def plan(self, context, profile):
        # Reuse the canonical silence planner and its existing speech/scene protections.
        from workers.ai_editor.rules import EditingRulesEngine

        return EditingRulesEngine()._pause_decisions(context, profile)

    def assess(self, understanding, profile):
        return {
            "pace": profile.pace,
            "measured_pauses": len(understanding.audio.pauses),
            "beat_sync_applied": False,
            "reason": "No authorized beat analysis; speech and narrative pauses are preserved.",
        }


class SpecializedEditingAgents:
    def configure(self, document, plan, options, understanding, context, disabled=()):
        values = CaptionAgent().configure(document, plan, options, disabled)
        values = AudioAgent().configure(values, plan.profile)
        values["remove_silence"] = False
        return values, {
            "broll": BrollAgent().suggest(context),
            "clip": ClipAgent().review_boundaries(context),
            "caption": {
                "method": "existing_aligned_caption_renderer",
                "style": values["caption_style"],
            },
            "audio": AudioAgent().assess(understanding),
            "pacing": PacingAgent().assess(understanding, plan.profile),
            "reframe": {
                "method": "configured_face_hold_renderer",
                "speaker_identity_available": False,
                "object_tracking_available": False,
            },
        }
