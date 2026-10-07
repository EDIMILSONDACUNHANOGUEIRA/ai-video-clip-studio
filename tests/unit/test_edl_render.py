from copy import deepcopy
from pathlib import Path

import pytest

from workers.captions import CaptionRenderer
from workers.rendering.clips import _music_options
from workers.rendering.edl import edit_decision_list, project_captions
from workers.rendering.graph import bounded_graph_command
from workers.rendering.media import MediaError


@pytest.mark.parametrize(
    "intervals",
    [
        [],
        {},
        [{"start_us": True, "end_us": 2}],
        [{"start_us": 0, "end_us": 0}],
        [{"start_us": -1, "end_us": 2}],
        [{"start_us": 1, "end_us": 11}],
        [{"start_us": 2, "end_us": 5}, {"start_us": 4, "end_us": 7}],
        [{"start_us": 5, "end_us": 7}, {"start_us": 0, "end_us": 2}],
        [{"start_us": 0, "end_us": 2, "filter": "untrusted"}],
        [{"start_us": i, "end_us": i + 1} for i in range(65)],
    ],
)
def test_edl_rejects_unordered_overlapping_unbounded_or_untrusted_spans(intervals):
    with pytest.raises(MediaError) as caught:
        edit_decision_list(0, 10, intervals)
    assert caught.value.code == "clip_edl_invalid"


def test_projection_preserves_canonical_source_inputs_and_actual_timestamp_labels():
    intervals = [
        {"start_us": 10_000_000, "end_us": 11_000_000},
        {"start_us": 12_000_000, "end_us": 13_000_000},
    ]
    words = [
        {
            "start_us": 10_200_000,
            "end_us": 10_600_000,
            "text": "um",
            "timestamp_source": "asr_word",
        },
        {
            "start_us": 11_200_000,
            "end_us": 11_600_000,
            "text": "removido",
            "timestamp_source": "asr_word",
        },
        {
            "start_us": 12_200_000,
            "end_us": 12_600_000,
            "text": "dois",
            "timestamp_source": "manual",
        },
    ]
    original = deepcopy((intervals, words))
    edl = edit_decision_list(10_000_000, 13_000_000, intervals)
    projected, segments, warnings = project_captions(edl, words, None)
    assert edl["output_duration_us"] == 2_000_000
    assert [(w["start_us"], w["end_us"], w["timestamp_source"]) for w in projected] == [
        (200_000, 600_000, "asr_word"),
        (1_200_000, 1_600_000, "manual"),
    ]
    assert (intervals, words) == original and segments == [] and warnings == []


def test_partial_segments_keep_segment_text_with_warning_and_no_invented_words():
    edl = edit_decision_list(
        0,
        3_000_000,
        [{"start_us": 0, "end_us": 1_000_000}, {"start_us": 2_000_000, "end_us": 3_000_000}],
    )
    words, segments, warnings = project_captions(
        edl,
        None,
        [
            {
                "start_us": 500_000,
                "end_us": 2_500_000,
                "text": "sem alinhamento",
                "timestamp_source": "segment",
            }
        ],
    )
    assert words == [] and len(segments) == 2
    assert segments[1]["start_us"] == 1_000_000 and segments[1]["end_us"] == 1_500_000
    assert all(s["timestamp_source"] == "segment" for s in segments)
    assert warnings == ["EDL_SEGMENT_PARTIAL_TEXT_UNALIGNED"]


def test_join_break_does_not_display_next_segment_text_early(tmp_path):
    result = CaptionRenderer().write(
        tmp_path / "captions",
        start_us=0,
        end_us=2_000_000,
        breaks_us=[1_000_000],
        words=[
            {
                "start_us": 600_000,
                "end_us": 1_000_000,
                "text": "antes",
                "timestamp_source": "asr_word",
            },
            {
                "start_us": 1_000_000,
                "end_us": 1_400_000,
                "text": "depois",
                "timestamp_source": "asr_word",
            },
        ],
        style="Karaoke",
    )
    srt = Path(result["paths"]["srt"]).read_text(encoding="utf-8")
    assert result["cue_count"] == 2 and result["karaoke_enabled"]
    assert "00:00:00,600 --> 00:00:01,000\nantes" in srt
    assert "00:00:01,000 --> 00:00:01,400\ndepois" in srt


@pytest.mark.parametrize(
    "breaks", [[True], [0], [2_000_000], [1_000_000, 500_000], [500_000, 500_000], "1"]
)
def test_caption_join_breaks_are_strict_bounded_numbers(tmp_path, breaks):
    with pytest.raises(MediaError) as caught:
        CaptionRenderer().write(tmp_path / "c", start_us=0, end_us=2_000_000, breaks_us=breaks)
    assert caught.value.code == "caption_invalid"
    assert not (tmp_path / "c").exists()


@pytest.mark.parametrize(
    "options",
    [
        {"volume": True},
        {"volume": 1.1},
        {"volume": float("nan")},
        {"offset_us": -1},
        {"offset_us": True},
        {"offset_us": 600_000_001},
        {"ducking": "true"},
        {"filter": "injected"},
    ],
)
def test_music_options_are_bounded_before_probe(tmp_path, options):
    with pytest.raises(MediaError) as caught:
        _music_options({"path": tmp_path / "private.wav", **options})
    assert caught.value.code == "music_options_invalid"
    assert "private" not in caught.value.message


@pytest.mark.parametrize(
    "version,option",
    [
        (b"ffmpeg version 5.1.9-0+deb12u1\n", "-filter_complex_script"),
        (b"ffmpeg version n8.0\n", "-filter_complex_script"),
        (b"ffmpeg version 9.0.2-essentials_build\n", "-/filter_complex"),
    ],
)
def test_large_graph_uses_compatible_file_option_and_caches_binary_version(
    tmp_path, version, option
):
    class Runner:
        ffmpeg_path = "ffmpeg"
        calls = 0

        def _run(self, arguments, **options):
            assert arguments == ["ffmpeg", "-hide_banner", "-version"]
            self.calls += 1
            return version

        def _remaining_timeout(self):
            return 30

    runner = Runner()
    graph = "null" + " " * 30_000
    arguments = ["ffmpeg", "-filter_complex", graph, "-map", "[v]", "output.mp4"]
    for name in ("first", "second"):
        directory = tmp_path / name
        directory.mkdir()
        result = bounded_graph_command(runner, arguments, directory)
        assert result[1] == option and result[-1] == "output.mp4"
        assert Path(result[2]).read_text(encoding="utf-8") == graph
    assert runner.calls == 1 and arguments[1] == "-filter_complex"


def test_unknown_binary_version_fails_safely_before_writing_graph(tmp_path):
    class Runner:
        ffmpeg_path = "ffmpeg"

        def _run(self, arguments, **options):
            return b"ffmpeg version N-private-path-123\n"

    with pytest.raises(MediaError) as caught:
        bounded_graph_command(Runner(), ["ffmpeg", "-filter_complex", " " * 30_000], tmp_path)
    assert caught.value.code == "clip_filter_compatibility"
    assert "private" not in caught.value.message and not (tmp_path / "render.filters").exists()
