"""Speech preservation and safety limits of the opt-in canonical silence EDL."""

import copy
import json
import math
import struct
import wave
from itertools import pairwise

import pytest

from workers.pacing import AudioAnalyzer, PacingEngine
from workers.pacing.edl import MAX_KEEP_INTERVALS, VERSION, plan_silence_edits
from workers.scoring.control import AnalysisError

SECOND = 1_000_000


def word(start, end, text="fictional"):
    return {
        "start_us": start,
        "end_us": end,
        "text": text,
        "timestamp_source": "asr_word",
    }


def transcript(words=None, *, start=0, end=10 * SECOND):
    return {
        "status": "COMPLETED",
        "timeline": {"source_origin_us": 0, "source_duration_us": end},
        "segments": [
            {
                "start_us": start,
                "end_us": end,
                "text": "fictional",
                "words": [word(start, start + SECOND)] if words is None else words,
            }
        ],
    }


def audio(pauses, *, bins=None, end=10 * SECOND):
    if bins is None:
        intervals, cursor = [], 0
        for start, finish in pauses:
            if cursor < start:
                intervals.append((cursor, start, False))
            intervals.append((start, finish, True))
            cursor = finish
        if cursor < end:
            intervals.append((cursor, end, False))
        bins = [
            {
                "start_us": start,
                "end_us": finish,
                "silence": silence,
                "rms": 0.0 if silence else 0.1,
                "saturation": 0.0,
            }
            for start, finish, silence in intervals
        ]
    return {
        "available": True,
        "bins": bins,
        "suggestions": [
            {"kind": "LOW_ENERGY_PAUSE", "start_us": start, "end_us": finish}
            for start, finish in pauses
        ],
    }


def pairs(intervals):
    return [(item["start_us"], item["end_us"]) for item in intervals]


def plan(measured, source=None, **kwargs):
    return plan_silence_edits(
        measured,
        transcript() if source is None else source,
        start_us=kwargs.pop("start_us", 0),
        end_us=kwargs.pop("end_us", 10 * SECOND),
        **kwargs,
    )


def assert_partition(result, start=0, end=10 * SECOND):
    keep, removed = pairs(result["keep_intervals"]), pairs(result["removed_intervals"])
    assert 1 <= len(keep) <= MAX_KEEP_INTERVALS
    assert keep == sorted(keep) and removed == sorted(removed)
    intervals = sorted(keep + removed)
    assert intervals[0][0] == start and intervals[-1][1] == end
    assert all(left < right for left, right in intervals)
    assert all(previous[1] == following[0] for previous, following in pairwise(intervals))
    assert result["source_duration_us"] == end - start
    assert result["output_duration_us"] == sum(right - left for left, right in keep)
    assert result["output_duration_us"] >= SECOND
    assert sum(right - left for left, right in removed) * 2 <= end - start


def test_measured_pause_is_padded_and_source_and_suggestions_stay_unchanged():
    measured = audio([(2 * SECOND, 5 * SECOND)])
    source = transcript([word(0, SECOND), word(6 * SECOND, 7 * SECOND)])
    before = copy.deepcopy((measured, source))
    existing_suggestions = PacingEngine().suggest(measured, source)
    result = plan(measured, source)
    assert pairs(result["removed_intervals"]) == [(2_150_000, 4_850_000)]
    assert pairs(result["keep_intervals"]) == [(0, 2_150_000), (4_850_000, 10 * SECOND)]
    assert result["output_duration_us"] == 7_300_000
    assert result["version"] == VERSION
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert (measured, source) == before
    assert PacingEngine().suggest(measured, source) == existing_suggestions
    assert_partition(result)


