"""Append-only edit history derived from immutable clip revisions.

Undo and redo never delete or rewrite a revision: each one publishes a new
revision that copies an earlier state and records which state it restores.
"""

from copy import deepcopy

from sqlalchemy import select, update

from backend.core.errors import DomainError
from backend.models import Clip, ClipRevision

PRIVATE_KEYS = {"__ai_edit", "__ai_music", "__history"}
# Which specialist owns a field when an automatic edit changes it.
FIELD_AGENTS = {
    "start_us": "ClipAgent", "end_us": "ClipAgent",
    "caption_style": "CaptionAgent", "font_size": "CaptionAgent", "caption_x": "CaptionAgent",
    "caption_y": "SubjectAwareLayoutAgent", "max_words": "CaptionAgent", "captions": "CaptionAgent",
    "crop_mode": "ReframeAgent", "zoom": "ReframeAgent", "crop_x": "ReframeAgent",
    "crop_y": "ReframeAgent", "volume": "AudioAgent", "music_asset_id": "MusicAgent",
    "music_volume": "MusicAgent", "music_offset_us": "MusicAgent", "music_ducking": "MusicAgent",
    "remove_silence": "PacingAgent", "silence_min_us": "PacingAgent",
    "silence_padding_us": "PacingAgent", "advanced": "ColorAgent", "editor": "CaptionAgent",
}
MAX_ENTRIES = 200


def public(document):
    return {k: v for k, v in document.items() if k not in PRIVATE_KEYS}


def summarize(value):
    if isinstance(value, list):
        return {"items": len(value)}
    if isinstance(value, dict):
        return {"keys": sorted(value)[:16]}
    return value


def action_of(row, previous):
    meta = row.document.get("__history") or {}
    if meta.get("action") in {"undo", "redo"}:
        return meta["action"]
    if row.revision == 1:
        return "initial"
    ai = row.document.get("__ai_edit")
    if ai and (previous is None or (previous.document.get("__ai_edit") or {}).get(
        "plan_artifact_id") != ai.get("plan_artifact_id")):
        return "ai_edit"
    return "manual_edit"


def stacks(rows):
    """Replay the linear undo/redo semantics over all revisions."""
    undo, redo, previous = [], [], None
    for row in rows:
        action = action_of(row, previous)
        meta = row.document.get("__history") or {}
        if action == "undo" and len(undo) >= 2 and undo[-1] == meta.get("undone"):
            redo.append(undo.pop())
        elif action == "redo" and redo and redo[-1] == meta.get("restores"):
            undo.append(redo.pop())
        elif action not in {"undo", "redo"}:
            undo.append(row.revision)
            redo.clear()
        previous = row
    return undo, redo


def diff(before, after):
    changes = []
    for key in sorted(set(public(before)) | set(public(after))):
        old, new = before.get(key), after.get(key)
        if old != new:
            changes.append({"field": key, "before": summarize(old), "after": summarize(new)})
    return changes


def revisions(session, clip):
    return session.scalars(
        select(ClipRevision).where(ClipRevision.clip_id == clip.id).order_by(ClipRevision.revision)
    ).all()


def history_document(session, clip):
    rows = revisions(session, clip)
    entries, previous = [], None
    for row in rows:
        action = action_of(row, previous)
        changes = diff(previous.document, row.document) if previous is not None else []
        ai = row.document.get("__ai_edit") or {}
        meta = row.document.get("__history") or {}
        if action == "ai_edit":
            agents = sorted({FIELD_AGENTS.get(c["field"], "DirectorAgent") for c in changes})
            reason = (f"Plano do Director: categoria {ai.get('category')}, "
                      f"intensidade {ai.get('intensity')}.")
        elif action == "undo":
            agents = ["Usuário"]
            reason = f"Desfazer: restaura o estado da revisão {meta.get('restores')}."
        elif action == "redo":
            agents = ["Usuário"]
            reason = f"Refazer: reaplica o estado da revisão {meta.get('restores')}."
        elif action == "initial":
            agents, reason = ["ClipSelector"], "Corte gerado pela seleção automática."
        else:
            agents, reason = ["Usuário"], "Edição manual."
        entries.append({
            "revision": row.revision,
            "revision_id": str(row.id),
            "action": action,
            "agents": agents,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "reason": reason,
            "changes": [
                {**c, "agent": FIELD_AGENTS.get(c["field"], "DirectorAgent")
                 if action == "ai_edit" else agents[0]}
                for c in changes
            ],
            **({"plan_artifact_id": ai["plan_artifact_id"]} if action == "ai_edit" else {}),
        })
        previous = row
    undo, redo = stacks(rows)
    return {
        "version": "edit-history-v1",
        "current_revision": clip.current_revision,
        "entries": entries[-MAX_ENTRIES:],
        "truncated": len(entries) > MAX_ENTRIES,
        "can_undo": len(undo) >= 2,
        "can_redo": bool(redo),
        "undo_restores": undo[-2] if len(undo) >= 2 else None,
        "redo_restores": redo[-1] if redo else None,
        "deletes_history": False,
    }


def step(session, clip, expected_revision, action):
    """Publish a new revision restoring an earlier state (undo) or a redone one."""
    rows = revisions(session, clip)
    undo, redo = stacks(rows)
    if action == "undo":
        if len(undo) < 2:
            raise DomainError("NOTHING_TO_UNDO", "Não há edição para desfazer.", 409)
        restores, other = undo[-2], {"undone": undo[-1]}
    else:
        if not redo:
            raise DomainError("NOTHING_TO_REDO", "Não há edição para refazer.", 409)
        restores, other = redo[-1], {}
    source = next(row for row in rows if row.revision == restores)
    result = session.execute(
        update(Clip)
        .where(Clip.id == clip.id, Clip.current_revision == expected_revision)
        .values(current_revision=expected_revision + 1)
    )
    if result.rowcount != 1:
        raise DomainError("REVISION_CONFLICT", "O clip foi alterado; recarregue antes.", 409)
    document = deepcopy(source.document)
    document.pop("__history", None)
    document["__history"] = {
        "action": action,
        "restores": restores,
        "restored_revision_id": str(source.id),
        **other,
    }
    session.add(ClipRevision(clip_id=clip.id, revision=expected_revision + 1, document=document))
    session.flush()
    clip.current_revision = expected_revision + 1
