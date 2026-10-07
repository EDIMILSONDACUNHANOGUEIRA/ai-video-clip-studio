"use client";
import { memo, useEffect, useState } from "react";
import { api } from "@/lib/api";
import { normalizeClip } from "@/lib/revisions";
import type { Clip, EditHistory, HistoryEntry } from "@/lib/types";

type Props = {clip: Clip; latestRevision: number; blocked: string | null; onRestored: (clip: Clip) => void};
const actionLabels: Record<HistoryEntry["action"], string> = {initial: "Corte inicial", manual_edit: "Edição manual", ai_edit: "Edição com IA", undo: "Desfazer", redo: "Refazer"};

/** Append-only history: undo/redo publish a new revision that restores an earlier state. */
export const HistoryPanel = memo(function HistoryPanel({clip, latestRevision, blocked, onRestored}: Props) {
  const [open, setOpen] = useState(false), [history, setHistory] = useState<EditHistory | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController(); setError("");
    void api<EditHistory>(`/v1/clips/${clip.id}/history`, {signal: controller.signal})
      .then(value => {if (!controller.signal.aborted) setHistory(value);})
      .catch(cause => {if (!controller.signal.aborted) setError((cause as Error).message);});
    return () => controller.abort();
  }, [open, clip.id, latestRevision]);
  async function move(action: "undo" | "redo") {
    setBusy(true); setError("");
    try {
      const result = await api<Clip>(`/v1/clips/${clip.id}/${action}`, {method: "POST", body: JSON.stringify({expected_revision: latestRevision})});
      onRestored(normalizeClip(result));
    } catch (cause) {setError((cause as Error).message);} finally {setBusy(false);}
  }
  const current = history?.current_revision === latestRevision ? history : null;
  return <section className="ai-panel" aria-label="Histórico de edição">
    <button type="button" className="button subtle" aria-expanded={open} onClick={() => setOpen(previous => !previous)}>{open ? "Recolher histórico" : "Histórico de edição"}</button>
    {open && <div>
      <p className="muted micro">Nada é apagado: desfazer e refazer criam uma nova revisão que restaura um estado anterior.</p>
      {blocked && <p className="notice micro" role="status">{blocked}</p>}
      <div className="caption-tools">
        <button type="button" className="button secondary small" disabled={busy || !!blocked || !current?.can_undo} onClick={() => void move("undo")}>{current?.undo_restores ? `Desfazer · volta à v${current.undo_restores}` : "Desfazer"}</button>
        <button type="button" className="button secondary small" disabled={busy || !!blocked || !current?.can_redo} onClick={() => void move("redo")}>{current?.redo_restores ? `Refazer · reaplica a v${current.redo_restores}` : "Refazer"}</button>
      </div>
      {error && <p role="alert" className="notice error">{error}</p>}
      {history && <ol className="history-list" aria-label="Revisões">{[...history.entries].reverse().slice(0, 12).map(entry => <li key={entry.revision_id}>
        <strong>v{entry.revision} · {actionLabels[entry.action] ?? entry.action}</strong> <span className="muted micro">{entry.agents.join(", ")}{entry.created_at ? ` · ${new Date(entry.created_at).toLocaleString("pt-BR")}` : ""}</span>
        <p className="micro">{entry.reason}</p>
        {entry.changes.length > 0 && <p className="muted micro">Alterado: {entry.changes.slice(0, 8).map(change => `${change.field} (${change.agent})`).join(", ")}{entry.changes.length > 8 ? "…" : ""}</p>}
      </li>)}</ol>}
      {history?.truncated && <p className="muted micro">Mostrando as revisões mais recentes; as anteriores continuam preservadas.</p>}
    </div>}
  </section>;
});
