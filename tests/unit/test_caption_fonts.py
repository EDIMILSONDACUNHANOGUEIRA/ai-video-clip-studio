import pytest

from workers.captions.renderer import (
    _FONTS,
    _POP,
    FONT_DIRECTORY,
    CaptionRenderer,
    caption_style,
    font_file,
)
from workers.captions.smart import FontMetrics
from workers.rendering.media import MediaError


def words(*texts, step=300_000):
    return [
        {"start_us": i * step, "end_us": i * step + 250_000, "text": t, "timestamp_source": "asr_word"}
        for i, t in enumerate(texts)
    ]


def ass(result):
    return open(result["paths"]["ass"], encoding="utf-8").read()


def test_every_bundled_font_matches_its_pinned_hash_and_is_measurable():
    CaptionRenderer().verify_fonts()
    for regular, bold, _ in _FONTS.values():
        for name in {regular, bold}:
            assert FontMetrics(FONT_DIRECTORY / name).width("Teste", 60) > 0


def test_unknown_or_path_like_font_family_is_rejected():
    for family in ("Arial", "../Anton-Regular.ttf", "Anton-Regular.ttf", 3):
        with pytest.raises(MediaError):
            caption_style({"preset": "Bold", "font_family": family})


@pytest.mark.parametrize(
    ("preset", "family", "bold_flag"),
    [("Hormozi", "Poppins Black", "0"), ("Neon", "Poppins", "-1"), ("Impacto", "Anton", "0"),
     ("Caixa", "Bebas Neue", "0"), ("Bold", "DejaVu Sans", "-1"), ("Minimal", "DejaVu Sans", "0")],
)
def test_ass_style_uses_preset_font_without_fake_bold(tmp_path, preset, family, bold_flag):
    result = CaptionRenderer().write(
        tmp_path / preset, start_us=0, end_us=10_000_000, words=words("um", "dois"),
        style={"preset": preset},
    )
    style_line = next(line for line in ass(result).splitlines() if line.startswith("Style: Default,"))
    fields = style_line.split(",")
    assert fields[1] == family and fields[7] == bold_flag


def test_smart_layout_measures_with_the_rendered_font_and_keeps_pop(tmp_path):
    assert font_file(caption_style("Impacto")) == "Anton-Regular.ttf"
    result = CaptionRenderer().write(
        tmp_path / "smart", start_us=0, end_us=10_000_000, words=words("um", "dois", "tres"),
        style={"preset": "Impacto"}, smart={"punctuation_breaks": True},
    )
    assert any(_POP in line for line in ass(result).splitlines() if line.startswith("Dialogue:"))
