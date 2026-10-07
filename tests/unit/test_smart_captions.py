import re

import pytest

from backend.schemas.api import RevisionDocument
from workers.captions.renderer import FONT_DIRECTORY, CaptionRenderer, smart_options
from workers.captions.smart import (
    PLAY_HEIGHT,
    SAFE_MARGIN_Y,
    SYMBOLS,
    FontMetrics,
    SmartLayout,
    keyword_index,
    line_capacity,
)
from workers.rendering.media import MediaError


def words(*texts, start=0, step=300_000, source="asr_word"):
    return [
        {"start_us": start + i * step, "end_us": start + i * step + 250_000, "text": t,
         "timestamp_source": source}
        for i, t in enumerate(texts)
    ]


def dialogues(result):
    text = open(result["paths"]["ass"], encoding="utf-8").read()
    return [line for line in text.splitlines() if line.startswith("Dialogue:")]


def render(tmp_path, items, *, style=None, smart=None, name="c", **extra):
    return CaptionRenderer().write(
        tmp_path / name, start_us=0, end_us=60_000_000, words=items,
        style=style or {"preset": "Bold"}, smart=smart, **extra,
    )


def test_legacy_path_has_no_smart_report_and_keeps_one_line_cues(tmp_path):
    result = render(tmp_path, words("um", "dois", "três"))
    assert "smart" not in result
    assert all("\\N" not in line for line in dialogues(result))


def test_font_metrics_measure_real_advances():
    font = FontMetrics(FONT_DIRECTORY / "DejaVuSans.ttf")
    assert font.width("WWWW", 60) > font.width("iiii", 60) > 0
    assert font.width("abc", 120) == pytest.approx(2 * font.width("abc", 60))


def test_long_cue_wraps_into_two_lines_inside_safe_width(tmp_path):
    items = words("infraestrutura", "computacional", "distribuída", "escalável", "moderna")
    result = render(tmp_path, items, style={"preset": "Bold", "font_size": 80, "max_words": 5},
                    smart={"max_lines": 2})
    layout = SmartLayout(result["style"], smart_options({"max_lines": 2}), FONT_DIRECTORY)
    for line in dialogues(result):
        body = re.sub(r"\{[^}]*\}", "", line.split(",,", 1)[1].split(",,", 1)[-1])
        rows = body.split("\\N")
        assert len(rows) <= 2
        assert all(layout.measure(row.split()) <= layout.capacity + 1 for row in rows)
    assert result["smart"]["line_capacity_px"] == round(line_capacity(0.5))


def test_sentence_punctuation_ends_a_cue(tmp_path):
    result = render(tmp_path, words("Primeiro.", "Depois", "vem", "isso"),
                    style={"preset": "Minimal", "max_words": 7}, smart={})
    assert result["cue_count"] == 2
    srt = open(result["paths"]["srt"], encoding="utf-8").read()
    assert "Primeiro.\n" in srt and "Depois vem isso" in srt


def test_indivisible_word_is_scaled_and_bottom_cue_stays_in_safe_area(tmp_path):
    giant = "anticonstitucionalissimamenteextraordinariamente"
    result = render(tmp_path, words(giant), style={"preset": "Bold", "font_size": 100, "y": 0.9},
                    smart={"max_lines": 2})
    line = dialogues(result)[0]
    assert "\\fs" in line
    y = int(re.search(r"\\pos\(\d+,(\d+)\)", line).group(1))
    size = int(re.search(r"\\fs(\d+)", line).group(1))
    assert y + size * 0.6 <= PLAY_HEIGHT - SAFE_MARGIN_Y
    assert result["smart"]["scaled_cues"] == 1


def test_keyword_emphasis_prefers_numbers_and_ignores_manual_timestamps():
    assert keyword_index(words("crescemos", "47%", "neste", "trimestre")) == 1
    assert keyword_index(words("crescemos", "bastante", source="manual")) is None
    assert keyword_index(words("de", "um", "para")) is None


def test_keyword_highlight_is_rendered_and_reported(tmp_path):
    result = render(tmp_path, words("vendemos", "1500", "unidades"),
                    smart={"keyword_emphasis": True})
    assert result["smart"]["keyword_highlights"][0]["text"] == "1500"
    assert any("\\1c&H003BD4FF&}1500" in line for line in dialogues(result))
    # Keyword highlights are not plan highlights: the AI render reviewer only accepts the latter.
    assert result["emphasis_applied"] == []


