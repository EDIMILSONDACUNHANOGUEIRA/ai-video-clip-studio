from pathlib import Path

import pytest

from workers.captions import CaptionRenderer, caption_style
from workers.captions.renderer import ass_text
from workers.rendering.media import MediaError


@pytest.mark.parametrize("preset", ["Minimal", "Bold", "Podcast", "Dynamic", "Karaoke"])
def test_presets_are_bounded_and_use_only_incorporated_fonts(preset):
    value = caption_style(preset)
    assert 28 <= value["font_size"] <= 100
    assert 1 <= value["max_words"] <= 12
    assert value["font_family"] == "DejaVu Sans"


@pytest.mark.parametrize(
    "options",
    [
        {"font_size": 101},
        {"font_size": True},
        {"x": float("nan")},
        {"y": -1},
        {"max_words": 0},
        {"shadow": 7},
        {"outline": -1},
        {"background": "yes"},
        {"primary_color": "&H00FFFF"},
        {"font_family": "../../../private.ttf"},
        {"filter": "movie=https://example.test/a.mp4"},
        {"preset": "Unknown"},
    ],
)
def test_caption_controls_reject_arbitrary_values(options):
    with pytest.raises(MediaError, match="inválidos"):
        caption_style(options)


def test_ass_text_cannot_inject_override_drawing_newline_or_markup():
    text = ass_text(r"{\p1}m 0 0 l 100 100{\p0}\N<b>olá</b>" + "\n--> payload")
    assert "{" not in text and "}" not in text and "\\" not in text
    assert "<b>" not in text and "\n" not in text and "-->" not in text
    assert "olá" in text


def test_word_cues_project_source_to_output_and_srt_vtt_agree(tmp_path):
    result = CaptionRenderer().write(
        tmp_path / "captions",
        start_us=2_000_000,
        end_us=4_000_000,
        words=[
            {
                "start_us": 1_800_000,
                "end_us": 2_300_000,
                "text": "primeira",
                "timestamp_source": "asr_word",
            },
            {
                "start_us": 2_400_000,
                "end_us": 2_700_000,
                "text": "segunda",
                "timestamp_source": "asr_word",
            },
            {
                "start_us": 3_800_000,
                "end_us": 4_200_000,
                "text": "última",
                "timestamp_source": "asr_word",
            },
        ],
        style={"preset": "Bold", "max_words": 2},
    )
    srt = Path(result["paths"]["srt"]).read_text(encoding="utf-8")
    vtt = Path(result["paths"]["vtt"]).read_text(encoding="utf-8")
    assert "00:00:00,000 --> 00:00:00,700" in srt
    assert "00:00:01,800 --> 00:00:02,000" in srt
    assert "00:00:00.000 --> 00:00:00.700" in vtt
    assert result["cue_count"] == 2
    assert result["timeline"]["source_start_us"] == 2_000_000


def test_karaoke_uses_only_actual_word_times_and_includes_real_pauses(tmp_path):
    words = [
        {"start_us": 1_000_000, "end_us": 1_300_000, "text": "um", "timestamp_source": "asr_word"},
        {"start_us": 1_400_000, "end_us": 1_700_000, "text": "dois", "timestamp_source": "aligned"},
    ]
    result = CaptionRenderer().write(
        tmp_path / "captions", start_us=1_000_000, end_us=2_000_000, words=words, style="Karaoke"
    )
    text = Path(result["paths"]["ass"]).read_text(encoding="utf-8")
    assert result["karaoke_enabled"]
    assert r"{\kf30}um" in text and r"{\k10}" in text and r"{\kf30}dois" in text


