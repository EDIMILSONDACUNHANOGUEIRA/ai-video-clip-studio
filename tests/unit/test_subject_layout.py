"""Subject placement preserves manual controls and follows the actual crop."""

import pytest

from backend.schemas.landmarks import LandmarkRegion, LandmarkSample
from backend.schemas.understanding import FaceBox, VisualContext, VisualFrame
from workers.ai_editor.subject_layout import SubjectAwareLayoutAgent, _center
from workers.captions.renderer import caption_style
from workers.reframing.tracking import normalize_crop


def visual(*boxes, kind="face", times=(0,)):
    regions = [LandmarkRegion(kind=kind, x=x, y=y, width=w, height=h) for x, y, w, h in boxes]
    return VisualContext(frames=[
        VisualFrame(
            time_us=time, reasons=["coverage"], brightness=0.5, sha256="a" * 64,
            landmarks=LandmarkSample(
                time_us=time, provider="mediapipe_tasks",
                face_available=kind != "body", body_available=kind == "body",
                boxes=regions, model_hashes={"pose" if kind == "body" else "face": "b" * 64},
            ),
        ) for time in times
    ])


def configure(evidence, **kwargs):
    defaults = {
        "style": "Minimal", "visual": evidence, "crop_plan": {"mode": "center"},
        "source_width": 1080, "source_height": 1920, "start_us": 0, "end_us": 5_000_000,
    }
    return SubjectAwareLayoutAgent().configure(**{**defaults, **kwargs})


def test_caption_moves_only_when_a_bounded_sampled_safe_position_exists():
    result = configure(visual((0.3, 0.72, 0.4, 0.20)))
    assert result.changed and result.reason == "sampled_safe_position"
    assert result.style["y"] < 0.72 and result.style["x"] == 0.5
    assert result.estimated_caption_width == 0.84
    assert "SUBJECT_LAYOUT_SPARSE_EVIDENCE" in result.warnings
    assert "CAPTION_LAYOUT_ESTIMATED_BOUNDS" in result.warnings


def test_default_style_and_no_subject_evidence_are_preserved():
    empty = configure(VisualContext())
    high_face = configure(visual((0.3, 0.1, 0.4, 0.25)))
    assert not empty.changed and empty.reason == "no_subject_evidence"
    assert not high_face.changed and high_face.reason == "original_position_clear"
    assert empty.style == high_face.style == caption_style("Minimal")


@pytest.mark.parametrize("style,manual", [("Minimal", True), ({"x": 0.4}, False), ({"y": 0.5}, False)])
def test_explicit_manual_position_has_priority_over_subject_analysis(style, manual):
    result = configure(visual((0.0, 0.0, 1.0, 1.0)), style=style, manual_position=manual)
    assert not result.changed and result.reason == "manual_position_preserved"
    assert result.style == caption_style(style)


def test_full_body_with_no_clear_space_warns_instead_of_inventing_a_safe_zone():
    result = configure(visual((0.2, 0.0, 0.6, 1.0), kind="body"))
    assert not result.changed and result.reason == "no_safe_position"
    assert "SUBJECT_LAYOUT_NO_SAFE_POSITION" in result.warnings


def test_pose_and_face_evidence_from_every_frame_constrain_stable_position():
    one = visual((0.3, 0.70, 0.4, 0.25), times=(0,)).frames[0]
    two = visual((0.3, 0.10, 0.4, 0.30), times=(4_000_000,)).frames[0]
    result = configure(VisualContext(frames=[one, two]))
    assert result.changed and result.style["y"] == 0.5
    assert len(result.observed_regions) == 2


def test_verified_legacy_haar_faces_are_used_when_optional_provider_is_absent():
    evidence = VisualContext(face_detection_available=True, frames=[VisualFrame(
        time_us=0, reasons=["coverage"], brightness=0.5, sha256="a" * 64,
        faces=[FaceBox(x=0.3, y=0.72, width=0.4, height=0.20)],
    )])
    result = configure(evidence)
    assert result.changed and result.observed_regions[0].kind == "face"


