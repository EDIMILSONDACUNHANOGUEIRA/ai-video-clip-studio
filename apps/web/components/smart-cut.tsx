"use client";
import { memo, useState } from "react";
import { api, seconds } from "@/lib/api";
import type { SmartCutPlan } from "@/lib/types";

type Props = {clipId: string; startUs: number; endUs: number; disabled: boolean; onApply: (startUs: number, endUs: number) => void};
const reasonLabels: Record<string, string> = {sentence_end: "fim de frase", clause_end: "fim de oração", pause_or_breath: "respiração/pausa", scene_boundary: "mudança de cena", tight_gap_midpoint: "pausa curta", no_gap_within_shift: "sem pausa próxima"};
const warningLabels: Record<string, string> = {
  PARTIAL_WORD_ALIGNMENT_SEGMENTS_PROTECTED: "Parte da fala não tem tempo por palavra; esses trechos foram protegidos.",
  NO_SPEECH_EVIDENCE_BOUNDARIES_PRESERVED: "Sem fala detectada perto dos limites; o trecho foi mantido.",
  ADJUSTED_DURATION_OUT_OF_BOUNDS_PRESERVED: "O ajuste sairia dos limites de duração; o trecho foi mantido.",
  BOUNDARY_INSIDE_WORD_NO_GAP_NEARBY: "Um limite segue dentro de uma palavra porque não há pausa próxima.",
};

/** Suggestion only: the user decides whether the new boundaries go into the next revision. */
export const SmartCut = memo(function SmartCut({clipId, startUs, endUs, disabled, onApply}: Props) {
  const [plan, setPlan] = useState<SmartCutPlan | null>(null), [busy, setBusy] = useState(false), [error, setError] = useState("");
  async function suggest() {
    setBusy(true); setError(""); setPlan(null);
    try {setPlan(await api<SmartCutPlan>(`/v1/clips/${clipId}/smart-cut`, {method: "POST", body: JSON.stringify({start_us: startUs, end_us: endUs})}));}
    catch (cause) {setError((cause as Error).message);} finally {setBusy(false);}
  }
  const stale = plan && (plan.requested.start_us !== startUs || plan.requested.end_us !== endUs);
  const reasons = (items: string[]) => items.map(item => reasonLabels[item] ?? item).join(", ") || "sem ajuste";
  return <div className="smart-cut">
    <button type="button" className="button subtle" disabled={disabled || busy} onClick={() => void suggest()}>{busy ? "Analisando falas…" : "Sugerir limites sem cortar palavras"}</button>
    {error && <p role="alert" className="notice error">{error}</p>}
    {plan && !stale && <div role="status">
      {plan.changed
        ? <p className="micro">Sugestão: {seconds(plan.start_us)}–{seconds(plan.end_us)} s (início {reasons(plan.start_reasons)}; fim {reasons(plan.end_reasons)}).</p>
        : <p className="micro">Os limites atuais já são seguros ou não há alternativa melhor por perto.</p>}
      {plan.issues_before.length > 0 && <p className="micro muted">Antes: {plan.issues_before.includes("START_INSIDE_WORD") ? "início " : ""}{plan.issues_before.includes("END_INSIDE_WORD") ? "fim " : ""}dentro de uma palavra.</p>}
      {plan.warnings.map(code => <p key={code} className="notice micro">{warningLabels[code] ?? code}</p>)}
      {plan.changed && <button type="button" className="button secondary small" disabled={disabled} onClick={() => {onApply(plan.start_us, plan.end_us); setPlan(null);}}>Usar sugestão</button>}
    </div>}
  </div>;
});