@pytest.mark.parametrize("timestamp_source", ["estimated", "manual"])
def test_estimated_words_disable_karaoke_without_inventing_alignment(tmp_path, timestamp_source):
    result = CaptionRenderer().write(
        tmp_path / "captions",
        start_us=0,
        end_us=2_000_000,
        words=[
            {
                "start_us": 0,
                "end_us": 500_000,
                "text": "estimado",
                "timestamp_source": timestamp_source,
            }
        ],
        style="Karaoke",
    )
    assert not result["karaoke_enabled"]
    assert result["warnings"] == ["KARAOKE_REQUIRES_ACTUAL_WORD_TIMESTAMPS"]
    assert "\\kf" not in Path(result["paths"]["ass"]).read_text(encoding="utf-8")


def test_segment_only_caption_retains_segment_interval_and_line_limit(tmp_path):
    result = CaptionRenderer().write(
        tmp_path / "captions",
        start_us=0,
        end_us=3_000_000,
        segments=[{"start_us": 500_000, "end_us": 2_500_000, "text": "um dois três quatro cinco"}],
        style={"max_words": 2},
    )
    assert result["cue_count"] == 1
    text = Path(result["paths"]["ass"]).read_text(encoding="utf-8")
    assert "0:00:00.50,0:00:02.50" in text
    assert r"um dois\Ntrês quatro\Ncinco" in text


def test_caption_output_and_font_checksum_never_silently_overwrite(tmp_path):
    target = tmp_path / "existing"
    target.mkdir()
    with pytest.raises(MediaError) as caught:
        CaptionRenderer().write(target, start_us=0, end_us=1_000_000)
    assert caught.value.code == "caption_output_exists"
    renderer = CaptionRenderer()
    renderer.font_directory = tmp_path
    for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"):
        (tmp_path / name).write_bytes(b"unapproved")
    with pytest.raises(MediaError) as caught:
        renderer.verify_fonts()
    assert caught.value.code == "caption_font_invalid"


@pytest.mark.parametrize(
    "items",
    [
        [{"start_us": 10, "end_us": 5, "text": "x"}],
        [{"start_us": 0, "end_us": float("inf"), "text": "x"}],
        [{"start_us": 0, "end_us": 5, "text": "x"}, {"start_us": -1, "end_us": 4, "text": "y"}],
    ],
)
def test_bad_caption_times_fail_before_creating_outputs(tmp_path, items):
    with pytest.raises(MediaError):
        CaptionRenderer().write(tmp_path / "captions", start_us=0, end_us=1_000_000, words=items)
    assert not (tmp_path / "captions").exists()


def test_partial_word_timestamps_preserve_unaligned_segments(tmp_path):
    result = CaptionRenderer().write(
        tmp_path / "partial",
        start_us=0,
        end_us=3_000_000,
        words=[
            {
                "start_us": 100_000,
                "end_us": 400_000,
                "text": "alinhado",
                "timestamp_source": "asr_word",
            }
        ],
        segments=[
            {"start_us": 100_000, "end_us": 400_000, "text": "alinhado"},
            {"start_us": 1_000_000, "end_us": 2_000_000, "text": "sem palavras temporizadas"},
        ],
        style="Karaoke",
    )
    text = Path(result["paths"]["ass"]).read_text(encoding="utf-8")
    assert "sem palavras temporizadas" in text and r"{\kf30}alinhado" in text
    assert "PARTIAL_WORD_TIMESTAMPS_SEGMENT_FALLBACK" in result["warnings"]
    assert "0:00:01.00,0:00:02.00" in text
    assert result["cue_count"] == 2


def test_karaoke_absolute_centiseconds_do_not_accumulate_rounding_drift(tmp_path):
    words = [
        {
            "start_us": index * 257_000,
            "end_us": (index + 1) * 257_000,
            "text": str(index),
            "timestamp_source": "asr_word",
        }
        for index in range(10)
    ]
    result = CaptionRenderer().write(
        tmp_path / "ticks",
        start_us=0,
        end_us=3_000_000,
        words=words,
        style={"preset": "Karaoke", "max_words": 12},
    )
    import re

    text = Path(result["paths"]["ass"]).read_text(encoding="utf-8")
    durations = [int(value) for value in re.findall(r"\\kf(\d+)", text)]
    assert sum(durations) == 257