def test_plan_highlight_stays_in_emphasis_applied_next_to_keyword_highlights(tmp_path):
    items = words("vendemos", "1500", "unidades") + words("lucro", "subiu", "muito", start=3_000_000)
    plan = [{"start_us": 3_000_000, "end_us": 3_250_000, "text": "lucro"}]
    result = render(tmp_path, items, smart={"keyword_emphasis": True}, emphasis=plan)
    assert result["emphasis_applied"] == plan
    assert [item["text"] for item in result["smart"]["keyword_highlights"]] == ["1500"]


def test_optional_symbols_use_only_bundled_font_glyphs(tmp_path):
    font = FontMetrics(FONT_DIRECTORY / "DejaVuSans-Bold.ttf")
    assert all(ord(symbol) in font.glyphs for symbol in SYMBOLS.values())
    result = render(tmp_path, words("uma", "dica", "importante"), smart={"emoji": True})
    assert result["smart"]["symbols"] == [{"start_us": 0, "symbol": "★"}]
    assert "★" in dialogues(result)[0]
    assert "★" not in open(result["paths"]["srt"], encoding="utf-8").read()


def test_speaker_aware_captions_need_real_turns(tmp_path):
    items = words("olá", "pessoal.", "oi", "tudo", step=400_000)
    plain = render(tmp_path, items, smart={"speaker_aware": True}, name="a")
    assert "SPEAKER_TURNS_UNAVAILABLE" in plain["warnings"]
    turns = [{"start_us": 0, "end_us": 700_000, "speaker": "speaker_00"},
             {"start_us": 700_000, "end_us": 2_000_000, "speaker": "speaker_01"}]
    result = render(tmp_path, items, smart={"speaker_aware": True}, speaker_turns=turns, name="b")
    vtt = open(result["paths"]["vtt"], encoding="utf-8").read()
    assert "<v speaker_00>olá pessoal." in vtt and "<v speaker_01>oi tudo" in vtt
    assert sum("\\1c&H00FFE38F&" in line for line in dialogues(result)) >= 1
    assert result["smart"]["speaker_cues"] >= 2


def test_dynamic_position_avoids_sampled_face_near_cue(tmp_path):
    face = {"time_us": 100_000, "kind": "face", "x": 0.2, "y": 0.72, "width": 0.6, "height": 0.2}
    result = render(tmp_path, words("texto", "sobre", "o", "rosto"),
                    smart={"dynamic_position": True}, subject_regions=[face])
    y = int(re.search(r"\\pos\(\d+,(\d+)\)", dialogues(result)[0]).group(1))
    assert not 0.72 * PLAY_HEIGHT - 120 < y < 0.92 * PLAY_HEIGHT + 120
    assert result["smart"]["subject_moves"] == 1
    missing = render(tmp_path, words("sem", "rosto"), smart={"dynamic_position": True}, name="d")
    assert "SUBJECT_REGIONS_UNAVAILABLE" in missing["warnings"]


def test_karaoke_keeps_word_timing_and_line_breaks(tmp_path):
    items = words("palavras", "longas", "demais", "para", "uma", "linha", "só")
    result = render(tmp_path, items, style={"preset": "Karaoke", "font_size": 90, "max_words": 7},
                    smart={})
    lines = dialogues(result)
    assert sum(line.count("\\kf") for line in lines) == 7 and "\\N" in lines[0]
    assert result["cue_count"] == 2


@pytest.mark.parametrize("value", [{"unknown": True}, {"max_lines": 3}, {"emoji": "yes"},
                                   {"version": "other"}])
def test_smart_options_reject_unknown_controls(value):
    with pytest.raises(MediaError):
        smart_options(value)


def test_clean_style_and_editor_block_round_trip():
    base = {"expected_revision": 1, "start_us": 0, "end_us": 10_000_000}
    document = RevisionDocument.model_validate({**base, "caption_style": "Clean"})
    assert "editor" not in document.model_dump(mode="json")
    controlled = RevisionDocument.model_validate(
        {**base, "editor": {"smart_captions": {"keyword_emphasis": True}}}
    ).model_dump(mode="json")
    assert controlled["editor"]["smart_captions"]["keyword_emphasis"] is True
    with pytest.raises(ValueError):
        RevisionDocument.model_validate(
            {**base, "editor": {"locks": {"scenes": [{"start_us": 9_000_000, "end_us": 11_000_000}]}}}
        )
