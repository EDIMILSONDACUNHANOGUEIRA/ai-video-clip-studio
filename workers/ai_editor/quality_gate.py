"""Final PASS/WARNING/FAIL gate over a rendered revision.

Technical failures (already raised by the reviewer/quality agents) are the
only blocking result. Editorial and cosmetic findings are warnings that are
reported for review, never a reason to withhold the export.
"""

from __future__ import annotations

from backend.schemas.output import output_size

VERSION = "quality-gate-v1"
CUT_WARNINGS = {
    "EDL_WORD_BOUNDARY_CLIPPED", "START_INSIDE_TRANSCRIBED_SEGMENT",
    "END_INSIDE_TRANSCRIBED_SEGMENT",
}


def _per_minute(count, duration_us):
    return count * 60_000_000 / max(duration_us, 1)


def quality_gate(result: dict, document: dict, ai_report: dict | None, professional: dict | None):
    checks = []

    def add(code, status, message):
        checks.append({"code": code, "status": status, "message": message})

    duration = result.get("output_duration_us") or 1
    metadata = result.get("metadata") or {}
    canvas = output_size(document.get("output_format"))
    expected = (result.get("preview") or {"width": canvas[0], "height": canvas[1]})
    add("RESOLUTION", "PASS" if (metadata.get("width"), metadata.get("height")) ==
        (expected["width"], expected["height"]) else "FAIL", "Dimensões configuradas para a exportação.")
    add("DURATION", "PASS" if abs((metadata.get("duration_us") or 0) - duration) <= 70_000
        else "FAIL", "Duração codificada igual à timeline.")
    compilation = (ai_report or {}).get("compilation") or {}
    effects = (compilation.get("effects") or {}).get("items", [])
    sounds = len(compilation.get("sounds", []))
    transitions = sum(e["type"] == "transition" for e in effects)
    zooms = sum(e["type"] == "zoom" for e in effects)
    if sounds:
        add("SFX_DENSITY", "WARNING" if _per_minute(sounds, duration) > 6 else "PASS",
            "Efeitos sonoros por minuto.")
    if transitions:
        add("TRANSITION_DENSITY", "WARNING" if transitions * 10_000_000 / duration > 1 else "PASS",
            "Mais de uma transição a cada 10 s tende a cansar.")
    if zooms:
        add("ZOOM_DENSITY", "WARNING" if _per_minute(zooms, duration) > 6 else "PASS",
            "Zooms por minuto.")
    if document.get("music_asset_id"):
        loud = document.get("music_volume", 0.15) > 0.35
        unducked = not document.get("music_ducking", True)
        add("MUSIC_LEVEL", "WARNING" if loud or unducked else "PASS",
            "Música alta ou sem ducking pode encobrir a voz.")
    visuals = compilation.get("visuals", [])
    if visuals:
        semantic = ((ai_report or {}).get("understanding") or {}).get("semantic_catalog")
        add("BROLL_RELEVANCE", "PASS" if semantic else "WARNING",
            "Relevância do B-roll medida semanticamente." if semantic
            else "Relevância do B-roll não foi medida; revise o conteúdo visual.")
    layout = compilation.get("subject_layout") or {}
    if layout.get("reason") == "no_safe_position":
        add("CAPTION_OVER_SUBJECT", "WARNING", "Nenhuma posição livre de rosto foi encontrada.")
    smart = (result.get("captions") or {}).get("smart") or {}
    if smart.get("scaled_cues"):
        add("CAPTION_FIT", "WARNING", "Alguma palavra precisou de fonte menor para caber na tela.")
    warnings = set(result.get("warnings", []))
    if warnings & CUT_WARNINGS:
        add("CUT_INSIDE_SPEECH", "WARNING", "Um limite do corte toca uma fala; use o SmartCut.")
    review = ((ai_report or {}).get("workflow") or {}).get("render_review")
    if ai_report is not None:
        add("RENDER_REVIEW", "PASS" if review else "WARNING", "Revisão técnica do Reviewer.")
    if professional:
        status = professional.get("status")
        add("PROFESSIONAL_QUALITY", status if status in {"PASS", "WARNING", "FAIL"} else "WARNING",
            "Relatório técnico da exportação.")
    status = ("FAIL" if any(c["status"] == "FAIL" for c in checks)
              else "WARNING" if any(c["status"] == "WARNING" for c in checks) else "PASS")
    return {
        "version": VERSION,
        "status": status,
        "blocks_export": status == "FAIL",
        "checks": checks,
        "cosmetic_warnings_block": False,
    }
