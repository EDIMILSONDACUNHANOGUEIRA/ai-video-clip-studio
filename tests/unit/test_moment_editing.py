"""Evidence, atomic local AI fallback, privacy, manual choices and AV timeline invariants."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.schemas.editing import AudioEvidence, EditingContext, EditingOptions
from backend.schemas.moments import MomentEditingOptions, MomentTimeline
from backend.schemas.understanding import FaceBox, VisualContext, VisualFrame
from workers.ai_editor.category_layout import detect_category_layout
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.director import AIEditingDirector
from workers.ai_editor.moment_direction import compile_moment_timeline
from workers.ai_editor.moments import MomentDetector
from workers.ai_editor.profiles import editing_profile
from workers.ai_editor.reviewer import ReviewerAgent
from workers.ai_editor.rules import EditingRulesEngine
from workers.rendering.edl import edit_decision_list
from workers.rendering.moments import project_output_intervals, temporal_map


def fixture(duration=12_000_000):
    transcript = {
        "segments": [
            {"start_us": 0, "end_us": 2_000_000, "text": "Aprender com calma."},
            {
                "start_us": 8_000_000,
                "end_us": 10_000_000,
                "text": "Consegui! hahaha",
                "words": [
                    {
                        "text": "porra",
                        "start_us": 9_000_000,
                        "end_us": 9_300_000,
                        "timestamp_source": "asr_word",
                    }
                ],
            },
        ]
    }
    bins = [
        {
            "start_us": i * 100_000,
            "end_us": (i + 1) * 100_000,
            "rms": 0.4 if 80 <= i <= 83 else 0.04,
            "saturation": 0.0,
            "silence": False,
        }
        for i in range(duration // 100_000)
    ]
    audio = {
        "available": True,
        "bins": bins,
        "suggestions": [{"start_us": 3_000_000, "end_us": 4_000_000, "kind": "LOW_ENERGY_PAUSE"}],
    }
    return transcript, audio, [{"start_us": 8_000_000, "end_us": duration, "change_score": 0.7}]


def test_whole_source_coverage_and_semantic_provenance():
    transcript, audio, scenes = fixture()
    result = MomentDetector().analyze(
        duration_us=12_000_000, transcript=transcript, audio=audio, scenes=scenes
    )
    assert result.scope == "whole_source" and result.coverage["audio_bins"] == 120
    assert {m.type for m in result.items} >= {
        "audio_peak",
        "shout",
        "laugh",
        "punchline",
        "game_action",
        "silence",
    }
    assert next(m for m in result.items if m.type == "audio_peak").confidence == 1.0
    assert all(
        m.provider != "measured" and m.confidence < 0.7
        for m in result.items
        if m.type in {"shout", "laugh", "punchline", "game_action"}
    )
    assert (
        "Consegui" not in result.model_dump_json()
    )  # Transcript remains private; evidence is refs.
    assert result.scene_boundaries_us == [8_000_000]
    assert all(m.type != "speaker_change" for m in result.items)


def test_local_punchline_rating_and_invalid_response_is_atomic():
    transcript, audio, scenes = fixture()

    class Provider:
        is_local = True

        def generate_structured_output(self, request, **kwargs):
            assert request["segments"][0]["segment_index"] == 1
            return {"ratings": [{"segment_index": 1, "score": 0.9}]}

    base = MomentDetector().analyze(
        duration_us=12_000_000, transcript=transcript, audio=audio, scenes=scenes
    )
    rated = MomentDetector().analyze(
        duration_us=12_000_000,
        transcript=transcript,
        audio=audio,
        scenes=scenes,
        provider=Provider(),
        model="local",
    )
    assert next(m for m in rated.items if m.type == "punchline").provider == "ollama_local"

    class Invalid(Provider):
        def generate_structured_output(self, *args, **kwargs):
            return {"ratings": [{"segment_index": 999, "score": 0.9}]}

    rejected = MomentDetector().analyze(
        duration_us=12_000_000,
        transcript=transcript,
        audio=audio,
        scenes=scenes,
        provider=Invalid(),
        model="local",
    )
    assert rejected.items == base.items and "PUNCHLINE_OLLAMA_FALLBACK_ATOMIC" in rejected.warnings


def test_diarization_requires_local_provider_and_anonymous_turns():
    transcript, audio, scenes = fixture()
    speakers = {
        "available": True,
        "provider": "pyannote_local",
        "turns": [
            {"start_us": 0, "end_us": 2_000_000, "speaker": "speaker_00"},
            {"start_us": 8_000_000, "end_us": 10_000_000, "speaker": "speaker_01"},
        ],
    }
    result = MomentDetector().analyze(
        duration_us=12_000_000,
        transcript=transcript,
        audio=audio,
        scenes=scenes,
        speaker_analysis=speakers,
    )
    assert next(m for m in result.items if m.type == "speaker_change").provider == "pyannote_local"
    speakers["provider"] = "unknown"
    result = MomentDetector().analyze(
        duration_us=12_000_000,
        transcript=transcript,
        audio=audio,
        scenes=scenes,
        speaker_analysis=speakers,
    )
    assert all(m.type != "speaker_change" for m in result.items)


def test_disabled_options_preserve_legacy_request_fingerprint():
    assert "moment_editing" not in EditingOptions().model_dump()
    assert "moment_editing" not in EditingOptions(moment_editing=None).model_dump()
    for invalid in (
        {"hook_text": "<script>"},
        {"interpolate_replay": True},
        {"shake": "true"},
        {"filter": "evil"},
    ):
        with pytest.raises(ValidationError):
            MomentEditingOptions.model_validate(invalid)


def test_edl_projection_manual_flags_and_audio_locks():
    transcript, audio, scenes = fixture()
    analysis = MomentDetector().analyze(
        duration_us=12_000_000, transcript=transcript, audio=audio, scenes=scenes
    )
    edl = edit_decision_list(
        7_000_000,
        12_000_000,
        [
            {"start_us": 7_000_000, "end_us": 10_500_000},
            {"start_us": 11_000_000, "end_us": 12_000_000},
        ],
    )
    options = MomentEditingOptions(
        punch_in=True,
        shake=True,
        flash=True,
        slow_replay=True,
        keywords=True,
        profanity_beep=True,
        transitions="whip",
        progress=True,
    )
    timeline = compile_moment_timeline(
        analysis, options, edl=edl, transcript=transcript, category="gameplay"
    )
    assert any(item.name == "slow_replay" for item in timeline.items)
    assert any(
        item.name == "profanity_beep" and item.start_us == 2_000_000 for item in timeline.items
    )
    locked = compile_moment_timeline(
        analysis,
        options,
        edl=edl,
        transcript=transcript,
        category="gameplay",
        allow_zoom=False,
        allow_transitions=False,
        audio_locked=True,
        captions_locked=True,
    )
    assert not {"punch_in", "whip", "slow_replay", "profanity_beep", "keyword"} & {
        e.name for e in locked.items
    }
    assert {"shake", "flash", "progress"} <= {e.name for e in locked.items}
    assert not compile_moment_timeline(
        analysis, MomentEditingOptions(), edl=edl, transcript=transcript, category="gameplay"
    ).items


def test_replay_speed_freeze_loop_have_explicit_continuous_audio_video_map():
    timeline = MomentTimeline(
        duration_us=10_000_000,
        items=[
            {
                "name": "slow_replay",
                "start_us": 1_000_000,
                "end_us": 1_500_000,
                "evidence": ["measured_peak"],
            },
            {
                "name": "speed_ramp",
                "start_us": 3_000_000,
                "end_us": 4_500_000,
                "evidence": ["explicit"],
            },
            {
                "name": "freeze_text",
                "start_us": 6_000_000,
                "end_us": 6_400_000,
                "text": "Momento",
                "evidence": ["explicit"],
            },
            {"name": "loop", "start_us": 0, "end_us": 300_000, "evidence": ["explicit"]},
        ],
    )
    mapping = temporal_map(timeline)
    assert mapping["output_duration_us"] == 11_300_000
    assert len(project_output_intervals(mapping, 1_000_000, 1_500_000)) == 2
    assert mapping["spans"][-1]["replay"]
    assert mapping["spans"][0]["output_start_us"] == 0
    assert all(
        a["output_end_us"] == b["output_start_us"]
        for a, b in zip(mapping["spans"], mapping["spans"][1:], strict=False)
    )
    with pytest.raises(ValidationError):
        MomentTimeline(
            duration_us=120_000_000,
            items=[
                {
                    "name": "slow_replay",
                    "start_us": 1_000_000,
                    "end_us": 2_000_000,
                    "evidence": ["x"],
                }
            ],
        )


def test_measured_gameplay_peak_generates_actual_existing_zoom_and_licensed_sound_decisions():
    _, audio, _ = fixture()
    context = EditingContext(
        video_id=uuid4(),
        source_duration_us=12_000_000,
        start_us=0,
        end_us=12_000_000,
        audio=AudioEvidence(available=True, bins=audio["bins"]),
    )
    profile = editing_profile("gameplay", "high_energy")
    options = EditingOptions(
        category="gameplay", sound_effects=True, moment_editing={"punch_in": True}
    )
    decisions, _ = EditingRulesEngine().plan(context, options, profile)
    assert {d.action.type for d in decisions} >= {"zoom", "sound_effect"}
    assert any(
        d.action.evidence_refs[0].startswith("audio:") for d in decisions if d.action.type == "zoom"
    )
    plan = AIEditingDirector().plan(context, options)
    compiled = compile_edit(plan, context, options)
    assert any(effect.type == "zoom" for effect in compiled.effects.items)
    assert ReviewerAgent().review_compilation(plan, context, options, compiled).status == "approved"
    tampered = plan.model_dump()
    for item in tampered["timeline"]:
        if item["action"]["type"] == "zoom" and item["action"]["evidence_refs"][0].startswith(
            "audio:"
        ):
            item["action"]["scale"] = 1.03
            break
    from backend.schemas.editing import EditDecisionList

    with pytest.raises(ValueError, match="Zoom must"):
        compile_edit(EditDecisionList.model_validate(tampered), context, options)


def test_anonymous_people_layout_and_manual_crop_priority():
    frame = VisualFrame(
        time_us=0,
        reasons=["boundary"],
        brightness=0.3,
        sha256="0" * 64,
        faces=[
            FaceBox(x=0.1, y=0.2, width=0.2, height=0.3),
            FaceBox(x=0.65, y=0.2, width=0.2, height=0.3),
        ],
    )
    visual = VisualContext(frames=[frame], face_detection_available=True)
    options = MomentEditingOptions(category_layout=True, stacked_people=True)
    layout, report = detect_category_layout("podcast", options, visual)
    assert layout.mode == "people_stacked" and len(layout.regions) == 2 and report["applied"]
    layout, report = detect_category_layout("podcast", options, visual, manual_crop="fit_blur")
    assert layout is None and report["code"] == "MANUAL_CROP_OR_LOCK_PRESERVED"