def test_every_overlapping_speaker_word_and_margin_is_protected():
    source = transcript([word(0, SECOND), word(3 * SECOND, 4 * SECOND)])
    source["segments"].append(
        {
            "start_us": 2 * SECOND,
            "end_us": 6 * SECOND,
            "text": "other fictional speaker",
            "words": [word(3_500_000, 4_500_000)],
        }
    )
    result = plan(audio([(2 * SECOND, 6 * SECOND)]), source)
    assert pairs(result["removed_intervals"]) == [(2_150_000, 2_850_000), (4_650_000, 5_850_000)]
    protected = [(2_850_000, 4_150_000), (3_350_000, 4_650_000)]
    assert all(
        end <= ps or start >= pe
        for start, end in pairs(result["removed_intervals"])
        for ps, pe in protected
    )
    assert_partition(result)


@pytest.mark.parametrize(
    "words", [[], None, [word(3 * SECOND, 4 * SECOND) | {"timestamp_source": "estimated"}]]
)
def test_segment_without_real_word_alignment_is_preserved_whole(words):
    source = transcript()
    source["segments"].append(
        {"start_us": 2 * SECOND, "end_us": 5 * SECOND, "text": "unknown timing", "words": words}
    )
    result = plan(audio([(2 * SECOND, 6 * SECOND)]), source)
    assert pairs(result["removed_intervals"]) == [(5_150_000, 5_850_000)]
    assert "segment_without_complete_asr_words_protected" in result["warnings"]
    assert_partition(result)


@pytest.mark.parametrize(
    "quality",
    [
        {"word_timestamps": "partial"},
        {"word_timestamps": "absent"},
        {"words_without_timestamps": 1},
        {"zero_duration_words": 1},
    ],
)
def test_global_incomplete_asr_alignment_protects_segments(quality):
    source = transcript([word(0, SECOND)]) | {"quality": quality}
    result = plan(audio([(2 * SECOND, 5 * SECOND)]), source)
    assert result["removed_intervals"] == []
    assert pairs(result["keep_intervals"]) == [(0, 10 * SECOND)]
    assert "segment_without_complete_asr_words_protected" in result["warnings"]


@pytest.mark.parametrize(
    "source",
    [
        {},
        {"segments": []},
        {"segments": None},
        {"segments": [None]},
        {"segments": [{"start_us": -1, "end_us": SECOND, "text": "invalid"}]},
        transcript([word(0, SECOND) | {"start_us": True}]),
        transcript([word(0, SECOND) | {"end_us": 20 * SECOND}]),
        transcript([None]),
        transcript() | {"timeline": {"source_origin_us": "1"}},
        transcript() | {"quality": {"word_timestamps": "imagined"}},
    ],
)
def test_unknown_or_invalid_transcript_never_authorizes_removal(source):
    result = plan(audio([(2 * SECOND, 5 * SECOND)]), source)
    assert result["removed_intervals"] == []
    assert pairs(result["keep_intervals"]) == [(0, 10 * SECOND)]
    assert any(
        warning.startswith("transcript_") and warning.endswith("preserved")
        for warning in result["warnings"]
    )


def test_missing_individual_word_timestamp_protects_its_segment():
    source = transcript([word(0, SECOND), {"text": "unknown", "timestamp_source": "asr_word"}])
    result = plan(audio([(2 * SECOND, 5 * SECOND)]), source)
    assert result["removed_intervals"] == []
    assert "segment_without_complete_asr_words_protected" in result["warnings"]


@pytest.mark.parametrize("source", [None, [], "unknown"])
def test_non_document_transcript_preserves_the_full_clip(source):
    result = plan_silence_edits(
        audio([(2 * SECOND, 5 * SECOND)]), source, start_us=0, end_us=10 * SECOND
    )
    assert result["removed_intervals"] == []
    assert "transcript_invalid_preserved" in result["warnings"]


def test_zero_duration_word_does_not_create_a_guessed_speech_interval():
    source = transcript([word(0, SECOND), word(3 * SECOND, 3 * SECOND)])
    result = plan(audio([(2 * SECOND, 5 * SECOND)]), source)
    assert result["removed_intervals"] == []
    assert "segment_without_complete_asr_words_protected" in result["warnings"]


