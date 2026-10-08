"""Opt-in presets. The API snapshots resolved choices before queueing a job."""

from backend.schemas.category_package import CategoryPackage
from backend.schemas.editing import EditingOptions
from workers.ai_editor.profiles import editing_profile
from workers.ai_editor.templates import LABELS

VERSION = "category-packages-v1"
# style, family, ratio, crop, duration, rhythm, music recommendation
PACKAGES = {
    "podcast": ("Hormozi", "Poppins Black", "9:16", "auto", "30_60", "professional", False),
    "gameplay": ("Neon", "Poppins", "9:16", "split", "15_30", "high_energy", False),
    "educational": ("Clean", "Poppins", "4:5", "fit_blur", "30_60", "professional", False),
    "storytelling": ("Minimal", "DejaVu Sans", "9:16", "auto", "60_90", "natural", True),
    "motivational": ("Impacto", "Anton", "9:16", "auto", "30_60", "dynamic", True),
    "product": ("Caixa", "Bebas Neue", "1:1", "fit_blur", "15_30", "professional", True),
    "vlog": ("Minimal", "Poppins", "9:16", "auto", "30_60", "natural", True),
    "interview": ("Podcast", "Poppins", "9:16", "auto", "60_90", "natural", False),
    "technology": ("Clean", "Poppins", "16:9", "fit", "30_60", "professional", False),
    "tutorial": ("Clean", "Poppins", "16:9", "fit", "60_90", "natural", False),
    "news": ("Bold", "DejaVu Sans", "4:5", "fit_blur", "30_60", "professional", False),
}


def resolve_package(request, manual_options=None):
    request = CategoryPackage.model_validate(request)
    style, family, ratio, crop, duration, intensity, music = PACKAGES[request.category]
    values = {"caption_style": style, "font_family": family, "output_format": ratio,
              "crop_mode": crop, "duration_preset": duration, "intensity": intensity,
              "zoom": request.category not in {"tutorial", "news"}, "music": music}
    values.update(request.overrides.model_dump(exclude_none=True))
    profile = editing_profile(request.category, values["intensity"])
    values.setdefault("font_size", profile.font_size)
    values.setdefault("max_words", profile.max_words)
    options = EditingOptions(category=request.category, intensity=values["intensity"],
                             zoom=values["zoom"], auto_music=values["music"],
                             subject_aware_layout=True, smart_cut=True,
                             smart_captions=True, smart_zoom=values["zoom"])
    if manual_options is not None:
        # Explicit controls win; category is the identity of the selected package.
        explicit = {field:getattr(manual_options,field) for field in manual_options.model_fields_set}
        options = EditingOptions.model_validate({**options.model_dump(), **explicit, "category": request.category})
        values.update(intensity=options.intensity, zoom=options.zoom, music=options.auto_music)
    snapshot = {"version": VERSION, "category": request.category, "settings": values}
    return snapshot, options.model_dump(mode="json")


def describe_packages():
    packages = []
    for category in PACKAGES:
        snapshot, options = resolve_package({"category": category})
        packages.append({**snapshot, "label": LABELS[category], "options": options,
                         "description": f"{LABELS[category]}: composição e legendas próprias, com ajustes manuais. Música usa somente a biblioteca autorizada do projeto."})
    return {"version": VERSION, "packages": packages}
