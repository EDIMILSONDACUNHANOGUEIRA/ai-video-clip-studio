"""Original, conservative category presets. Preferences are not applied effects."""

from types import MappingProxyType

from backend.schemas.editing import Category, EditingProfile, Intensity

# pace, captions, font, words, zoom spacing, zoom cap, preserve pauses, music,
# transition, B-roll preference, SFX preference. Immutable values, versioned below.
PRESETS = MappingProxyType(
    {
        "podcast": (
            "moderate",
            "Podcast",
            72,
            5,
            12,
            1.12,
            False,
            0.04,
            "discreet",
            "occasional",
            "rare",
        ),
        "gameplay": ("fast", "Dynamic", 64, 4, 5, 1.20, False, 0.10, "quick", "rare", "frequent"),
        "educational": (
            "moderate",
            "Bold",
            64,
            5,
            10,
            1.12,
            False,
            0.07,
            "discreet",
            "contextual",
            "rare",
        ),
        "storytelling": (
            "narrative",
            "Minimal",
            60,
            6,
            12,
            1.12,
            True,
            0.08,
            "smooth",
            "contextual",
            "rare",
        ),
        "motivational": (
            "progressive",
            "Dynamic",
            72,
            4,
            8,
            1.18,
            False,
            0.12,
            "quick",
            "contextual",
            "moderate",
        ),
        "vlog": ("natural", "Minimal", 52, 6, 12, 1.10, False, 0.08, "light", "contextual", "rare"),
        "interview": (
            "moderate",
            "Podcast",
            72,
            5,
            12,
            1.12,
            False,
            0.04,
            "discreet",
            "occasional",
            "rare",
        ),
        "technology": (
            "moderate",
            "Bold",
            64,
            5,
            10,
            1.12,
            False,
            0.07,
            "discreet",
            "contextual",
            "rare",
        ),
        "news": ("moderate", "Bold", 64, 6, 15, 1.10, True, 0.04, "discreet", "contextual", "rare"),
        "tutorial": (
            "moderate",
            "Bold",
            64,
            5,
            12,
            1.10,
            True,
            0.07,
            "discreet",
            "contextual",
            "rare",
        ),
        "unknown": ("natural", "Minimal", 60, 6, 20, 1.08, True, 0.04, "discreet", "rare", "rare"),
        "product": (
            "moderate",
            "Bold",
            64,
            5,
            12,
            1.10,
            True,
            0.06,
            "discreet",
            "contextual",
            "rare",
        ),
    }
)


def editing_profile(category: Category, intensity: Intensity) -> EditingProfile:
    values = PRESETS[category]
    pace, caption, font, words, spacing, scale, preserve, music, transition, broll, sfx = values
    effective = (
        "professional"
        if intensity == "high_energy" and category not in {"gameplay", "vlog", "motivational"}
        else intensity
    )
    factor, amplitude = {
        "soft": (1.5, 0.65),
        "natural": (1.8, 0.5),
        "professional": (1.2, 0.85),
        "dynamic": (1.0, 1.0),
        "high": (0.75, 1.15),
        "high_energy": (0.75, 1.15),
    }[effective]
    if intensity in {"soft", "natural"}:
        sfx = "rare"
        broll = "rare" if broll == "rare" else "occasional"
    return EditingProfile(
        category=category,
        intensity=intensity,
        pace=pace,
        caption_style=caption,
        font_size=font,
        max_words=words,
        zoom_interval_us=int(spacing * factor * 1_000_000),
        max_zoom_scale=round(min(1.25, 1 + (scale - 1) * amplitude), 3),
        preserve_pauses=preserve,
        min_pause_us=1_000_000 if intensity in {"soft", "natural"} else 700_000,
        padding_us=200_000 if intensity in {"soft", "natural"} else 150_000,
        music_volume=music,
        transition=transition,
        broll_frequency=broll,
        sfx_frequency=sfx,
    )
