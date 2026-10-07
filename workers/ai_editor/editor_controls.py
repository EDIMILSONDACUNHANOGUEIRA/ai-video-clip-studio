"""Locks and per-category caption settings for automatic edits.

A locked element keeps its previous revision value and every automatic
decision that would change it is disabled with an explicit report code.
"""

from __future__ import annotations

from backend.schemas.editor_controls import EditorControls, EditorLocks

LOCKED_FIELDS = {
    "captions": ("caption_style", "font_size", "caption_x", "caption_y", "max_words", "captions"),
    "crop": ("crop_mode", "zoom", "crop_x", "crop_y"),
    "audio": (
        "volume", "music_asset_id", "music_volume", "music_offset_us", "music_ducking",
        "remove_silence", "silence_min_us", "silence_padding_us", "__ai_music",
    ),
}
LOCKED_ACTIONS = {
    "captions": {"caption_emphasis"},
    "crop": {"zoom"},
    "audio": {"sound_effect", "pause_removal"},
    "broll": {"visual_asset"},
}
# Categories where a highlighted keyword helps comprehension; calm formats stay clean.
KEYWORD_CATEGORIES = frozenset(
    {"educational", "technology", "tutorial", "product", "gameplay", "motivational", "vlog"}
)


def editor_locks(document: dict) -> EditorLocks | None:
    value = (document.get("editor") or {}).get("locks")
    return EditorLocks.model_validate(value) if value is not None else None


def locked_decisions(plan, locks: EditorLocks | None) -> tuple[list[int], list[dict]]:
    if locks is None or not locks.any():
        return [], []
    disabled, report = [], []
    blocked = set().union(*(LOCKED_ACTIONS[k] for k in LOCKED_ACTIONS if getattr(locks, k)))
    for index, decision in enumerate(plan.timeline):
        kind = decision.action.type
        if kind in blocked:
            reason = next(k for k in LOCKED_ACTIONS if getattr(locks, k) and kind in LOCKED_ACTIONS[k])
            disabled.append(index)
            report.append({"decision": index, "type": kind, "code": f"{reason.upper()}_LOCKED"})
        elif kind != "caption" and any(
            decision.start_us < scene.end_us and decision.end_us > scene.start_us
            for scene in locks.scenes
        ):
            disabled.append(index)
            report.append({"decision": index, "type": kind, "code": "SCENE_LOCKED"})
    return disabled, report


def restore_locked_fields(document: dict, original: dict, locks: EditorLocks | None) -> list[str]:
    """Return the locked groups whose values were restored."""
    if locks is None:
        return []
    restored = []
    for group, fields in LOCKED_FIELDS.items():
        if not getattr(locks, group):
            continue
        for field in fields:
            if field in original:
                document[field] = original[field]
            else:
                document.pop(field, None)
        restored.append(group)
    if locks.captions:
        before = (original.get("editor") or {}).get("smart_captions")
        editor = dict(document.get("editor") or {})
        if before is None:
            editor.pop("smart_captions", None)
        else:
            editor["smart_captions"] = before
        document["editor"] = editor
    return restored


def boundary_locked(locks: EditorLocks | None, old: int, new: int) -> bool:
    if locks is None:
        return False
    low, high = min(old, new), max(old, new)
    return any(scene.start_us <= high and scene.end_us >= low for scene in locks.scenes)


def smart_caption_settings(category: str, *, subject_layout: bool, speakers: bool) -> dict:
    return {
        "version": "smart-captions-v1",
        "max_lines": 2,
        "punctuation_breaks": True,
        "keyword_emphasis": category in KEYWORD_CATEGORIES,
        "emoji": False,
        "speaker_aware": speakers,
        "dynamic_position": subject_layout,
    }


def with_editor(document: dict, **values) -> dict:
    editor = {**(document.get("editor") or {}), **values}
    return EditorControls.model_validate(editor).model_dump(mode="json", exclude_none=True)
