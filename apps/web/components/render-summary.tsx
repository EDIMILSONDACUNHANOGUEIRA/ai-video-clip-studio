import type { Artifact } from "@/lib/types";
import { seconds } from "@/lib/api";
export function RenderSummary({artifact}: {artifact: Artifact | undefined}) {
  const metadata = artifact?.metadata;
  if (!metadata) return null;
  const duration = metadata.duration_us;
  const decision = Array.isArray(metadata.edit_decision_list) ? null : metadata.edit_decision_list;
  const validTime = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
  const sourceStart = decision?.source_start_us; const sourceEnd = decision?.source_end_us; const output = decision?.output_duration_us;
  // The EDL records exact kept time; encoder duration can differ by a frame.
  const removed = validTime(sourceStart) && validTime(sourceEnd) && validTime(output) && sourceEnd >= sourceStart && sourceEnd - sourceStart >= output ? sourceEnd - sourceStart - output : undefined;
  const warnings = Array.isArray(metadata.warnings) && metadata.warnings.length > 0;
  const gate = metadata.quality_gate;
  const issues = gate?.checks.filter(check => check.status !== "PASS") ?? [];
  return <div className="render-summary">
    {validTime(duration) && <p>Duração do MP4: <b>{seconds(duration)} s</b></p>}
    {validTime(removed) && <p>Tempo removido: <b>{seconds(removed)} s</b></p>}
    {warnings && <p className="render-warning">A renderização registrou avisos. Revise áudio, pausas e legendas no MP4.</p>}
    {gate && <div className={`quality-gate gate-${gate.status.toLowerCase()}`} role="status"><p>Revisão final: <b>{gate.status === "PASS" ? "aprovada" : gate.status === "WARNING" ? "aprovada com avisos" : "falha técnica"}</b></p>
      {issues.slice(0, 4).map(check => <p key={check.code} className="micro">{check.message}</p>)}
      <p className="muted micro">{gate.blocks_export ? "Corrija a falha técnica antes de publicar." : issues.length ? "Avisos estéticos não bloqueiam a exportação." : "Verificações técnicas e editoriais disponíveis aprovadas."}</p></div>}
  </div>;
}
