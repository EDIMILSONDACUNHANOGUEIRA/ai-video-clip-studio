import pytest

from workers.captions.renderer import _POP, caption_style
from workers.rendering.media import MediaError


@pytest.mark.parametrize("preset", ["Hormozi", "Neon", "Impacto", "Caixa"])
def test_new_presets_resolve_to_bounded_styles_with_pop(preset):
    style = caption_style(preset)
    assert style["preset"] == preset and style["pop"] is True
    assert style["font_family"] == "DejaVu Sans"  # Only the hash-pinned font is accepted.


def test_karaoke_is_a_style_flag_not_only_one_preset_name():
    assert caption_style("Karaoke")["karaoke"] is True
    assert caption_style("Hormozi")["karaoke"] is True
    assert caption_style("Bold")["karaoke"] is False
    assert caption_style({"preset": "Bold", "karaoke": True})["karaoke"] is True


def test_style_flags_must_be_booleans_and_pop_markup_is_module_owned():
    with pytest.raises(MediaError):
        caption_style({"preset": "Bold", "pop": "yes"})
    with pytest.raises(MediaError):
        caption_style({"preset": "Bold", "animation": _POP})
    assert _POP.startswith("{\\fscx") and "\\t(" in _POP
