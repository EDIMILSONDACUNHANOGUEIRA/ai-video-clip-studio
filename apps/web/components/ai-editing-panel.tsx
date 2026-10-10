"use client";
import { memo, useEffect, useState } from "react";
import { api, contentUrl, seconds } from "@/lib/api";
import { aiPayload, categories, decisionLabels, defaultAIOptions } from "@/lib/ai-editing";
import { stages, type AIOptions, type AIReport, type EditorControlsReport, type Clip, type Job, type VisualPlacement, type CreativeEffect } from "@/lib/types";
import { AssetPanel } from "./asset-panel";
import { useAsyncJob } from "./use-async-job";
import { CreativeEffectsPanel } from "./creative-effects-panel";
import { TemplateSummary } from "./template-summary";
import { MomentEditingControls } from "./moment-editing-controls";
import { MomentEditingSummary } from "./moment-editing-summary";

type Props = {clip: Clip; disabled: boolean; onSaved: (clip: Clip) => void; onJob: (job: Job) => void; onBusy: (busy: boolean) => void};
export const AIEditingPanel = memo(function AIEditingPanel({clip, disabled, onSaved, onJob, onBusy}: Props) {
  const [options, setOptions] = useState(defaultAIOptions), [report, setReport] = useState<AIReport | null>(null), [review, setReview] = useState(false);
  const [assetsOpen, setAssetsOpen] = useState(false);
  const [creative,setCreative] = useState<CreativeEffect[]>([]);
  const [omitted, setOmitted] = useState<number[]>([]), [visuals, setVisuals] = useState<VisualPlacement[]>([]), [sounds, setSounds] = useState<string[]>([]);
  const [submitting, setSubmitting] = useState(false), [assetBusy, setAssetBusy] = useState(false), [error, setError] = useState(""), [key, setKey] = useState<{payload: string; value: string} | null>(null);
  const monitor = useAsyncJob(clip.project_id, async () => {
    const updated = await api<Clip>(`/v1/clips/${clip.id}`); onSaved(updated); setReview(true);
  }, onJob);
  const busy = submitting || monitor.busy || assetBusy;
  useEffect(() => {onBusy(busy); return () => onBusy(false);}, [busy, onBusy]);
  useEffect(() => {
    const controller = new AbortController(); setReport(null); setOmitted([]); setVisuals([]); setSounds([]); setCreative([]); setReview(false);
    if (clip.ai_edit) void api<AIReport>(clip.ai_edit.content_url, {signal: controller.signal}).then(value => {
      if (controller.signal.aborted) return;
      setReport(value); setOptions(value.options); setOmitted(value.controls?.disabled_decisions ?? []);
      setVisuals(value.controls?.visual_assets ?? []); setSounds(value.controls?.sound_asset_ids ?? []);
      setCreative(value.controls?.creative_effects ?? []);
    }).catch(cause => {if (!controller.signal.aborted) setError((cause as Error).message);});
    return () => controller.abort();
  }, [clip.id, clip.revision_id, clip.ai_edit?.content_url]);
  async function submit() {
    setSubmitting(true); setError("");
    const payload = JSON.stringify(aiPayload(clip, options, review ? report : null, omitted, visuals, sounds, creative)), value = key?.payload === payload ? key.value : crypto.randomUUID(); setKey({payload, value});
    try {
      const result = await api<{id: string}>(`/v1/clips/${clip.id}/ai-edits`, {method: "POST", headers: {"Idempotency-Key": value}, body: payload});
      monitor.start(result.id); setKey(null);
    } catch (cause) {setError((cause as Error).message);} finally {setSubmitting(false);}
  }
  const toggles: Array<[keyof Omit<AIOptions, "category" | "intensity" | "moment_editing">, string]> = [["captions","Legendas"],["caption_emphasis","Destaque de palavras"],["zoom","Zoom discreto"],["remove_pauses","Remover pausas elegíveis"],["transitions","Transições discretas"],["sound_effects","Efeitos sonoros aprovados"],["creative_presets","Presets criativos suaves"],["local_visual_assets","Imagens e B-roll próprios"],["normalize_audio","Normalizar áudio com medição"],["reduce_noise","Reduzir ruído com amostra segura"],["auto_music","Música própria automática"],["subject_aware_layout","Posicionar legendas considerando pessoas"],["smart_cut","Corte inteligente sem cortar palavras"],["smart_zoom","Zoom contextual suave"],["smart_captions","Legendas inteligentes"],["beat_sync","Alinhar música à batida quando fizer sentido"],["template_color","Cor do template da categoria"]];
  return <section className="ai-panel" aria-labelledby="ai-panel-title"><h3 id="ai-panel-title">Editar com IA</h3>
    <p className="muted micro">Cria uma revisão com plano e MP4. Edite um trecho de até 120 segundos. Salve alterações manuais antes de iniciar.</p>
    <details><summary>Efeitos visuais</summary><CreativeEffectsPanel key={clip.revision_id} startUs={clip.document.start_us} endUs={clip.document.end_us} value={creative} onChange={setCreative} disabled={disabled||busy}/></details>
    <fieldset disabled={disabled || busy || review}><legend>Direção da edição</legend>
      <div className="field-grid"><label>Categoria<select value={options.category ?? ""} onChange={event => setOptions(p => ({...p, category: event.target.value || null}))}><option value="">Detectar automaticamente</option>{Object.entries(categories).map(([id,label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>Intensidade<select value={options.intensity} onChange={event => setOptions(p => ({...p, intensity: event.target.value as AIOptions["intensity"]}))}><option value="natural">Natural</option><option value="professional">Profissional</option><option value="high_energy">Alta energia · categorias adequadas</option><option value="soft">Suave</option><option value="dynamic">Dinâmica</option><option value="high">Alta</option></select></label></div>
      <TemplateSummary category={options.category}/>
      <MomentEditingControls category={options.category} value={options.moment_editing} onChange={value=>setOptions(p=>({...p,moment_editing:value}))} disabled={disabled||busy||review}/>
      <div className="ai-toggles">{toggles.map(([id,label]) => <label key={id} className="ai-check"><input type="checkbox" checked={!!options[id]} onChange={event => setOptions(p => ({...p, [id]: event.target.checked}))}/>{label}</label>)}</div>
      <p className="muted micro">Recursos automáticos usam arquivos próprios autorizados deste projeto. Suas escolhas manuais têm prioridade. O áudio só é ajustado com medições suficientes.</p>
    </fieldset>
    <button type="button" className="button subtle" disabled={busy} onClick={() => setAssetsOpen(p => !p)}>{assetsOpen ? "Recolher recursos opcionais" : "Adicionar imagens, B-roll ou sons"}</button>
    {assetsOpen && <AssetPanel clip={clip} disabled={disabled || submitting || monitor.busy} visuals={visuals} sounds={sounds} onVisuals={setVisuals} onSounds={setSounds} onJob={onJob} onBusy={setAssetBusy}/>}
    {report && <div className="ai-decisions"><h4>Decisões da revisão</h4><p>{categories[report.proposal.category.category] ?? "Categoria indefinida"} · {report.compilation.executed ? "Renderização concluída" : "Proposta"} · saída {seconds(report.compilation.output_duration_us)} s</p>
      {report.workflow?.compilation_review.status === "approved" && report.workflow.render_review?.status === "approved" && <p className="micro" role="status">Revisão técnica aprovada: plano e formato do vídeo conferidos.</p>}
      {report.workflow?.measured_reviews && <details><summary>Revisão do vídeo renderizado</summary><p className="micro">{Math.max(0,report.workflow.measured_reviews.length-1)} correções realizadas · limite de {report.workflow.max_corrections ?? 2}.</p>{report.workflow.measured_reviews.map(item=><div key={item.iteration}><p className="micro">Tentativa {item.iteration+1}: {item.review.measured.sampled_frames} frames e {item.review.measured.audio_bins} janelas de áudio medidas.</p>{item.review.issues.map(issue=><p className="notice micro" key={issue.code}>Revisão necessária: {issue.code}</p>)}</div>)}<p className="micro muted">Sincronia semântica, relevância do B-roll e qualidade estética ainda precisam da sua revisão.</p></details>}
      {report.director_runtime && <p className="micro">Direção: {report.director_runtime.provider === "deterministic" ? "regras locais" : report.director_runtime.model || report.director_runtime.provider} · {report.director_runtime.llm_status === "applied" ? "IA local respondeu" : "regras locais aplicadas"}. {report.director_runtime.visual_mode === "selected_frames" ? "Frames enviados ao modelo local com visão." : "Contexto visual por características medidas."}</p>}
      {report.specialized_agents?.editor_controls && <EditorControlsSummary report={report.specialized_agents.editor_controls}/>}
      <MomentEditingSummary report={report.compilation}/>
      {report.understanding && <details><summary>Análise do conteúdo</summary><p className="micro">{report.understanding.visual.frames.length} frames analisados · {report.understanding.visual.frames.filter(f => f.faces.length > 0 || f.landmarks?.boxes.some(b => b.kind === "face")).length} com rostos detectados · áudio {report.understanding.audio.available ? "medido" : "indisponível"}. A narrativa é uma interpretação heurística.</p>
        {report.understanding.visual.frames.some(f => f.landmarks) && <p className="micro">Análise de pessoas: {report.understanding.visual.frames.filter(f => f.landmarks?.provider === "mediapipe_tasks").length} frames com MediaPipe · {report.understanding.visual.frames.filter(f => f.landmarks?.boxes.some(b => b.kind === "body")).length} com regiões de corpo. A amostragem não cobre todos os movimentos.</p>}
        {report.understanding.visual.semantic && <p className="micro">Similaridade visual: {report.understanding.visual.semantic.available ? `${report.understanding.visual.semantic.samples.length} frames comparados com temas locais` : "indisponível; seleção anterior preservada"}. Similaridade não comprova o conteúdo narrado.</p>}
        <p className="micro">Sinais ausentes: {report.understanding.missing_signals.join(", ") || "nenhum"}.</p></details>}
      <label className="ai-check"><input type="checkbox" checked={review} disabled={disabled || busy} onChange={event => setReview(event.target.checked)}/>Revisar este plano manualmente</label>
      <p className="muted micro">Desmarque decisões e gere outra revisão. Os tempos exibidos referem-se à fonte. Recursos visuais não comprovam o conteúdo narrado.</p>
      {report.proposal.timeline.map((decision,index) => <label key={index} className="ai-decision"><input type="checkbox" disabled={!review || disabled || busy} checked={!omitted.includes(index)} onChange={event => setOmitted(p => event.target.checked ? p.filter(i => i !== index) : [...p,index])}/>
        <span><strong>{decisionLabels[decision.action.type] ?? decision.action.type}</strong> · {seconds(decision.start_us)}–{seconds(decision.end_us)} s<br/>{decision.action.reason}<br/><small>{report.compilation.applied_decisions.includes(index) ? "Aplicada no MP4" : `Omitida: ${report.compilation.skipped_decisions.find(s => s.decision === index)?.code ?? "Sem aplicação"}`}</small></span></label>)}
      {[...(report.compilation.visuals ?? []), ...report.compilation.sounds].map((asset,index) => <p key={index} className="micro">Recurso aplicado: {asset.attribution ?? `${asset.author} · ${asset.license}`}</p>)}
      {clip.ai_edit && <a className="button subtle" href={contentUrl(clip.ai_edit.content_url)} download>Baixar plano e créditos desta revisão</a>}
    </div>}
    <button type="button" className="button primary wide" disabled={disabled || busy || clip.document.end_us - clip.document.start_us > 120_000_000} onClick={() => void submit()}>{submitting ? "Criando edição…" : monitor.busy ? "Editando…" : review ? "Aplicar revisão do plano" : "Editar com IA"}</button>
    {monitor.busy && <div role="status"><p>{stages[monitor.job?.stage ?? ""] ?? monitor.job?.stage ?? "Na fila"} · {monitor.job?.progress ?? 0}%</p><progress max="100" value={monitor.job?.progress ?? 0}/></div>}
    {(error || monitor.error) && <p role="alert" className="notice error">{error || monitor.error}</p>}
  </section>;
});

function EditorControlsSummary({report}: {report: EditorControlsReport}) {
  const shift = (value?: number) => `${value && value > 0 ? "+" : ""}${seconds(value ?? 0)} s`;
  const lines: string[] = [];
  if (report.smart_cut) lines.push(report.smart_cut.changed ? `Corte inteligente: início ${shift(report.smart_cut.start_shift_us)}, fim ${shift(report.smart_cut.end_shift_us)}, sem cortar palavras.` : "Corte inteligente: limites mantidos.");
  if (report.smart_zoom) lines.push(`Zoom contextual: ${report.smart_zoom.selected?.length ?? 0} momentos escolhidos por ênfase, energia e enquadramento.`);
  if (report.beat_sync) lines.push(report.beat_sync.applied ? `Música alinhada à batida${report.beat_sync.tempo_bpm ? ` (${Math.round(report.beat_sync.tempo_bpm)} BPM)` : ""}; os cortes de fala não foram movidos.` : "Sincronia com a batida não aplicada nesta categoria ou música.");
  if (report.template_color) lines.push(report.template_color.applied ? `Cor do template: ${report.template_color.preset}.` : "Cor do template não aplicada; a cor manual ou a ausência de perfil seguro foi preservada.");
  const restored = report.locks?.restored_fields ?? [];
  const locked = Array.isArray(report.locks?.disabled_decisions) ? report.locks!.disabled_decisions.length : 0;
  if (restored.length || locked) lines.push(`Bloqueios respeitados: ${locked} decisões omitidas${restored.length ? `, campos preservados: ${restored.join(", ")}` : ""}.`);
  if (report.thumbnail_text?.title) lines.push(`Texto sugerido para a miniatura: “${report.thumbnail_text.title}”${report.thumbnail_text.cta ? ` · ${report.thumbnail_text.cta}` : ""}.`);
  return lines.length ? <div className="micro">{lines.map(line => <p key={line}>{line}</p>)}</div> : null;
}
