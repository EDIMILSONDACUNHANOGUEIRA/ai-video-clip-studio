import pytest
from pydantic import ValidationError
from test_ai_editor import context

from backend.schemas.editing import EditingOptions
from backend.schemas.review import CorrectionPlan, MediaReview, ReviewIssue
from workers.ai_editor import DirectorAgent
from workers.ai_editor.compiler import compile_edit
from workers.ai_editor.corrections import apply_correction, assess_measured, render_review_loop
from workers.rendering.media import MediaError


def needs():
    return MediaReview(
        status="needs_correction",
        issues=[ReviewIssue(code="FIXTURE", severity="correctable", action="use_fit_crop")],
    )


def test_correction_renders_again_then_approves():
    renders, corrections = [], []
    result, history = render_review_loop(
        lambda i: renders.append(i) or {"attempt": i},
        lambda r, i: needs() if i == 0 else MediaReview(status="approved"),
        corrections.append,
    )
    assert renders == [0, 1] and result == {"attempt": 1}
    assert len(corrections) == 1 and history[0]["correction"]["iteration"] == 1


def test_two_corrections_is_absolute_limit_and_failure_is_not_published():
    renders, corrections = [], []
    with pytest.raises(MediaError) as error:
        render_review_loop(
            lambda i: renders.append(i) or {}, lambda r, i: needs(), corrections.append
        )
    assert renders == [0, 1, 2] and len(corrections) == 2
    assert error.value.code == "AI_REVIEW_CORRECTIONS_EXHAUSTED"


def test_technical_error_does_not_retry_or_hide_failure():
    renders = []

    def invalid(*args):
        raise MediaError("AI_REVIEW_RENDER_REJECTED", "fictitious")

    with pytest.raises(MediaError):
        render_review_loop(
            lambda i: renders.append(i) or {}, invalid, lambda p: pytest.fail("No correction")
        )
    assert renders == [0]


@pytest.mark.parametrize(
    "body",
    [
        {"iteration": 3, "actions": ["use_fit_crop"]},
        {"iteration": 1, "actions": ["run_shell"]},
        {"iteration": 1, "actions": ["use_fit_crop", "use_fit_crop"]},
        {"iteration": 1, "actions": ["use_fit_crop"], "start_us": 300},
    ],
)
def test_corrections_are_strict_bounded_and_cannot_rewrite_speech(body):
    with pytest.raises(ValidationError):
        CorrectionPlan.model_validate(body)


def test_correction_keeps_source_edl_and_voice_gain():
    source = context()
    compiled = compile_edit(DirectorAgent().direct(source).plan, source, EditingOptions())
    original_edl = compiled.edl.copy()
    compiled.report["creative_effects"] = {
        "duration_us": compiled.edl["output_duration_us"],
        "items": [{"fictitious": True}],
    }
    document = {"volume": 0.9, "music_volume": 0.2, "start_us": 0, "end_us": source.end_us}
    report = {}
    fixed = apply_correction(
        CorrectionPlan(
            iteration=1,
            actions=["use_fit_crop", "lower_background_audio", "remove_creative_effects"],
        ),
        document,
        compiled,
        report,
    )
    assert fixed.edl == original_edl and document["volume"] == 0.9
    assert document["music_volume"] == 0.1 and document["crop_mode"] == "fit"
    assert not fixed.report["creative_effects"]["items"]


def test_missing_signals_are_warnings_and_do_not_imply_visual_quality():
    source = context()
    compiled = compile_edit(DirectorAgent().direct(source).plan, source, EditingOptions())
    result = {
        "metadata": {"has_audio": True},
        "captions": {"cue_count": 1},
        "warnings": ["EDL_WORD_BOUNDARY_CLIPPED"],
    }
    review = assess_measured(result, {}, {}, compiled)
    assert review.status == "approved_with_warnings"
    assert "semantic_caption_sync" in review.unavailable_checks
    assert {i.code for i in review.issues} == {
        "EDL_WORD_BOUNDARY_CLIPPED",
        "RENDER_VISUAL_REVIEW_UNAVAILABLE",
        "RENDER_AUDIO_REVIEW_UNAVAILABLE",
    }
