"""Final quality gate and the motion/loudness/caption-overlap measurements."""

import math
import struct

import pytest

from workers.advanced import quality
from workers.advanced.quality import (
    ProfessionalQualityGate,
    approximate_loudness,
    frame_difference,
    frame_period_us,
)
from workers.ai_editor.quality_gate import quality_gate
from workers.rendering.media import FFmpegRunner

SIZE = 128 * 128


def textured(shift=0):
    return bytes((i + shift) % 256 for i in range(SIZE))


def sine(amplitude, samples=16000, hz=1000):
    return b"".join(
        struct.pack("<h", round(amplitude * 32767 * math.sin(2 * math.pi * hz * n / 8000)))
        for n in range(samples)
    )


def metadata():
    return {
        "duration_us": 2_000_000, "width": 1080, "height": 1920, "has_audio": True,
        "video_stream_index": 0, "audio_stream_index": 1, "canonical_origin_us": 0,
        "format_start_us": 0, "sample_aspect_ratio": "1:1", "rotation_degrees": 0,
    }


def gate(monkeypatch, tmp_path, *, frame, pcm):
    path = tmp_path / "export.mp4"
    path.write_bytes(b"fictitious authorized export")
    runner = FFmpegRunner(timeout_seconds=10)
    monkeypatch.setattr(quality.MediaProbe, "inspect", lambda *a, **k: metadata())
    monkeypatch.setattr(runner, "decode", lambda *a, **k: None)

    def run(args, **kwargs):
        if "s16le" in args:
            return pcm
        return frame(float(args[args.index("-ss") + 1]))

    monkeypatch.setattr(runner, "_run", run)
    return ProfessionalQualityGate(runner), path


def statuses(report):
    return {c.code: c.status for c in report.checks}


def test_frame_difference_is_bounded_and_rejects_other_sizes():
    assert frame_difference(textured(), textured()) == 0
    assert frame_difference(bytes(SIZE), bytes([255]) * SIZE) == 1
    with pytest.raises(ValueError):
        frame_difference(bytes(10), bytes(10))


def test_approximate_loudness_gates_silence_and_matches_mean_square():
    assert approximate_loudness([]) is None
    assert approximate_loudness([0.0, 1e-12]) is None
    # 0.25 full-scale sine: mean square 0.03125 → -0.691 + 10·log10(0.03125).
    assert approximate_loudness([0.03125] * 4) == pytest.approx(-15.74, abs=0.01)
    # A much quieter block falls under the relative gate and is ignored.
    assert approximate_loudness([0.03125] * 4 + [1e-6]) == pytest.approx(-15.74, abs=0.01)


def test_moving_picture_and_normal_speech_level_pass(monkeypatch, tmp_path):
    runner_gate, path = gate(
        monkeypatch, tmp_path, frame=lambda s: textured(round(s * 1000)), pcm=sine(0.25)
    )
    report = runner_gate.run(path, expected_duration_us=2_000_000, expected_audio=True)
    checks = statuses(report)
    assert checks["FROZEN_SAMPLES"] == "PASS" and checks["DUPLICATED_FRAMES"] == "PASS"
    assert checks["LOUDNESS_APPROXIMATE"] == "PASS"
    assert report.measurements.frozen_samples == 0
    assert report.measurements.duplicate_frame_fraction == 0
    assert -17 < report.measurements.approximate_loudness_lufs < -14
    assert report.status == "PASS"


def test_frozen_picture_duplicates_and_quiet_audio_only_warn(monkeypatch, tmp_path):
    runner_gate, path = gate(monkeypatch, tmp_path, frame=lambda s: textured(), pcm=sine(0.02))
    report = runner_gate.run(path, expected_duration_us=2_000_000, expected_audio=True)
    checks = statuses(report)
    assert checks["FROZEN_SAMPLES"] == "WARNING"
    assert checks["DUPLICATED_FRAMES"] == "WARNING"
    assert checks["LOUDNESS_APPROXIMATE"] == "WARNING"
    assert report.measurements.frozen_samples >= 2
    assert report.measurements.duplicate_frame_fraction == 1
    assert report.measurements.approximate_loudness_lufs < -24
    assert report.status == "WARNING"
    assert not any(c.status == "FAIL" for c in report.checks)


def test_flat_frames_are_not_reported_as_frozen(monkeypatch, tmp_path):
    # A uniform card has no detail to compare; a title card is not a freeze.
    runner_gate, path = gate(
        monkeypatch, tmp_path, frame=lambda s: bytes([128]) * SIZE, pcm=sine(0.25)
    )
    report = runner_gate.run(path)
    assert report.measurements.frozen_samples == 0
    assert statuses(report)["FROZEN_SAMPLES"] == "PASS"


def test_overlapping_caption_cues_are_counted(monkeypatch, tmp_path):
    runner_gate, path = gate(
        monkeypatch, tmp_path, frame=lambda s: textured(round(s * 1000)), pcm=sine(0.25)
    )
    cues = [
        {"start_us": 0, "end_us": 900_000, "text": "Primeira fala"},
        {"start_us": 600_000, "end_us": 1_400_000, "text": "Segunda fala"},
        {"start_us": 1_400_000, "end_us": 1_900_000, "text": "Terceira"},
    ]
    report = runner_gate.run(path, captions=cues)
    assert report.measurements.overlapping_caption_cues == 1
    assert statuses(report)["CAPTION_OVERLAP"] == "WARNING"
    touching = runner_gate.run(path, captions=[cues[0], cues[2]])
    assert statuses(touching)["CAPTION_OVERLAP"] == "PASS"