def test_fit_letterbox_is_projected_before_caption_collision_checks():
    result = configure(
        visual((0.3, 0.70, 0.4, 0.20)), source_width=1920, source_height=1080,
        crop_plan={"mode": "fit"},
    )
    assert not result.changed and result.reason == "original_position_clear"
    region = result.observed_regions[0]
    assert 0.5 < region.y < 0.6 and region.height < 0.1


def test_manual_crop_clamps_and_excludes_subjects_outside_actual_output():
    result = configure(
        visual((0.0, 0.7, 0.10, 0.2)), source_width=1920, source_height=1080,
        crop_plan={"mode": "center", "x": 0.9},
    )
    assert not result.changed and result.reason == "no_subject_evidence"
    assert "SUBJECT_LAYOUT_REGION_OUTSIDE_CROP" in result.warnings


def test_zoom_and_manual_track_are_projected_on_canonical_sample_time():
    crop = normalize_crop({
        "mode": "track", "zoom": 2,
        "keyframes": [
            {"time_us": 0, "x": 0.25, "y": 0.5},
            {"time_us": 4_000_000, "x": 0.75, "y": 0.5},
        ],
    }, 5_000_000)
    result = configure(
        visual((0.6, 0.4, 0.1, 0.1), times=(4_000_000,)), crop_plan=crop,
    )
    region = result.observed_regions[0]
    assert region.x == pytest.approx(0.2) and region.width == pytest.approx(0.2)
    assert region.y == pytest.approx(0.3)


def test_scene_reset_holds_old_crop_then_steps_at_cut_without_interpolation():
    crop = normalize_crop({
        "mode": "track", "keyframes": [
            {"time_us": 0, "x": 0.2, "y": 0.3},
            {"time_us": 3_000_000, "x": 0.8, "y": 0.7, "scene_reset": True},
        ],
    }, 5_000_000)
    assert _center(crop["keyframes"], 2_999_999) == (0.2, 0.3)
    assert _center(crop["keyframes"], 3_000_000) == (0.8, 0.7)


@pytest.mark.parametrize("mode", ["center", "fit"])
def test_resolved_static_plan_keyframe_is_adapted_without_loosening_manual_grammar(mode):
    resolved = normalize_crop({"mode": mode, "x": 0.9, "y": 0.3}, 5_000_000)
    result = configure(
        visual((0.0, 0.7, 0.10, 0.2)), source_width=1920, source_height=1080,
        crop_plan={**resolved, "method": mode, "analyzed_frames": 0},
    )
    assert not result.changed
    # Existing manual-input validation remains strict: its clients cannot send
    # a keyframe trajectory for center/fit.
    from workers.rendering.media import MediaError

    with pytest.raises(MediaError):
        normalize_crop(resolved, 5_000_000)


@pytest.mark.parametrize("change", [{"time_us": 1}, {"scene_reset": True}, {"x": "shell"}])
def test_resolved_static_plan_cannot_smuggle_a_trajectory_or_expression(change):
    resolved = normalize_crop({"mode": "center"}, 5_000_000)
    resolved["keyframes"][0].update(change)
    from workers.rendering.media import MediaError

    with pytest.raises((ValueError, MediaError)):
        configure(visual((0.3, 0.72, 0.4, 0.20)), crop_plan=resolved)


def test_unresolved_auto_crop_does_not_apply_source_coordinates_directly():
    result = configure(visual((0.3, 0.72, 0.4, 0.20)), crop_plan={"mode": "auto"})
    assert not result.changed and result.reason == "crop_unresolved"


@pytest.mark.parametrize("change", [{"source_width": True}, {"source_height": float("nan")}, {"end_us": 0}])
def test_invalid_geometry_is_rejected_without_altering_caption_style(change):
    with pytest.raises(ValueError):
        configure(VisualContext(), **change)
