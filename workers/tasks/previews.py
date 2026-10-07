"""Low-resolution preview artifacts and their comparable edit summary."""

from __future__ import annotations

from workers.ai_editor.quality_gate import quality_gate


def edit_summary(result: dict, ai_report: dict | None, document: dict) -> dict:
    """Counts a viewer can compare between versions; no media or private paths."""
    edl = result.get("edit_decision_list") or {}
    compilation = (ai_report or {}).get("compilation") or {}
    effects = (compilation.get("effects") or {}).get("items", [])
    advanced = document.get("advanced") or {}
    editor = document.get("editor") or {}
    return {
        "output_duration_us": result.get("output_duration_us"),
        "cuts": max(0, len(edl.get("intervals", [])) - 1),
        "zooms": sum(e["type"] == "zoom" for e in effects),
        "caption_emphasis": sum(e["type"] == "caption_emphasis" for e in effects),
        "transitions": sum(e["type"] == "transition" for e in effects),
        "sound_effects": len(compilation.get("sounds", [])),
        "broll": len(compilation.get("visuals", [])),
        "creative_effects": len((compilation.get("creative_effects") or {}).get("items", [])),
        "captions": {
            "cues": (result.get("captions") or {}).get("cue_count", 0),
            "style": document.get("caption_style"),
            "smart": editor.get("smart_captions") is not None,
        },
        "music": {
            "selected": bool(document.get("music_asset_id")),
            "offset_us": document.get("music_offset_us", 0),
        },
        "color": (advanced.get("color") or {}).get("preset"),
    }


def preview_item(result, target, configuration, document, ai_report, plan_id, *, artifact_id, index):
    preview = configuration["preview"]
    review = ((ai_report or {}).get("workflow") or {}).get("render_review")
    return {
        "kind": f"preview_{index + 1}",
        "path": result["path"],
        "mime_type": "video/mp4",
        "id": artifact_id,
        "metadata": {
            "version": "low-res-preview-v1",
            "clip_id": target["clip_id"],
            "base_revision_id": configuration["revision_id"],
            "preview": result.get("preview"),
            "label": preview.get("label"),
            "variant": preview.get("variant"),
            "scene_edit": configuration.get("scene_edit"),
            "ai_options": (ai_report or {}).get("options"),
            "plan_artifact_id": plan_id,
            "summary": edit_summary(result, ai_report, document),
            "review": review,
            "quality_gate": quality_gate(result, document, ai_report, None),
            "output_duration_us": result.get("output_duration_us"),
            "warnings": sorted(set(result.get("warnings", []))),
            "publishes_revision": False,
        },
    }
