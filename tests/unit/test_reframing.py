import pytest

from workers.reframing import ReframePlanner, crop_filter, normalize_crop
from workers.rendering.clips import _interval, filter_path
from workers.rendering.media import FFmpegRunner, MediaError


@pytest.mark.parametrize(
    "crop",
    [
        {"x": float("nan")},
        {"zoom": 2.1},
        {"x": -0.1},
        {"mode": "script"},
        {"filter": "crop=10:10"},
        {"coordinates": "pixels"},
        {"mode": "track", "keyframes": []},
        {"mode": "track", "keyframes": [{"time_us": 0, "x": "iw/2", "y": 0.5}]},
        {
            "mode": "track",
            "keyframes": [{"time_us": 1, "x": 0.5, "y": 0.5}, {"time_us": 1, "x": 0.5, "y": 0.5}],
        },
        {"mode": "track", "keyframes": [{"time_us": 2_000_000, "x": 0.5, "y": 0.5}]},
    ],
)
def test_unsafe_or_unbounded_crop_options_are_rejected(crop):
    with pytest.raises(MediaError):
        normalize_crop(crop, 1_000_000)


def test_every_manual_keyframe_is_encoded_and_scene_reset_is_a_step():
    plan = normalize_crop(
        {
            "mode": "track",
            "zoom": 1.5,
            "keyframes": [
                {"time_us": 0, "x": 0.2, "y": 0.4},
                {"time_us": 1_000_000, "x": 0.45, "y": 0.5},
                {"time_us": 2_000_000, "x": 0.8, "y": 0.7, "scene_reset": True},
            ],
        },
        3_000_000,
    )
    graph = crop_filter(plan)
    assert "lt(t,1.000000)" in graph and "lt(t,2.000000)" in graph
    assert "0.20000000" in graph and "0.45000000" in graph and "0.80000000" in graph
    assert "(t-0.000000)/1.000000" in graph
    assert "(t-1.000000)" not in graph  # No camera slide across scene cut.
    assert "/1.50000000/2" in graph and "min(iw-ow" in graph


def test_manual_crop_uses_normalized_center_and_fit_preserves_all_content():
    plan = normalize_crop({"mode": "center", "zoom": 2, "x": 0.9, "y": 0.2}, 1_000_000)
    assert plan["keyframes"][0]["x"] == 0.9
    assert "force_original_aspect_ratio=decrease" in crop_filter(
        normalize_crop({"mode": "fit"}, 1_000_000)
    )


def test_planner_frame_budget_and_clip_intervals_are_bounded():
    with pytest.raises(ValueError):
        ReframePlanner(FFmpegRunner(), max_frames=65)
    for start, end in ((0, 0), (-1, 3), (0, 300_000_001), (True, 3)):
        with pytest.raises(MediaError):
            _interval(start, end)


def test_filter_path_escapes_both_filter_layers(tmp_path):
    path = tmp_path / "a'b, [x]; captions.ass"
    escaped = filter_path(path)
    assert "\\\\\\'" in escaped
    assert r"\," in escaped and r"\[" in escaped and r"\;" in escaped and r"\ " in escaped


from workers.reframing.tracking import DEAD_ZONE, HOLD_US, follow_step  # noqa: E402


def test_lost_face_holds_then_eases_back_without_jumping():
    held = follow_step((0.8, 0.4), None, elapsed_s=0.4, since_face_us=HOLD_US, scene_reset=False)
    assert held == (0.8, 0.4)  # A hand or object crossing the frame does not move the crop.
    x, _ = follow_step((0.8, 0.4), None, elapsed_s=1.0, since_face_us=HOLD_US + 1, scene_reset=False)
    assert 0.74 < x < 0.8  # Eases toward center at a bounded speed, not a jump to 0.5.
    assert follow_step((0.5, 0.5), None, elapsed_s=9, since_face_us=None, scene_reset=False) == (
        0.5,
        0.5,
    )


def test_face_jitter_inside_dead_zone_is_ignored_and_real_moves_are_smoothed():
    base = (0.5, 0.5)
    near = (0.5 + DEAD_ZONE[0] * 0.9, 0.5)
    assert follow_step(base, near, elapsed_s=0.4, since_face_us=0, scene_reset=False) == base
    x, _ = follow_step(base, (0.9, 0.5), elapsed_s=0.4, since_face_us=0, scene_reset=False)
    assert 0.5 < x < 0.9  # Moves toward the face but never teleports.


def test_scene_cut_snaps_to_new_face_or_center():
    assert follow_step((0.2, 0.2), (0.7, 0.4), elapsed_s=0.4, since_face_us=0, scene_reset=True) == (
        0.7,
        0.4,
    )
    assert follow_step((0.2, 0.2), None, elapsed_s=0.4, since_face_us=0, scene_reset=True) == (
        0.5,
        0.5,
    )
