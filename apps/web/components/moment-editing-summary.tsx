"use client";

import { memo } from "react";
import type { MomentCompilation } from "@/lib/moment-editing";

const labels: Record<string, string> = {
  laugh: "risada sugerida", shout: "grito sugerido", audio_peak: "pico de áudio medido",
  punchline: "frase de ênfase sugerida", speaker_change: "troca de falante local",
  game_action: "ação sugerida por energia e cena", silence: "baixa energia medida",
  punch_in: "Zoom de ênfase", shake: "Tremida breve", flash: "Flash breve",
  speed_ramp: "Variação de velocidade", freeze_text: "Congelamento com texto",
  whip: "Transição chicote", glitch: "Transição digital", flash_transition: "Transição flash",
  slow_replay: "Replay lento", hook: "Gancho", progress: "Progresso", cta: "Chamada final",
  loop: "Repetição da abertura", keyword: "Palavra-chave", reaction: "Figurinha original",
  profanity_beep: "Bipe de palavra alinhada", waveform: "Onda sonora",
};

export const MomentEditingSummary = memo(function MomentEditingSummary({ report }: { report: MomentCompilation }) {
  const analysis = report.moment_analysis;
  if (!analysis) return null;
  const rendered = report.moment_render;
  const rated = analysis.items.filter(item => item.provider === "ollama_local").length;
  const selected = report.moment_timeline?.items ?? [];
  return <details>
    <summary>Momentos e efeitos desta revisão</summary>
    <p className="micro">Fonte completa: {analysis.coverage.audio_bins ?? 0} janelas de áudio, {analysis.coverage.transcript_segments ?? 0} segmentos de transcrição e {analysis.coverage.scene_intervals ?? 0} cenas analisados.</p>
    <p className="micro">{rated ? `${rated} frases tiveram sua ênfase avaliada pelo Ollama local.` : "Avaliação de frases: regras locais; nenhuma classificação do Ollama confirmada."} Risadas, gritos e ações continuam sendo hipóteses.</p>
    <p className="micro">{rendered ? `${rendered.applied.length} efeitos aplicados no MP4; ${rendered.skipped.length} omitidos.` : `${selected.length} efeitos propostos; aplicação no MP4 ainda não confirmada.`}</p>
    {rendered && <p className="micro">Duração antes dos efeitos: {(rendered.time_map.base_duration_us / 1e6).toFixed(2)} s · depois: {(rendered.time_map.output_duration_us / 1e6).toFixed(2)} s. {rendered.interpolation.requested ? rendered.interpolation.applied ? "RIFE verificado interpolou o replay." : "RIFE não foi aplicado; o replay usa quadros originais." : "Interpolação não solicitada."}</p>}
    {report.moment_vision && <p className="micro">{report.moment_vision.applied ? "Modelo visual local forneceu uma sugestão validada; a aplicação depende dos controles e da compilação." : "Nenhuma inferência visual confirmada para o catálogo de momentos; os sinais medidos foram preservados."}</p>}
    {report.moment_layout_report?.applied && <p className="micro">Composição por regiões anônimas: o enquadramento não comprova quem está falando.</p>}
    {rendered?.applied.length ? <ul>{rendered.applied.map(item => <li className="micro" key={item.operation}>{labels[item.name] ?? item.name}</li>)}</ul> : null}
    {analysis.items.length ? <ul>{analysis.items.slice(0, 20).map((item, index) => <li className="micro" key={`${item.type}-${item.start_us}-${index}`}>
      {(item.start_us / 1e6).toFixed(2)}–{(item.end_us / 1e6).toFixed(2)} s: {labels[item.type] ?? item.type} · confiança {(item.confidence * 100).toFixed(0)}%.
      <details><summary>Evidências</summary><span>{item.evidence.join("; ")}</span></details>
    </li>)}</ul> : <p className="micro">Nenhum momento elegível foi encontrado.</p>}
    {analysis.items.length > 20 && <p className="micro">Mostrando 20 de {analysis.items.length} momentos; o plano completo está disponível no download da revisão.</p>}
    {(analysis.warnings.length || report.moment_timeline?.warnings.length) ? <details><summary>Limitações da análise</summary><p className="micro">{[...new Set([...analysis.warnings, ...report.moment_timeline?.warnings ?? []])].join("; ")}</p></details> : null}
  </details>;
});
