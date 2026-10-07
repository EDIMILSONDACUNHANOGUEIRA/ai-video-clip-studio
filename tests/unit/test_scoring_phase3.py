"""Criteria and boundary tests for original, deterministic local analysis."""

import math
import wave

import cv2
import numpy as np
import pytest

from workers.pacing import AudioAnalyzer, PacingEngine
from workers.scene_detection import SceneDetector
from workers.scoring.control import AnalysisError, Budget
from workers.scoring.engine import DEFAULT_WEIGHTS, ClipScoringEngine
from workers.scoring.segmenter import PRESETS, Segmenter
from workers.scoring.selector import ClipSelector

SECOND = 1_000_000


def transcript(seconds=100, *, words=True):
    segments = []
    for start in range(0, seconds, 5):
        end = min(seconds, start + 5)
        segment = {
            "start_us": start * SECOND,
            "end_us": end * SECOND,
            "text": f"How can we explain example {start}?",
            "words": [],
        }
        if words:
            segment["words"] = [
                {
                    "start_us": index * SECOND,
                    "end_us": (index + 1) * SECOND,
                    "text": "example." if index == end - 1 else "example",
                }
                for index in range(start, end)
            ]
        segments.append(segment)
    return {
        "timeline": {"source_origin_us": 0, "source_duration_us": seconds * SECOND},
        "segments": segments,
    }


def candidate(start=0, end=20, score=80):
    return {
        "start_us": start * SECOND,
        "end_us": end * SECOND,
        "score": score,
        "text": "How can we build this example? It works.",
        "starts_at_boundary": True,
        "ends_at_boundary": True,
    }


def wav_file(path, samples, *, rate=16000):
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(np.asarray(samples, dtype="<i2").tobytes())
    return path


@pytest.mark.parametrize("preset", PRESETS)
def test_presets_use_observed_word_boundaries_and_minimum_duration(preset):
    source = transcript()
    result = Segmenter().generate(source, duration_us=100 * SECOND, preset=preset)
    assert result
    minimum, maximum = PRESETS[preset]
    starts = {word["start_us"] for segment in source["segments"] for word in segment["words"]}
    ends = {word["end_us"] for segment in source["segments"] for word in segment["words"]}
    assert all(minimum <= item["end_us"] - item["start_us"] <= maximum for item in result)
    assert all(item["start_us"] in starts and item["end_us"] in ends for item in result)
    assert len({(item["start_us"], item["end_us"]) for item in result}) == len(result)


def test_missing_word_timestamps_remain_whole_segments():
    source = {
        "segments": [
            {
                "start_us": 0,
                "end_us": 50 * SECOND,
                "text": "Entire observed ASR segment.",
                "words": [],
            }
        ]
    }
    assert Segmenter().generate(source, duration_us=50 * SECOND, preset="15_30") == []
    result = Segmenter().generate(source, duration_us=50 * SECOND, preset="30_60")
    assert [(item["start_us"], item["end_us"], item["boundary_quality"]) for item in result] == [
        (0, 50 * SECOND, "segment")
    ]
    assert source["segments"][0]["words"] == []


@pytest.mark.parametrize("source", [transcript(14), {"segments": []}])
def test_short_or_empty_transcript_never_fabricates_candidate(source):
    assert Segmenter().generate(source, duration_us=14 * SECOND) == []


def test_overlapping_word_is_never_partially_cut():
    source = transcript(30)
    # First word of second segment overlaps the last word of the first.
    source["segments"][0]["end_us"] = 5_100_000
    source["segments"][0]["words"][-1]["end_us"] = 5_100_000
    result = Segmenter().generate(source, duration_us=30 * SECOND)
    words = [word for segment in source["segments"] for word in segment["words"]]
    assert result
    assert all(
        not any(word["start_us"] < item[edge] < word["end_us"] for word in words)
        for item in result
        for edge in ("start_us", "end_us")
    )


@pytest.mark.parametrize(
    "source",
    [
        {"segments": [{"start_us": -1, "end_us": 20 * SECOND, "text": "invalid"}]},
        {"segments": [{"start_us": 0, "end_us": 20 * SECOND, "text": "invalid", "words": [None]}]},
        {
            "segments": [
                {
                    "start_us": 0,
                    "end_us": 20 * SECOND,
                    "text": "invalid",
                    "words": [
                        {"start_us": 0, "end_us": 10 * SECOND, "text": "long"},
                        {"start_us": SECOND, "end_us": 2 * SECOND, "text": "nested"},
                    ],
                }
            ]
        },
    ],
)
def test_invalid_transcript_intervals_fail_explicitly(source):
    with pytest.raises(AnalysisError):
        Segmenter().generate(source, duration_us=20 * SECOND)


def test_anchor_cap_samples_late_regions_not_just_opening():
    result = Segmenter(max_anchors=4).generate(transcript(200), duration_us=200 * SECOND)
    assert any(item["start_us"] > 100 * SECOND for item in result)
    assert len(result) <= 12


