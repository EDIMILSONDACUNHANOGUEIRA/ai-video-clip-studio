"use client";
import { memo, useEffect, useRef, useState } from "react";
import { api, contentUrl, externalUrl, seconds } from "@/lib/api";
import type { AssetCandidate, Clip, ExternalAsset, Job, VisualPlacement } from "@/lib/types";
import { useAsyncJob } from "./use-async-job";
import { GenerativeBroll } from "./generative-broll";

const topics: Record<string, string> = {technology: "Tecnologia", data_center:"Data centers", artificial_intelligence:"Inteligência artificial", education: "Educação", nature: "Natureza", city: "Cidade", business: "Escritório", gaming: "Jogos", abstract: "Abstrato", soft_impact: "Impacto suave", click: "Clique", whoosh: "Passagem"};
type Props = {clip: Clip; disabled: boolean; visuals: VisualPlacement[]; sounds: string[]; onVisuals: (v: VisualPlacement[]) => void; onSounds: (v: string[]) => void; onJob: (j: Job) => void; onBusy: (b: boolean) => void};
export const AssetPanel = memo(function AssetPanel({clip, disabled, visuals, sounds, onVisuals, onSounds, onJob, onBusy}: Props) {
  const [providers, setProviders] = useState<Record<string, {enabled: boolean; license_confirmed: boolean}>>({});
  const [provider, setProvider] = useState<AssetMetadataProvider>("pexels"), [kind, setKind] = useState<"video" | "image">("video"), [topic, setTopic] = useState("technology");
  const [consent, setConsent] = useState(false), [paid, setPaid] = useState(false), [submitting, setSubmitting] = useState(false), [error, setError] = useState("");
  const [assets, setAssets] = useState<ExternalAsset[]>([]), [candidates, setCandidates] = useState<AssetCandidate[]>([]), [searchId, setSearchId] = useState("");
  const [start, setStart] = useState(clip.document.start_us / 1e6);
  const [key, setKey] = useState<{payload: string; value: string} | null>(null);
  const [localKind,setLocalKind] = useState<"video"|"image"|"sound">("video"), [localTopic,setLocalTopic] = useState("technology"), [localFile,setLocalFile] = useState<File|null>(null), [localAuthorized,setLocalAuthorized] = useState(false);
  const localRequest=useRef<{file:File;kind:string;topic:string;key:string}|null>(null);
  const monitor = useAsyncJob(clip.project_id, async job => {
    const search = job.artifacts?.find(a => a.kind === "ASSET_SEARCH");
    if (search) {
      const result = await api<{candidates: AssetCandidate[]}>(search.content_url);
      setSearchId(search.id); setCandidates(result.candidates);
    } else setAssets(await api<ExternalAsset[]>(`/v1/projects/${clip.project_id}/assets`));
  }, onJob);
  useEffect(() => {
    const controller = new AbortController();
    void Promise.all([api<Record<string, {enabled: boolean; license_confirmed: boolean}>>("/v1/asset-providers", {signal: controller.signal}), api<ExternalAsset[]>(`/v1/projects/${clip.project_id}/assets`, {signal: controller.signal})])
      .then(([p, a]) => {
        if (!p || typeof p !== "object" || !Array.isArray(a) || a.some(v => !v?.metadata?.kind)) throw new Error("Resposta de recursos inválida.");
        setProviders(p); setAssets(a);
      }).catch(cause => {if (!controller.signal.aborted) setError((cause as Error).message);});
    return () => controller.abort();
  }, [clip.project_id]);
  useEffect(() => {onBusy(submitting || monitor.busy); return () => onBusy(false);}, [submitting, monitor.busy, onBusy]);
  async function submit(operation: "search" | "import" | "generate", candidate?: AssetCandidate) {
    setSubmitting(true); setError("");
    const body = {operation, provider, kind: provider === "pexels" ? kind : "sound", topic, public_query_authorized: consent,
      ...(candidate ? {source_artifact_id: searchId, candidate_id: candidate.id} : {}), paid_generation_authorized: provider === "elevenlabs" && paid};
    const payload = JSON.stringify(body), value = key?.payload === payload ? key.value : crypto.randomUUID();
    setKey({payload, value});
    try {
      const accepted = await api<{id: string}>(`/v1/clips/${clip.id}/asset-jobs`, {method: "POST", headers: {"Idempotency-Key": value}, body: payload});
      monitor.start(accepted.id); setKey(null);
    } catch (cause) {setError((cause as Error).message);} finally {setSubmitting(false);}
  }
  function choose(asset: ExternalAsset) {
    if (asset.metadata.kind === "sound") {
      onSounds(sounds.includes(asset.id) ? sounds.filter(id => id !== asset.id) : [...sounds, asset.id].slice(0, 3)); return;
    }
    if (visuals.some(v => v.artifact_id === asset.id)) {onVisuals(visuals.filter(v => v.artifact_id !== asset.id)); return;}
    const a = Math.round(start * 1e6), length = Math.min(2_000_000, asset.metadata.duration_us ?? 0, clip.document.end_us - a);
    if (!Number.isFinite(a) || a < clip.document.start_us || length <= 0) {setError("Escolha uma posição dentro do corte."); return;}
    const next = [...visuals, {artifact_id: asset.id, start_us: a, end_us: a + length}].sort((x,y) => x.start_us - y.start_us);
    if (next.length > 3 || next.reduce((sum,v) => sum + v.end_us - v.start_us, 0) > (clip.document.end_us - clip.document.start_us) / 4 || next.some((v,i) => i > 0 && v.start_us < next[i - 1].end_us)) {
      setError("Use até três visuais sem sobreposição, cobrindo no máximo 25% do corte."); return;
    }
    onVisuals(next);
  }
  async function uploadLocal() {
    if (!localFile || !localAuthorized) return;
    setSubmitting(true); setError("");
    const body = new FormData(); body.append("file",localFile); body.append("kind",localKind); body.append("topic",localTopic); body.append("authorized","true");
    const previous=localRequest.current, key=previous?.file===localFile && previous.kind===localKind && previous.topic===localTopic ? previous.key : crypto.randomUUID();
    localRequest.current={file:localFile,kind:localKind,topic:localTopic,key};
    try {const job = await api<{id:string}>(`/v1/clips/${clip.id}/local-assets`,{method:"POST",headers:{"Idempotency-Key":key},body}); monitor.start(job.id);localRequest.current=null;}
    catch(cause){setError((cause as Error).message);} finally {setSubmitting(false);}
  }
  const locked = disabled || submitting || monitor.busy;
  return <fieldset disabled={locked} className="ai-assets"><legend>Imagens, B-roll e sons opcionais</legend>
    <GenerativeBroll clip={clip} locked={locked} onStart={jobId => monitor.start(jobId)}/>
    <details><summary>Biblioteca local autorizada</summary><div className="field-grid"><label>Tipo local<select value={localKind} onChange={e=>{const value=e.target.value as typeof localKind; setLocalKind(value);setLocalTopic(value==="sound"?"soft_impact":"technology");setLocalFile(null);}}><option value="video">B-roll MP4</option><option value="image">Imagem PNG/JPEG</option><option value="sound">SFX MP3/WAV</option></select></label><label>Tema local<select value={localTopic} onChange={e=>setLocalTopic(e.target.value)}>{Object.entries(topics).filter(([id])=>localKind==="sound"?["soft_impact","click","whoosh"].includes(id):!["soft_impact","click","whoosh"].includes(id)).map(([id,label])=><option key={id} value={id}>{label}</option>)}</select></label></div><label>Arquivo local<input type="file" accept={localKind==="video"?"video/mp4":localKind==="image"?"image/png,image/jpeg":"audio/mpeg,audio/wav"} onChange={e=>setLocalFile(e.target.files?.[0]??null)}/></label><label className="check"><input type="checkbox" checked={localAuthorized} onChange={e=>setLocalAuthorized(e.target.checked)}/>Tenho autorização para usar este recurso.</label><button type="button" className="button secondary" disabled={!localFile||!localAuthorized||locked} onClick={()=>void uploadLocal()}>Importar recurso local</button><p className="micro">Até 32 MB. Visuais de até 4 segundos; SFX de até 2 segundos. A normalização remove metadados incorporados.</p></details>
    <div className="field-grid"><label>Provedor<select value={provider} onChange={event => {
      const value = event.target.value as AssetMetadataProvider; setProvider(value); setTopic(value === "pexels" ? "technology" : "soft_impact"); setConsent(false); setPaid(false); setCandidates([]); setSearchId("");
    }}><option value="pexels">Pexels · imagens e vídeos</option><option value="freesound">Freesound · sons</option><option value="elevenlabs">ElevenLabs · geração paga</option></select></label>
    <label>Tema público<select value={topic} onChange={event => {setTopic(event.target.value); setCandidates([]); setSearchId("");}}>{Object.entries(topics).filter(([id]) => provider === "pexels" ? !["soft_impact","click","whoosh"].includes(id) : ["soft_impact","click","whoosh"].includes(id)).map(([id,label]) => <option value={id} key={id}>{label}</option>)}</select></label></div>
    {provider === "pexels" && <label>Recurso<select value={kind} onChange={event => {setKind(event.target.value as typeof kind); setCandidates([]); setSearchId("");}}><option value="video">B-roll · imagem se não houver vídeo</option><option value="image">Imagem</option></select></label>}
    <label className="ai-check"><input type="checkbox" checked={consent} onChange={event => setConsent(event.target.checked)}/>Autorizo enviar apenas este tema público ao provedor.</label>
    {provider === "elevenlabs" && <label className="ai-check"><input type="checkbox" checked={paid} onChange={event => setPaid(event.target.checked)}/>Autorizo uma geração de som de 1 segundo, com cobrança da minha conta.</label>}
    {!providers[provider]?.enabled && <p className="muted micro">Provedor desativado. Configure a flag e a chave no .env privado para usar.</p>}
    <button type="button" className="button secondary" disabled={locked || !consent || !providers[provider]?.enabled || (provider === "elevenlabs" && (!paid || !providers[provider]?.license_confirmed))} onClick={() => void submit(provider === "elevenlabs" ? "generate" : "search")}>{submitting || monitor.busy ? "Processando recurso…" : provider === "elevenlabs" ? "Gerar som pago" : "Buscar recursos"}</button>
    {monitor.busy && <p role="status">Recurso: {monitor.job?.progress ?? 0}% · {monitor.job?.stage ?? "Na fila"}</p>}
    {searchId && candidates.length === 0 && <p>Nenhum recurso elegível. Você pode editar sem recurso externo.</p>}
    <div className="ai-asset-list">{candidates.map(c => <div key={c.id}><p>{c.kind === "image" ? "Imagem" : c.kind === "video" ? "Vídeo" : "Som"} · {c.author} · {c.license}</p><a href={c.origin} target="_blank" rel="noreferrer noopener">Origem</a> · <a href={c.license_url} target="_blank" rel="noreferrer noopener">Licença</a><button type="button" className="button subtle" onClick={() => void submit("import", c)}>Importar recurso {c.id}</button></div>)}</div>
    {assets.length > 0 && <><label>Inserir visual na posição da fonte (s)<input type="number" step="0.01" min={clip.document.start_us / 1e6} max={clip.document.end_us / 1e6} value={start} onChange={event => setStart(Number(event.target.value))}/></label><p className="muted micro">Visuais preservam o áudio original e as legendas. Sons aprovados são usados quando o plano propõe o mesmo tipo de efeito.</p></>}
    <div className="ai-asset-list">{assets.map(asset => <div key={asset.id}>
      {asset.metadata.kind === "sound" ? <audio controls preload="none" src={contentUrl(asset.content_url)}/> : <video controls preload="none" src={contentUrl(asset.content_url)} aria-label="Prévia do recurso local"/>}
      <p>{asset.metadata.attribution}</p><a href={externalUrl(asset.metadata.origin)} target="_blank" rel="noreferrer noopener">Origem</a>
      <button type="button" className="button subtle" onClick={() => choose(asset)}>{sounds.includes(asset.id) || visuals.some(v => v.artifact_id === asset.id) ? "Retirar da edição" : "Usar na edição"}</button>
    </div>)}</div>
    {visuals.map(v => <p key={v.artifact_id}>Visual: {seconds(v.start_us)}–{seconds(v.end_us)} s na fonte.</p>)}
    {(error || monitor.error) && <p role="alert" className="notice error">{error || monitor.error}</p>}
    <p className="micro muted">Conteúdo fornecido por <a href="https://www.pexels.com" target="_blank" rel="noreferrer noopener">Pexels</a> e Freesound. Créditos ficam registrados no plano. A transcrição e o vídeo permanecem locais.</p>
  </fieldset>;
});
type AssetMetadataProvider = "pexels" | "freesound" | "elevenlabs";
