"""Professional editing templates: one documented style per category.

Each template is the existing category profile (pacing, zoom, captions,
transitions, music, SFX, B-roll) plus color and smart-feature policies.
Nothing here is applied unless the corresponding option is enabled.
"""

from workers.ai_editor.beat_sync import BEAT_SYNC_CATEGORIES
from workers.ai_editor.editor_controls import KEYWORD_CATEGORIES
from workers.ai_editor.profiles import PRESETS, editing_profile

VERSION = "editing-templates-v1"
# Screen-captured gameplay and unknown material are not graded automatically.
TEMPLATE_COLORS = {
    "podcast": "podcast",
    "interview": "podcast",
    "vlog": "vlog",
    "product": "product",
    "technology": "clean",
    "educational": "clean",
    "tutorial": "clean",
    "storytelling": "cinematic_soft",
    "motivational": "cinematic_soft",
    "news": "natural",
    "gameplay": None,
    "unknown": None,
}
LABELS = {
    "podcast": "Podcast", "gameplay": "Gameplay", "educational": "Educacional",
    "storytelling": "Storytelling", "motivational": "Motivacional", "product": "Produto",
    "vlog": "Vlog", "interview": "Entrevista", "technology": "Tecnologia",
    "tutorial": "Tutorial", "news": "Notícias",
}


def template_color(category: str) -> dict | None:
    preset = TEMPLATE_COLORS.get(category)
    if preset is None:
        return None
    return {
        "version": "studio-color-v1", "input_space": "rec709_display",
        "output_space": "rec709_display", "preset": preset,
        "exposure_stops": 0.0, "saturation": 1.0,
    }


def describe_templates(intensity: str = "professional") -> dict:
    templates = []
    for category in PRESETS:
        if category == "unknown":
            continue
        profile = editing_profile(category, intensity)
        templates.append({
            "category": category,
            "label": LABELS[category],
            "pacing": profile.pace,
            "preserve_pauses": profile.preserve_pauses,
            "zoom": {"min_interval_s": profile.zoom_interval_us / 1e6,
                     "max_scale": profile.max_zoom_scale},
            "captions": {"style": profile.caption_style, "font_size": profile.font_size,
                         "max_words": profile.max_words,
                         "keyword_emphasis": category in KEYWORD_CATEGORIES},
            "transitions": profile.transition,
            "music": {"volume": profile.music_volume, "ducking": True,
                      "beat_sync_eligible": category in BEAT_SYNC_CATEGORIES},
            "sfx": profile.sfx_frequency,
            "broll": profile.broll_frequency,
            "color": TEMPLATE_COLORS[category],
        })
    return {"version": VERSION, "intensity": intensity, "templates": templates}
