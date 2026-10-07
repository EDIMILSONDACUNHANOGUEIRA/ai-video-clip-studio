"""Friendly storage categories shared by the storage panel and deletion previews."""

import re

LABELS = {
    "videos": "Vídeos originais",
    "clips": "Cortes exportados",
    "previews": "Prévias",
    "renders": "Renderizações intermediárias",
    "thumbnails": "Miniaturas",
    "assets": "Recursos e marca",
    "music": "Músicas",
    "analysis": "Análises e relatórios",
    "temporaries": "Temporários",
    "caches": "Caches",
    "other": "Outros",
}
ORDER = tuple(LABELS)
# Workers emit lowercase kinds; the registry stores them uppercased. Match both.
_PATTERNS = tuple(
    (re.compile(pattern, re.IGNORECASE), name)
    for pattern, name in (
        (r"clip_\d+(_branded)?|captions_\d+_[a-z0-9]+", "clips"),
        (r"preview_\d+", "previews"),
        (r"(quality|thumbnail|visual)_report_\d+", "analysis"),
        (r"thumbnail_.+", "thumbnails"),
        (r"(BRAND_ASSET_|LOCAL_SOURCE_)[a-f0-9]+|EXTERNAL_ASSET|sound", "assets"),
        (r"transcript|analysis|ai_edit_plan|ASSET_RESULT", "analysis"),
        (r"proxy|audio|enhanced_voice_\d+|(sam2_mask|sam2_overlay|realesrgan|rife)_\d+", "renders"),
    )
)


def category(kind: str, mime_type: str | None = None) -> str:
    """Category of a deletion-manifest kind or a registered artifact kind."""
    if kind == "source":
        return "videos"
    if kind == "music":
        return "music"
    if kind == "temporary":
        return "temporaries"
    if kind == "semantic_cache":
        return "caches"
    for pattern, name in _PATTERNS:
        if pattern.fullmatch(kind):
            return name
    if mime_type:
        if mime_type == "application/json":
            return "analysis"
        if mime_type.startswith("video/"):
            return "renders"
        if mime_type.startswith("image/"):
            return "thumbnails"
    return "other"


def summarize(totals: dict) -> list[dict]:
    """Ordered ``[{id, label, bytes}]`` rows without empty categories."""
    return [
        {"id": name, "label": LABELS[name], "bytes": totals[name]}
        for name in ORDER
        if totals.get(name)
    ]
