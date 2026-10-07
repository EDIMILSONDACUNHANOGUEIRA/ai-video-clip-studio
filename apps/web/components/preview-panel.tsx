"use client";
import { memo, useEffect, useRef, useState } from "react";
import { api, contentUrl, seconds } from "@/lib/api";
import { categories, defaultAIOptions } from "@/lib/ai-editing";
import { subscribeProject } from "@/lib/realtime";
import { normalizeClip } from "@/lib/revisions";
import { stages, type AIOptions, type Clip, type GateStatus, type Job, type PreviewItem, type Revision } from "@/lib/types";

type Pending = {id: string; label: string; publishes: boolean; job?: Job};
type Props = {clip: Clip; latestRevision: number; document: Revision; blocked: string | null; onJob: (job: Job) => void; onRevision: (clip: Clip) => void; onBusy: (busy: boolean) => void};
type Intent = "more_dynamic" | "cleaner" | "remove_effects" | "swap_broll" | "better_captions" | "change_framing" | "change_music" | "change_sfx";

const intents: Array<[Intent, string]> = [["more_dynamic", "Mais dinâmica"], ["cleaner", "Mais limpa"], ["remove_effects", "Retirar efeitos"], ["swap_broll", "Trocar B-roll"], ["better_captions", "Melhorar legenda"], ["change_framing", "Mudar enquadramento"], ["change_music", "Trocar música"], ["change_sfx", "Trocar SFX"]];
const needsPlan = new Set<Intent>(["cleaner", "remove_effects", "swap_broll", "change_sfx"]);
const wholeClip = new Set<Intent>(["change_framing", "change_music"]);
const intensities: Array<[AIOptions["intensity"], string]> = [["professional", "Profissional"], ["dynamic", "Dinâmica"], ["natural", "Natural"], ["soft", "Suave"], ["high", "Alta"]];
const gateLabels: Record<GateStatus, string> = {PASS: "aprovada", WARNING: "com avisos", FAIL: "falha técnica"};
const finished = (job: Job) => ["COMPLETED", "FAILED", "CANCELLED"].includes(job.status);

function previewUrl(item: PreviewItem): string | null { try {return contentUrl(item.content_url);} catch {return null;} }

