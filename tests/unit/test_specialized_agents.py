from test_ai_editor import context, measured_audio

from backend.schemas.editing import EditingOptions
from workers.ai_editor.agents import DirectorAgent
from workers.ai_editor.profiles import editing_profile
from workers.ai_editor.specialized import (
    ClipAgent,
    PacingAgent,
    SpecializedEditingAgents,
)
from workers.ai_editor.understanding import VideoUnderstandingAgent


def test_clip_agent_reports_partial_speech_without_rewriting_selection():
    result = ClipAgent().review_boundaries(context(start_us=1_000_000, end_us=6_000_000))
    assert result["warnings"] == [
        "END_INSIDE_TRANSCRIBED_SEGMENT",
        "START_INSIDE_TRANSCRIBED_SEGMENT",
    ]
    assert result["automatic_reselection"] is False


def test_specialists_preserve_voice_and_manual_caption_disabling():
    source = context(audio=measured_audio())
    options = EditingOptions(category="podcast")
    plan = DirectorAgent().direct(source, options).plan
    caption = next(i for i, d in enumerate(plan.timeline) if d.action.type == "caption")
    document, report = SpecializedEditingAgents().configure(
        {"volume": 0.7, "music_volume": 0.2},
        plan,
        options,
        VideoUnderstandingAgent().analyze(source),
        source,
        [caption],
    )
    assert document["volume"] == 0.7 and document["music_volume"] == 0.04
    assert document["captions"] == [] and document["music_ducking"] is True
    assert report["audio"]["normalization_applied"] is False


def test_pacing_keeps_storytelling_pauses_and_does_not_invent_beats():
    source = context(audio=measured_audio())
    profile = editing_profile("storytelling", "professional")
    decisions, warnings = PacingAgent().plan(source, profile)
    assert not decisions and "NARRATIVE_PAUSES_PRESERVED" in warnings
    assert not PacingAgent().assess(VideoUnderstandingAgent().analyze(source), profile)[
        "beat_sync_applied"
    ]


def test_new_modes_are_bounded_and_legacy_profiles_reproduce():
    assert EditingOptions().intensity == "professional"
    assert (
        editing_profile("podcast", "high_energy").max_zoom_scale
        == editing_profile("podcast", "professional").max_zoom_scale
    )
    assert (
        editing_profile("gameplay", "high_energy").max_zoom_scale
        > editing_profile("gameplay", "professional").max_zoom_scale
    )
    assert editing_profile("gameplay", "dynamic").zoom_interval_us == 5_000_000
    assert editing_profile("product", "professional").preserve_pauses