def test_missing_metrics_are_not_zero_and_coverage_is_reported():
    engine = ClipScoringEngine()
    metrics = dict.fromkeys(DEFAULT_WEIGHTS)
    metrics["hook"] = 0.8
    observed = engine.score_metrics(metrics)
    assert observed["score"] == 80
    assert observed["coverage"] == 0.2
    assert observed["metrics"]["audio"] is None
    absent = engine.score_metrics(dict.fromkeys(DEFAULT_WEIGHTS))
    assert absent["score"] is None and absent["coverage"] == 0
    metrics["audio"] = 0
    assert engine.score_metrics(metrics)["score"] == 46


@pytest.mark.parametrize("value", [math.nan, math.inf, -0.1, 1.1, True, "0.5"])
def test_metrics_reject_nonfinite_out_of_range_and_boolean_values(value):
    metrics = dict.fromkeys(DEFAULT_WEIGHTS)
    metrics["hook"] = value
    with pytest.raises(AnalysisError, match="Não foi possível"):
        ClipScoringEngine().score_metrics(metrics)


def test_scoring_weights_and_heuristic_reasons_are_versioned():
    engine = ClipScoringEngine()
    assert dict(DEFAULT_WEIGHTS) == {
        "hook": 0.20,
        "speech": 0.20,
        "audio": 0.15,
        "visual": 0.15,
        "semantic": 0,
        "standalone": 0.30,
    }
    question = engine.score(candidate(), duration_us=20 * SECOND)
    plain = engine.score(
        {**candidate(), "text": "We can build this example. It works."}, duration_us=20 * SECOND
    )
    assert question["metrics"]["hook"] > plain["metrics"]["hook"]
    assert question["coverage"] == 0.7
    assert question["metrics"]["semantic"] is None
    assert question["version"] == "deterministic-clip-score-v1"
    assert any("não prevê viralização" in reason for reason in question["reasons"])
    weights = dict(DEFAULT_WEIGHTS)
    weights["semantic"] = 0.1
    weights["standalone"] -= 0.1
    with pytest.raises(AnalysisError):
        ClipScoringEngine(weights)


def test_audio_coverage_and_saturation_have_real_effects():
    clip = candidate()
    clean = [{"start_us": 0, "end_us": 20 * SECOND, "rms": 0.1, "saturation": 0, "silence": False}]
    clipped = [{**clean[0], "saturation": 0.2}]
    incomplete = [{**clean[0], "end_us": 10 * SECOND}]
    assert ClipScoringEngine.audio_metric(clip, clean) == 1
    assert ClipScoringEngine.audio_metric(clip, clipped) == pytest.approx(0.2)
    assert ClipScoringEngine.audio_metric(clip, incomplete) is None


@pytest.mark.parametrize(
    "metric,value",
    [("rms", math.nan), ("rms", True), ("saturation", math.inf), ("silence", "false")],
)
def test_audio_signal_validation_rejects_ambiguous_values(metric, value):
    signal = {
        "start_us": 0,
        "end_us": 20 * SECOND,
        "rms": 0.1,
        "saturation": 0,
        "silence": False,
        metric: value,
    }
    with pytest.raises(AnalysisError) as error:
        ClipScoringEngine.audio_metric(candidate(), [signal])
    assert error.value.code == "INVALID_AUDIO_SIGNAL"


@pytest.mark.parametrize("value", [True, math.nan, math.inf])
def test_visual_signal_validation_rejects_ambiguous_values(value):
    with pytest.raises(AnalysisError) as error:
        ClipScoringEngine.visual_metric(
            candidate(), [{"start_us": 0, "end_us": 20 * SECOND, "change_score": value}]
        )
    assert error.value.code == "INVALID_VISUAL_SIGNAL"


def test_visual_activity_penalizes_excessive_cuts_and_requires_coverage():
    clip = candidate()
    static = [{"start_us": 0, "end_us": 20 * SECOND, "change_score": 0}]
    moderate = [
        {"start_us": start * SECOND, "end_us": min(start + 5, 20) * SECOND, "change_score": 1}
        for start in range(0, 20, 5)
    ]
    excessive = [
        {"start_us": start * SECOND, "end_us": (start + 1) * SECOND, "change_score": 1}
        for start in range(20)
    ]
    assert ClipScoringEngine.visual_metric(clip, moderate) > ClipScoringEngine.visual_metric(
        clip, static
    )
    assert ClipScoringEngine.visual_metric(clip, excessive) == 0
    assert ClipScoringEngine.visual_metric(clip, [{**static[0], "end_us": 10 * SECOND}]) is None