def rendered(**changes):
    result = {
        "output_duration_us": 30_000_000,
        "metadata": {"width": 1080, "height": 1920, "duration_us": 30_020_000},
        "warnings": [],
        "captions": {},
    }
    result.update(changes)
    return result


def report(effects=(), sounds=0, visuals=0, semantic=None, review=True, layout=None):
    return {
        "compilation": {
            "effects": {"items": [{"type": kind} for kind in effects]},
            "sounds": [{}] * sounds,
            "visuals": [{}] * visuals,
            "subject_layout": layout,
        },
        "understanding": {"semantic_catalog": semantic},
        "workflow": {"render_review": {"status": "PASS"} if review else None},
    }


def codes(gate_result):
    return {c["code"]: c["status"] for c in gate_result["checks"]}


def test_clean_render_passes_without_blocking():
    result = quality_gate(rendered(), {}, report(), {"status": "PASS"})
    assert result["status"] == "PASS" and result["blocks_export"] is False
    assert codes(result) == {
        "RESOLUTION": "PASS", "DURATION": "PASS", "RENDER_REVIEW": "PASS",
        "PROFESSIONAL_QUALITY": "PASS",
    }


@pytest.mark.parametrize(
    ("output_format", "size"),
    [("9:16", (1080, 1920)), ("4:5", (1080, 1350)),
     ("1:1", (1080, 1080)), ("16:9", (1920, 1080))],
)
def test_resolution_uses_requested_format_and_rejects_wrong_dimensions(output_format, size):
    document = {"output_format": output_format}
    metadata = {"width": size[0], "height": size[1], "duration_us": 30_000_000}
    accepted = quality_gate(rendered(metadata=metadata), document, None, None)
    assert codes(accepted)["RESOLUTION"] == "PASS"
    assert accepted["blocks_export"] is False
    rejected = quality_gate(rendered(metadata=metadata | {"height": size[1] - 2}),
                            document, None, None)
    assert codes(rejected)["RESOLUTION"] == "FAIL"
    assert rejected["blocks_export"] is True


@pytest.mark.parametrize(
    ("output_format", "height"),
    [("9:16", 640), ("4:5", 450), ("1:1", 360), ("16:9", 202)],
)
def test_preview_resolution_overrides_the_full_format(output_format, height):
    preview = rendered(preview={"width": 360, "height": height},
                       metadata={"width": 360, "height": height, "duration_us": 30_000_000})
    accepted = quality_gate(preview, {"output_format": output_format}, None, None)
    assert codes(accepted)["RESOLUTION"] == "PASS"


def test_editorial_excess_is_a_warning_never_a_block():
    result = quality_gate(
        rendered(warnings=["EDL_WORD_BOUNDARY_CLIPPED"],
                 captions={"smart": {"scaled_cues": 2}}),
        {"music_asset_id": "music", "music_volume": 0.5, "music_ducking": True},
        report(effects=["transition"] * 4 + ["zoom"] * 4, sounds=4, visuals=1,
               layout={"reason": "no_safe_position"}),
        None,
    )
    checks = codes(result)
    for code in ("SFX_DENSITY", "TRANSITION_DENSITY", "ZOOM_DENSITY", "MUSIC_LEVEL",
                 "BROLL_RELEVANCE", "CAPTION_OVER_SUBJECT", "CAPTION_FIT", "CUT_INSIDE_SPEECH"):
        assert checks[code] == "WARNING", code
    assert result["status"] == "WARNING" and result["blocks_export"] is False
    assert result["cosmetic_warnings_block"] is False


def test_moderate_density_and_measured_broll_pass():
    result = quality_gate(
        rendered(), {"music_asset_id": "music", "music_volume": 0.15},
        report(effects=["transition", "zoom", "zoom"], sounds=2, visuals=2,
               semantic={"version": "clip"}),
        None,
    )
    checks = codes(result)
    assert {checks[c] for c in ("SFX_DENSITY", "TRANSITION_DENSITY", "ZOOM_DENSITY",
                                "MUSIC_LEVEL", "BROLL_RELEVANCE")} == {"PASS"}
    assert result["status"] == "PASS"


@pytest.mark.parametrize("changes", [
    {"metadata": {"width": 720, "height": 1280, "duration_us": 30_000_000}},
    {"metadata": {"width": 1080, "height": 1920, "duration_us": 29_000_000}},
])
def test_technical_mismatch_blocks_export(changes):
    result = quality_gate(rendered(**changes), {}, None, None)
    assert result["status"] == "FAIL" and result["blocks_export"] is True


def test_preview_is_checked_against_its_own_size_and_professional_fail_propagates():
    preview = rendered(
        preview={"width": 360, "height": 640},
        metadata={"width": 360, "height": 640, "duration_us": 30_000_000},
    )
    assert codes(quality_gate(preview, {}, None, None))["RESOLUTION"] == "PASS"
    failed = quality_gate(rendered(), {}, report(review=False), {"status": "FAIL"})
    assert codes(failed)["RENDER_REVIEW"] == "WARNING"
    assert failed["status"] == "FAIL" and failed["blocks_export"] is True
    odd = quality_gate(rendered(), {}, None, {"status": "SKIPPED"})
    assert codes(odd)["PROFESSIONAL_QUALITY"] == "WARNING"


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"avg_frame_rate": "12/1"}, 83_334),
        ({"avg_frame_rate": "30000/1001"}, 33_367),
        ({"avg_frame_rate": "0/0", "r_frame_rate": "60/1"}, 16_667),
        ({"avg_frame_rate": "1000/1"}, 33_334),
        ({}, 33_334),
    ],
)
def test_neighbour_probe_uses_the_stream_frame_period(metadata, expected):
    # A fixed 30 fps step lands on the same frame of slower streams (false duplicates).
    assert frame_period_us(metadata) == expected