@pytest.mark.parametrize("origin", [-500_000, 3 * SECOND])
def test_canonical_audio_origin_is_not_applied_twice(origin):
    source = transcript([word(11 * SECOND, 12 * SECOND)], start=10 * SECOND, end=20 * SECOND)
    source["timeline"]["source_origin_us"] = origin
    result = plan(
        audio([(13 * SECOND, 16 * SECOND)], end=20 * SECOND),
        source,
        start_us=10 * SECOND,
        end_us=20 * SECOND,
    )
    assert pairs(result["removed_intervals"]) == [(13_150_000, 15_850_000)]
    assert result["source_duration_us"] == 10 * SECOND
    assert_partition(result, 10 * SECOND, 20 * SECOND)


def test_actual_pcm_measurements_feed_the_edl_without_offset_remapping(tmp_path):
    path = tmp_path / "fictional-energy-pattern.wav"
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16000)
        output.writeframes(
            struct.pack("<h", 3000) * 16000 + b"\x00\x00" * 32000 + struct.pack("<h", 3000) * 16000
        )
    measured = AudioAnalyzer().analyze(path, duration_us=6 * SECOND, offset_us=SECOND)
    source = transcript([word(SECOND, 2 * SECOND), word(4 * SECOND, 5 * SECOND)], end=6 * SECOND)
    source["timeline"]["source_origin_us"] = SECOND
    result = plan(measured, source, end_us=6 * SECOND)
    assert pairs(result["removed_intervals"]) == [(2_150_000, 3_850_000)]
    assert_partition(result, 0, 6 * SECOND)


@pytest.mark.parametrize("pause", [(2 * SECOND, 2_699_999), (2 * SECOND, 2_999_999)])
def test_short_pause_or_post_padding_fragment_is_not_removed(pause):
    result = plan(audio([pause]))
    assert result["removed_intervals"] == []
    assert_partition(result)


def test_short_fragments_created_by_speech_subtraction_are_preserved():
    result = plan(
        audio([(2 * SECOND, 4 * SECOND)]),
        transcript([word(0, SECOND), word(2_750_000, 3_250_000)]),
    )
    assert result["removed_intervals"] == []
    assert_partition(result)


def test_gap_in_audio_evidence_cannot_be_treated_as_silence():
    measured = audio([(2 * SECOND, 5 * SECOND)])
    measured["bins"] = [
        {"start_us": 2 * SECOND, "end_us": 3 * SECOND, "rms": 0, "saturation": 0, "silence": True},
        {"start_us": 3_100_000, "end_us": 5 * SECOND, "rms": 0, "saturation": 0, "silence": True},
    ]
    result = plan(measured)
    assert result["removed_intervals"] == []
    assert "pause_without_continuous_low_energy_skipped" in result["warnings"]


def test_non_silent_bin_inside_pause_prevents_removal():
    measured = audio([(2 * SECOND, 5 * SECOND)])
    measured["bins"][1]["silence"] = False
    result = plan(measured)
    assert result["removed_intervals"] == []
    assert "pause_without_continuous_low_energy_skipped" in result["warnings"]


def test_adjacent_measured_silent_bins_are_contiguous_evidence():
    measured = audio([(2 * SECOND, 5 * SECOND)])
    measured["bins"][1:2] = [
        measured["bins"][1] | {"end_us": 3 * SECOND},
        measured["bins"][1] | {"start_us": 3 * SECOND},
    ]
    result = plan(measured)
    assert pairs(result["removed_intervals"]) == [(2_150_000, 4_850_000)]
    assert_partition(result)


def test_hesitation_words_and_suggestions_never_authorize_cuts():
    source = transcript([word(0, SECOND, "uh")])
    measured = audio([(2 * SECOND, 5 * SECOND)])
    measured["suggestions"][0]["kind"] = "POSSIBLE_HESITATION"
    result = plan(measured, source)
    assert result["removed_intervals"] == []