/** Low-resolution previews, A/B variations and single-scene re-edits; none of them replace the saved MP4. */
export const PreviewPanel = memo(function PreviewPanel({clip, latestRevision, document, blocked, onJob, onRevision, onBusy}: Props) {
  const [open, setOpen] = useState(false), [width, setWidth] = useState<360 | 540>(540);
  const [previews, setPreviews] = useState<PreviewItem[]>([]), [pending, setPending] = useState<Pending[]>([]);
  const [submitting, setSubmitting] = useState(false), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [variantA, setVariantA] = useState<AIOptions["intensity"]>("professional"), [variantB, setVariantB] = useState<AIOptions["intensity"]>("dynamic");
  const [scene, setScene] = useState<{start: string; end: string} | null>(null), [intent, setIntent] = useState<Intent>("more_dynamic"), [previewOnly, setPreviewOnly] = useState(true);
  const keys = useRef<{payload: string; value: string} | null>(null);
  const live = useRef({pending, onJob, onRevision}); live.current = {pending, onJob, onRevision};
  const publishing = submitting || pending.some(item => item.publishes);
  useEffect(() => {onBusy(publishing); return () => onBusy(false);}, [publishing, onBusy]);

  async function loadPreviews(signal?: AbortSignal) {
    const value = await api<{previews: PreviewItem[]}>(`/v1/clips/${clip.id}/previews`, {signal});
    if (!signal?.aborted) setPreviews(value.previews);
  }
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    loadPreviews(controller.signal).catch(cause => {if (!controller.signal.aborted) setError((cause as Error).message);});
    return () => controller.abort();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, clip.id]);

  const pendingIds = pending.map(item => item.id).join(",");
  useEffect(() => {
    if (!pendingIds) return;
    const controller = new AbortController(); let checking = false;
    async function snapshot() {
      if (checking || controller.signal.aborted) return; checking = true;
      try {
        const jobs = await Promise.all(pendingIds.split(",").map(id => api<Job>(`/v1/jobs/${id}`, {signal: controller.signal})));
        if (controller.signal.aborted) return;
        jobs.forEach(job => live.current.onJob(job));
        const done = jobs.filter(finished);
        const publishes = live.current.pending.filter(item => item.publishes).map(item => item.id);
        // Load the results before dropping finished jobs: removing them ends this effect,
        // and its cleanup would abort these requests.
        if (done.length) {
          const failed = done.find(job => job.status !== "COMPLETED");
          if (failed) setError(failed.error?.message || "O processamento falhou. O MP4 salvo foi preservado.");
          await loadPreviews(controller.signal);
          if (done.some(job => job.status === "COMPLETED" && publishes.includes(job.id))) {
            live.current.onRevision(normalizeClip(await api<Clip>(`/v1/clips/${clip.id}`, {signal: controller.signal})));
            setNotice("A cena foi reeditada em uma nova revisão. Renderize para gerar o MP4 final.");
          } else if (!failed) setNotice("Prévia pronta. Compare abaixo antes de renderizar a versão final.");
        }
        if (controller.signal.aborted) return;
        setPending(previous => previous.flatMap(item => {const job = jobs.find(value => value.id === item.id); return job && finished(job) ? [] : [{...item, job: job ?? item.job}];}));
      } catch (cause) {if (!controller.signal.aborted) setError((cause as Error).message);}
      finally {checking = false;}
    }
    void snapshot();
    const stop = subscribeProject(clip.project_id, resources => {if (resources.includes("jobs")) void snapshot();});
    return () => {controller.abort(); stop();};
  }, [pendingIds, clip.project_id, clip.id]);

  async function submit(path: string, body: object, label: (result: {id?: string; jobs?: Array<{id: string; label: string}>}) => Pending[]) {
    setSubmitting(true); setError(""); setNotice("");
    const payload = JSON.stringify({path, body}), key = keys.current?.payload === payload ? keys.current.value : crypto.randomUUID();
    keys.current = {payload, value: key};
    try {
      const result = await api<{id?: string; jobs?: Array<{id: string; label: string}>}>(path, {method: "POST", headers: {"Idempotency-Key": key}, body: JSON.stringify(body)});
      keys.current = null; setPending(previous => [...previous, ...label(result)]);
    } catch (cause) {setError((cause as Error).message);} finally {setSubmitting(false);}
  }
  const category = clip.ai_edit && Object.hasOwn(categories, clip.ai_edit.category) ? clip.ai_edit.category : null;
  function variants() {
    const option = (intensity: AIOptions["intensity"], dynamic: boolean): AIOptions => ({...defaultAIOptions, category, intensity, ...(dynamic ? {transitions: true} : {})});
    const label = (letter: string, intensity: AIOptions["intensity"]) => `${letter} · ${intensities.find(([id]) => id === intensity)?.[1] ?? intensity}`;
    void submit(`/v1/clips/${clip.id}/variants`, {expected_revision: latestRevision, width, variants: [{label: label("A", variantA), options: option(variantA, false)}, {label: label("B", variantB), options: option(variantB, true)}]},
      result => (result.jobs ?? []).map(job => ({id: job.id, label: job.label, publishes: false})));
  }
  const range = scene ?? {start: seconds(document.start_us), end: seconds(document.end_us)};
  function sceneEdit() {
    const start = Math.round(Number(range.start) * 1_000_000), end = Math.round(Number(range.end) * 1_000_000);
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < document.start_us || end > document.end_us || end - start < 300_000) {setError("A cena precisa ter ao menos 0,3 s e ficar dentro do corte."); return;}
    void submit(`/v1/clips/${clip.id}/scene-edits`, {expected_revision: latestRevision, start_us: start, end_us: end, intent, preview: previewOnly, width},
      result => result.id ? [{id: result.id, label: `Cena ${range.start}–${range.end} s`, publishes: !previewOnly}] : []);
  }
  const disabled = !!blocked || submitting;
  const compared = previews.filter(item => item.summary).slice(0, 3);
  return <section className="ai-panel" aria-label="Prévias e variações">
    <button type="button" className="button subtle" aria-expanded={open} onClick={() => setOpen(previous => !previous)}>{open ? "Recolher prévias e variações" : "Prévias, variações e reedição de cena"}</button>
    {open && <div>
      <p className="muted micro">Prévias em baixa resolução usam o mesmo plano do render final, reaproveitam fonte e recursos e não substituem o MP4 salvo.</p>
      {blocked && <p className="notice micro" role="status">{blocked}</p>}
      <label>Resolução da prévia<select value={width} onChange={event => setWidth(Number(event.target.value) as 360 | 540)}><option value={540}>540p</option><option value={360}>360p</option></select></label>
      <button type="button" className="button secondary small" disabled={disabled} onClick={() => void submit(`/v1/clips/${clip.id}/previews`, {revision: clip.revision, width}, result => result.id ? [{id: result.id, label: `Prévia da v${clip.revision}`, publishes: false}] : [])}>Gerar prévia rápida da v{clip.revision}</button>
      <fieldset disabled={disabled}><legend>Comparar duas edições (A/B)</legend>
        <div className="field-grid"><label>Versão A<select value={variantA} onChange={event => setVariantA(event.target.value as AIOptions["intensity"])}>{intensities.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label><label>Versão B<select value={variantB} onChange={event => setVariantB(event.target.value as AIOptions["intensity"])}>{intensities.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label></div>
        <button type="button" className="button secondary small" onClick={variants}>Gerar variações A/B</button>
        <p className="muted micro">Cada versão é uma prévia com plano próprio. Nenhuma cria revisão; escolha uma e edite com IA para publicar.</p>
      </fieldset>
      <fieldset disabled={disabled}><legend>Reeditar uma cena</legend>
        <div className="field-grid"><label>Cena: início (s)<input type="number" step="0.01" value={range.start} onChange={event => setScene({...range, start: event.target.value})}/></label><label>Cena: fim (s)<input type="number" step="0.01" value={range.end} onChange={event => setScene({...range, end: event.target.value})}/></label></div>
        <label>O que mudar<select value={intent} onChange={event => setIntent(event.target.value as Intent)}>{intents.map(([id, label]) => <option key={id} value={id} disabled={needsPlan.has(id) && !clip.ai_edit}>{label}</option>)}</select></label>
        {wholeClip.has(intent) && <p className="muted micro">Enquadramento e música valem para o corte inteiro.</p>}
        {!clip.ai_edit && <p className="muted micro">Limpar, retirar efeitos, trocar B-roll ou SFX exigem uma revisão editada com IA.</p>}
        <label className="checkbox-row"><input type="checkbox" checked={previewOnly} onChange={event => setPreviewOnly(event.target.checked)}/>Somente prévia (não cria revisão)</label>
        <button type="button" className="button secondary small" onClick={sceneEdit}>Reeditar cena</button>
        <p className="muted micro">Fora da cena o plano salvo é mantido. Bloqueios da revisão continuam valendo. O MP4 é gerado novamente por inteiro.</p>
      </fieldset>
      {pending.map(item => <div key={item.id} role="status"><p className="micro">{item.label}: {stages[item.job?.stage ?? ""] ?? item.job?.stage ?? "Na fila"} · {item.job?.progress ?? 0}%</p><progress max="100" value={item.job?.progress ?? 0}/></div>)}
      {error && <p role="alert" className="notice error">{error}</p>}
      {notice && <p role="status" className="notice">{notice}</p>}
      {compared.length > 1 && <table className="compare-table"><caption>Comparação das prévias</caption><thead><tr><th scope="col">Métrica</th>{compared.map(item => <th scope="col" key={item.id}>{item.label ?? "Prévia"}</th>)}</tr></thead><tbody>
        {([["Duração (s)", item => item.summary!.output_duration_us == null ? "—" : seconds(item.summary!.output_duration_us)], ["Cortes", item => item.summary!.cuts], ["Zooms", item => item.summary!.zooms], ["Destaques", item => item.summary!.caption_emphasis], ["Transições", item => item.summary!.transitions], ["Efeitos sonoros", item => item.summary!.sound_effects], ["B-roll", item => item.summary!.broll], ["Legendas", item => `${item.summary!.captions.cues}${item.summary!.captions.smart ? " · inteligentes" : ""}`], ["Cor", item => item.summary!.color ?? "—"], ["Revisão técnica", item => item.quality_gate ? gateLabels[item.quality_gate.status] : "—"]] as Array<[string, (item: PreviewItem) => string | number]>)
          .map(([label, value]) => <tr key={label}><th scope="row">{label}</th>{compared.map(item => <td key={item.id}>{value(item)}</td>)}</tr>)}
      </tbody></table>}
      {previews.length > 0 && <div><h4>Prévias recentes</h4>{previews.slice(0, 6).map(item => {const url = previewUrl(item); return url ? <figure key={item.id} className="preview-item">
        <video controls preload="none" src={url} aria-label={`Prévia ${item.label ?? ""}`} style={{width: "100%", maxHeight: 320}}/>
        <figcaption className="micro">{item.label ?? "Prévia"} · base v{item.base_revision ?? "?"}{item.preview ? ` · ${item.preview.width}×${item.preview.height}` : ""}{item.quality_gate ? ` · revisão ${gateLabels[item.quality_gate.status]}` : ""} · <a href={url} download>Baixar prévia</a></figcaption>
        {item.quality_gate?.checks.filter(check => check.status !== "PASS").slice(0, 3).map(check => <p key={check.code} className="notice micro">{check.message}</p>)}
      </figure> : null;})}</div>}
    </div>}
  </section>;
});