def test_overlap_uses_intersection_not_distance_between_starts():
    selector = ClipSelector()
    assert selector.conflict(candidate(0, 90), candidate(60, 90))
    assert not selector.conflict(candidate(0, 20), candidate(20, 40))
    result = selector.select(
        [candidate(0, 90, 95), candidate(60, 90, 90), candidate(90, 110, 80)],
        duration_us=120 * SECOND,
        max_clips=3,
    )
    assert [item["start_us"] for item in result if item["selected"]] == [0, 90 * SECOND]


def test_selection_is_deterministic_and_promotes_comparable_regional_diversity():
    source = [candidate(0, 15, 95), candidate(20, 35, 91), candidate(100, 120, 86)]
    result = ClipSelector().select(source, duration_us=150 * SECOND, max_clips=2)
    assert [item["start_us"] for item in result if item["selected"]] == [0, 100 * SECOND]
    assert ClipSelector().select(source, duration_us=150 * SECOND, max_clips=2) == result
    assert "selected" not in source[0]
    assert result[-1]["score"] == 86
    assert not ClipSelector().select([candidate(score=None)], duration_us=30 * SECOND)[0][
        "selected"
    ]


def test_pcm_rms_saturation_pause_and_canonical_offset(tmp_path):
    samples = np.concatenate((np.full(16000, 32767), np.zeros(16000)))
    path = wav_file(tmp_path / "pcm.wav", samples)
    measured = AudioAnalyzer().analyze(path, duration_us=4 * SECOND, offset_us=SECOND)
    assert measured["bins"][0]["start_us"] == SECOND
    assert measured["bins"][0]["rms"] == pytest.approx(32767 / 32768)
    assert measured["bins"][0]["saturation"] == 1
    pause = measured["suggestions"][0]
    assert (pause["start_us"], pause["end_us"]) == (2 * SECOND, 3 * SECOND)
    assert pause["requires_review"] and not pause["automatic_removal"]
    assert (
        PacingEngine().suggest(measured, {"segments": []})["suggestions"] == measured["suggestions"]
    )


def test_negative_origin_measures_only_visible_pcm_samples(tmp_path):
    samples = np.concatenate((np.full(800, 32767), np.zeros(800)))
    measured = AudioAnalyzer().analyze(
        wav_file(tmp_path / "origin.wav", samples), duration_us=SECOND, offset_us=-50_000
    )
    assert measured["bins"] == [
        {"start_us": 0, "end_us": 50_000, "rms": 0, "saturation": 0, "silence": True}
    ]


def test_wrong_pcm_format_and_declared_audio_limit_fail(tmp_path):
    path = wav_file(tmp_path / "wrong.wav", np.zeros(16000), rate=8000)
    with pytest.raises(AnalysisError) as error:
        AudioAnalyzer().analyze(path, duration_us=2 * SECOND)
    assert error.value.code == "UNSUPPORTED_ANALYSIS_AUDIO"
    path = wav_file(tmp_path / "long.wav", np.zeros(16000))
    with pytest.raises(AnalysisError) as error:
        AudioAnalyzer(max_duration_us=SECOND // 2).analyze(path, duration_us=SECOND // 2)
    assert error.value.code == "AUDIO_ANALYSIS_LIMIT"


def test_hsv_includes_grayscale_value_channel():
    black = SceneDetector.histogram(np.zeros((90, 160, 3), dtype=np.uint8))
    white = SceneDetector.histogram(np.full((90, 160, 3), 255, dtype=np.uint8))
    assert cv2.compareHist(black, white, cv2.HISTCMP_BHATTACHARYYA) == pytest.approx(1)


def test_cancellation_timeout_and_limits_are_checked_before_video_io(tmp_path):
    with pytest.raises(AnalysisError) as error:
        SceneDetector().detect(
            tmp_path / "absent.mp4", duration_us=SECOND, budget=Budget.start(cancelled=lambda: True)
        )
    assert error.value.code == "ANALYSIS_CANCELLED"
    with pytest.raises(AnalysisError) as error:
        Segmenter().generate(transcript(20), duration_us=20 * SECOND, budget=Budget(deadline=0))
    assert error.value.code == "ANALYSIS_TIMEOUT"
    with pytest.raises(AnalysisError) as error:
        SceneDetector(max_duration_us=SECOND).detect(
            tmp_path / "absent.mp4", duration_us=2 * SECOND
        )
    assert error.value.code == "VIDEO_ANALYSIS_LIMIT"


@pytest.mark.parametrize(
    "constructor,kwargs",
    [
        (SceneDetector, {"threshold": math.nan}),
        (SceneDetector, {"sample_fps": True}),
        (AudioAnalyzer, {"silence_rms": "low"}),
        (AudioAnalyzer, {"min_pause_us": math.inf}),
        (ClipSelector, {"max_iou": None}),
        (Segmenter, {"max_units": True}),
    ],
)
def test_configuration_rejects_nonfinite_and_wrong_types(constructor, kwargs):
    with pytest.raises(AnalysisError):
        constructor(**kwargs)