@pytest.mark.parametrize(
    "mutation", ["overlap", "silence_type", "nan_rms", "bad_time", "missing_bins"]
)
def test_invalid_audio_evidence_preserves_source(mutation):
    measured = audio([(2 * SECOND, 5 * SECOND)])
    if mutation == "overlap":
        measured["bins"][1]["start_us"] = SECOND
    elif mutation == "silence_type":
        measured["bins"][1]["silence"] = "true"
    elif mutation == "nan_rms":
        measured["bins"][1]["rms"] = math.nan
    elif mutation == "bad_time":
        measured["suggestions"][0]["end_us"] = 2 * SECOND
    else:
        del measured["bins"]
    result = plan(measured)
    assert result["removed_intervals"] == []
    assert "audio_invalid_preserved" in result["warnings"]


def test_more_than_half_removal_falls_back_without_partial_edits():
    result = plan(audio([(2 * SECOND, 9 * SECOND)]))
    assert result["removed_intervals"] == []
    assert "maximum_removal_ratio_exceeded_preserved" in result["warnings"]
    assert_partition(result)


def test_exactly_half_can_be_removed_when_speech_and_minimum_are_preserved():
    result = plan(audio([(2 * SECOND, 7_300_000)]))
    assert result["output_duration_us"] == 5 * SECOND
    assert_partition(result)


def test_total_output_minimum_preserves_short_clip():
    measured = audio([(500_000, SECOND)], end=1_500_000)
    source = transcript([word(0, 100_000)], end=1_500_000)
    result = plan(measured, source, end_us=1_500_000, padding_us=0, min_silence_us=100_000)
    assert result["output_duration_us"] == SECOND
    measured = audio([(500_000, 1_100_000)], end=1_500_000)
    result = plan(measured, source, end_us=1_500_000, padding_us=0, min_silence_us=100_000)
    assert result["removed_intervals"] == []
    assert "minimum_output_duration_preserved" in result["warnings"]


def test_already_short_source_is_preserved_and_warned():
    result = plan(audio([], end=900_000), {}, end_us=900_000)
    assert result["output_duration_us"] == 900_000
    assert result["removed_intervals"] == []
    assert "source_shorter_than_minimum_output_preserved" in result["warnings"]


def test_piece_limit_has_integral_fallback_not_arbitrary_pause_selection():
    end = 131 * SECOND
    pauses = [(i * SECOND, i * SECOND + 700_000) for i in range(1, 130, 2)]
    source = transcript([word(0, 100_000)], end=end)
    result = plan(audio(pauses, end=end), source, end_us=end, padding_us=0)
    assert result["removed_intervals"] == []
    assert "maximum_keep_intervals_exceeded_preserved" in result["warnings"]
    assert_partition(result, 0, end)
    allowed = plan(audio(pauses[:63], end=end), source, end_us=end, padding_us=0)
    assert len(allowed["keep_intervals"]) == 64
    assert_partition(allowed, 0, end)


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"start_us": True}, "INVALID_EDL_INTERVAL"),
        ({"start_us": -1}, "INVALID_EDL_INTERVAL"),
        ({"end_us": 0}, "INVALID_EDL_INTERVAL"),
        ({"end_us": 10.0}, "INVALID_EDL_INTERVAL"),
        ({"min_silence_us": 0}, "INVALID_EDL_CONFIGURATION"),
        ({"min_silence_us": True}, "INVALID_EDL_CONFIGURATION"),
        ({"padding_us": -1}, "INVALID_EDL_CONFIGURATION"),
        ({"padding_us": math.inf}, "INVALID_EDL_CONFIGURATION"),
    ],
)
def test_invalid_request_parameters_raise_sanitized_errors(kwargs, code):
    with pytest.raises(AnalysisError) as caught:
        plan(audio([(2 * SECOND, 5 * SECOND)]), **kwargs)
    assert caught.value.code == code
