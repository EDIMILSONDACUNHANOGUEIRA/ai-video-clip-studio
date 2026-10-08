"use client";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import { uploadVideo } from "@/lib/uploads";
import { categories, defaultAIOptions } from "@/lib/ai-editing";
import { isAutoEditing, isJobActive, isVideoProcessable, videoProcessingLabel } from "@/lib/jobs";
import { captionStyles, type AIOptions, type CaptionStyle, type Job, type Project, type Video } from "@/lib/types";
import { Icon } from "./icons";
import {OutputControls, type OutputFormat} from "./output-controls";
import {CategoryPackagePicker, type CategoryPackage} from "./category-package-picker";

const automaticEditToggles: Array<[keyof Omit<AIOptions, "category" | "intensity">, string]> = [
  ["captions", "Legendas na revisão automática"],
  ["caption_emphasis", "Destaque de palavras"],
  ["zoom", "Zoom discreto"],
  ["remove_pauses", "Remover pausas elegíveis"],
  ["transitions", "Transições discretas"],
  ["sound_effects", "Efeitos sonoros locais"],
  ["creative_presets", "Presets criativos suaves"],
  ["local_visual_assets", "Imagens e B-roll próprios"],
  ["normalize_audio", "Normalizar áudio com medição"],
  ["reduce_noise", "Reduzir ruído com amostra segura"],
  ["auto_music", "Música própria automática"],
  ["subject_aware_layout", "Posicionar legendas considerando pessoas"],
];

export function UploadPanel({ project, videos, jobs = [], onUploaded, onJob, onDeleteVideo }: { project: Project; videos: Video[]; jobs?: Job[]; onUploaded: (video: Video) => void; onJob: (job: Job) => void; onDeleteVideo?:(video:Video)=>void }) {
  const [file, setFile] = useState<File | null>(null); const [authorized, setAuthorized] = useState(false);
  const [busy, setBusy] = useState(""); const [error, setError] = useState(""); const [videoId, setVideoId] = useState("");
  const [maxClips, setMaxClips] = useState(3); const [language, setLanguage] = useState(""); const [captionStyle, setCaptionStyle] = useState<CaptionStyle>("Bold");
  const [requestKey, setRequestKey] = useState<string | null>(null);
  const [acceptedJob, setAcceptedJob] = useState<Job | null>(null);
  const [autoEdit, setAutoEdit] = useState(false);
  const [clipProducer, setClipProducer] = useState(false);
  const [categoryPackage,setCategoryPackage]=useState<CategoryPackage|null>(null);
  const [packageFont,setPackageFont]=useState("Poppins");
  const [packageDuration,setPackageDuration]=useState("30_60");
  const [outputFormat, setOutputFormat] = useState<OutputFormat>("9:16");
  const [cropMode,setCropMode] = useState<"auto"|"center"|"fit"|"fit_blur"|"split">("auto");
  const [autoOptions, setAutoOptions] = useState<AIOptions>(() => ({...defaultAIOptions}));
  const sendingGeneration = useRef(false);
  const [url, setUrl] = useState(""); const [importAuthorized, setImportAuthorized] = useState(false);
  const importKey = useRef<string | null>(null); const importing = useRef(false);
  const selected = videoId || videos.find(isVideoProcessable)?.id || "";
  const selectedVideo = videos.find(video => video.id === selected);
  const sourceProcessable = !!selectedVideo && isVideoProcessable(selectedVideo);
  const terminal = (job: Job) => !isJobActive(job);
  const activeGeneration = (job: Job) => job.video_id === selected && job.scope === "clips" && !terminal(job);
  const acceptedState = jobs.find(job => job.id === acceptedJob?.id) || acceptedJob;
  const generationPending = jobs.some(activeGeneration) || (!!acceptedState && activeGeneration(acceptedState));
  const downloadPending = jobs.some(job => job.video_id === selected && job.scope === "download" && !terminal(job));
  const sourcePending = downloadPending || videos.find(video => video.id === selected)?.upload_complete === false;
  useEffect(() => {
    if (acceptedJob && jobs.some(job => job.id === acceptedJob.id && !isJobActive(job))) setAcceptedJob(null);
  }, [acceptedJob, jobs]);
  async function upload(event: FormEvent) {
    event.preventDefault(); if (!file || !authorized) return; setBusy("upload"); setError("");
    // Direct upload: the API only signs; the bytes go straight to storage (local or bucket).
    try { const result = await uploadVideo(project.id, file, onUploaded); onUploaded(result); setVideoId(result.id); setFile(null); setAuthorized(false); setRequestKey(null); }
    catch (cause) { setError((cause as Error).message); } finally { setBusy(""); }
  }
  async function generate() {
    if (!selected || !sourceProcessable || busy || generationPending || sourcePending || sendingGeneration.current) return;
    sendingGeneration.current = true; setBusy("generate"); setError("");
    const key = requestKey || crypto.randomUUID(); setRequestKey(key);
    try { const result = await api<Job>(`/v1/projects/${project.id}/processing-jobs`, { method: "POST", headers: { "Idempotency-Key": key }, body: JSON.stringify({ video_id: selected, pipeline: "clips", max_clips: maxClips, language: language || null, caption_style: captionStyle, ...(autoEdit ? {auto_edit_options: autoOptions} : {}), ...(clipProducer ? {clip_producer: true} : {}), ...(outputFormat !== "9:16" ? {output_format:outputFormat} : {}), ...(cropMode !== "auto" ? {crop_mode:cropMode} : {}), ...(categoryPackage&&autoEdit ? {category_package:{category:categoryPackage.category,overrides:{caption_style:captionStyle,font_family:packageFont,duration_preset:packageDuration,output_format:outputFormat,crop_mode:cropMode}}} : {}) }) }); setAcceptedJob(result); onJob(result); setRequestKey(null); }
    catch (cause) { setError((cause as Error).message); } finally { sendingGeneration.current = false; setBusy(""); }
  }
  async function importVideo(event: FormEvent) {
    event.preventDefault(); if (!url || !importAuthorized || busy || importing.current) return;
    importing.current = true; setBusy("import"); setError("");
    const key = importKey.current || crypto.randomUUID(); importKey.current = key;
    try {
      const result = await api<Job & {task_id: string; video: Video}>(`/v1/projects/${project.id}/video-imports`, {
        method: "POST", headers: {"Idempotency-Key": key}, body: JSON.stringify({url: url.trim(), authorized: true}),
      });
      onUploaded(result.video); onJob(result); setVideoId(result.video.id);
      setUrl(""); setImportAuthorized(false); importKey.current = null;
    } catch (cause) {setError((cause as Error).message);}
    finally {importing.current = false; setBusy("");}
  }
  return <section className="panel upload-panel"><div className="section-heading"><div><span className="eyebrow">01 · SUA MATÉRIA-PRIMA</span><h2>Adicione seu vídeo</h2></div><span className="pill">Upload local</span></div>
    <form onSubmit={upload}><label className="drop-area" htmlFor="source-video"><span className="upload-icon"><Icon name="upload" size={26}/></span><strong>{file ? file.name : "Escolha um vídeo para começar"}</strong><span>{file ? `${(file.size / 1024 / 1024).toFixed(1)} MB · pronto para upload` : "MP4, MOV ou WebM · arquivo próprio ou autorizado"}</span><input id="source-video" type="file" accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm" onChange={event => setFile(event.target.files?.[0] || null)} disabled={!!busy}/></label>
      <label className="checkbox-row"><input type="checkbox" checked={authorized} onChange={event => setAuthorized(event.target.checked)}/>Tenho autorização para processar este vídeo.</label><button className="button secondary wide" disabled={!file || !authorized || !!busy}>{busy === "upload" ? "Enviando vídeo…" : "Enviar vídeo"}<Icon name="upload" size={17}/></button>
    </form><div className="panel-divider"/>
    <form onSubmit={importVideo}><label htmlFor="video-url">Importar por link</label>
      <input id="video-url" type="url" placeholder="https://www.youtube.com/watch?v=…" value={url} maxLength={2048} disabled={!!busy} onChange={event => {setUrl(event.target.value); importKey.current = null;}}/>
      <label className="checkbox-row"><input type="checkbox" checked={importAuthorized} disabled={!!busy} onChange={event => setImportAuthorized(event.target.checked)}/>Tenho autorização para baixar e processar este vídeo.</label>
      <button className="button secondary wide" disabled={!url.trim() || !importAuthorized || !!busy}>{busy === "import" ? "Solicitando download…" : "Importar"}<Icon name="download" size={17}/></button>
      <p className="muted micro">Links públicos do YouTube e Vimeo. O download aparece no painel de jobs.</p>
    </form>{sourcePending && <p role="status" className="notice">Baixando vídeo… Aguarde a importação antes de gerar cortes.</p>}<div className="panel-divider"/>
    <label htmlFor="processing-video">Vídeo a processar</label><select id="processing-video" value={selected} onChange={event => { setVideoId(event.target.value); setRequestKey(null); }} disabled={!!busy || !videos.length}><option value="" disabled>Envie um vídeo primeiro</option>{videos.map((video,index) => <option value={video.id} key={video.id} disabled={!isVideoProcessable(video)}>Vídeo {index + 1} · {videoProcessingLabel(video)}</option>)}</select>
    {onDeleteVideo && selected && <button type="button" className="button secondary small" disabled={!!busy} onClick={()=>{const video=videos.find(v=>v.id===selected);if(video) onDeleteVideo(video);}}>Prévia de exclusão do vídeo</button>}
    <div className="field-grid"><div><label htmlFor="max-clips">Quantidade máxima</label><select id="max-clips" value={maxClips} onChange={event => {setMaxClips(Number(event.target.value)); setRequestKey(null);}}>{[1,2,3,4,5,6,7,8,9,10].map(value => <option key={value} value={value}>{value} {value === 1 ? "corte" : "cortes"}</option>)}</select></div><div><label htmlFor="speech-language">Idioma da fala</label><select id="speech-language" value={language} onChange={event => {setLanguage(event.target.value); setRequestKey(null);}}><option value="">Detectar</option><option value="pt">Português</option><option value="en">Inglês</option><option value="es">Espanhol</option></select></div></div>
    <label htmlFor="caption-style">Estilo das legendas</label><select id="caption-style" value={captionStyle} onChange={event => {setCaptionStyle(event.target.value as CaptionStyle); setRequestKey(null);}}>{captionStyles.map(value => <option key={value}>{value}</option>)}</select>
    <CategoryPackagePicker value={categoryPackage?.category??""} disabled={!!busy||generationPending} onSelect={value=>{setCategoryPackage(value);setRequestKey(null);if(value){setCaptionStyle(value.settings.caption_style);setOutputFormat(value.settings.output_format);setCropMode(value.settings.crop_mode);setPackageFont(value.settings.font_family);setPackageDuration(value.settings.duration_preset);setAutoOptions(value.options);setAutoEdit(true);}}}/>
    {categoryPackage&&autoEdit&&<div className="field-grid"><div><label htmlFor="package-font">Fonte do pacote</label><select id="package-font" value={packageFont} disabled={!!busy||generationPending} onChange={event=>{setPackageFont(event.target.value);setRequestKey(null);}}>{["DejaVu Sans","Poppins","Poppins Black","Anton","Bebas Neue"].map(font=><option key={font}>{font}</option>)}</select></div><div><label htmlFor="package-duration">Duração do pacote</label><select id="package-duration" value={packageDuration} disabled={!!busy||generationPending} onChange={event=>{setPackageDuration(event.target.value);setRequestKey(null);}}><option value="15_30">15–30 segundos</option><option value="30_60">30–60 segundos</option><option value="60_90">60–90 segundos</option><option value="auto">Automática</option></select></div></div>}
    <OutputControls format={outputFormat} mode={cropMode} onFormat={value=>{setOutputFormat(value);setRequestKey(null);}} onMode={value=>{setCropMode(value);setRequestKey(null);}} idPrefix="generation" disabled={!!busy || generationPending}/>
    <label className="checkbox-row"><input type="checkbox" checked={clipProducer} disabled={!!busy || generationPending} onChange={event => {setClipProducer(event.target.checked); setRequestKey(null);}}/>Selecionar cortes por tópicos com o Ollama local.</label>
    {clipProducer && <p className="muted micro">Avalia o potencial editorial e sugere título, gancho e hashtags. Pode demorar mais. Se a IA estiver indisponível, a seleção segue as regras atuais.</p>}
    <label className="checkbox-row"><input type="checkbox" checked={autoEdit} disabled={!!busy || generationPending} onChange={event => {setAutoEdit(event.target.checked); setRequestKey(null);}}/>Editar os cortes automaticamente após a geração.</label>
    {autoEdit && <>
      <div className="field-grid">
        <div><label htmlFor="auto-edit-category">Categoria da edição automática</label><select id="auto-edit-category" value={autoOptions.category ?? ""} disabled={!!busy || generationPending} onChange={event => {setAutoOptions(options => ({...options, category: event.target.value || null}));setCategoryPackage(null);setRequestKey(null);}}><option value="">Detectar automaticamente</option>{Object.entries(categories).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></div>
        <div><label htmlFor="auto-edit-intensity">Modo da edição automática</label><select id="auto-edit-intensity" value={autoOptions.intensity} disabled={!!busy || generationPending} onChange={event => {setAutoOptions(options => ({...options, intensity: event.target.value as AIOptions["intensity"]}));setRequestKey(null);}}><option value="natural">Natural</option><option value="professional">Profissional</option><option value="dynamic">Dinâmico</option><option value="high_energy">Alta energia</option></select></div>
      </div>
      <div className="ai-toggles">{automaticEditToggles.map(([option, label]) => <label key={option} className="ai-check"><input type="checkbox" checked={!!autoOptions[option]} disabled={!!busy || generationPending || (option === "caption_emphasis" && !autoOptions.captions)} onChange={event => {setAutoOptions(options => ({...options, [option]: event.target.checked}));setRequestKey(null);}}/>{label}</label>)}</div>
      <p className="muted micro">Imagens e música automáticas usam recursos próprios autorizados deste projeto. O áudio só é ajustado quando as medições permitem; amostras insuficientes preservam o som original.</p>
      <p className="muted micro">Cada corte recebe uma nova revisão pelo Director e pelo revisor técnico. O original permanece disponível. Os efeitos dependem de trechos elegíveis; os sons locais são discretos. Imagens e sons próprios podem ser adicionados no editor.</p>
    </>}
    {error && <div role="alert" className="notice error">{error}</div>}{generationPending && <p role="status" className="notice">{jobs.some(job=>job.video_id===selected && isAutoEditing(job) && job.status==="COMPLETED") ? "Os cortes foram gerados. Aguarde as revisões automáticas antes de gerar novamente." : "Este vídeo já tem uma geração de cortes na fila ou em andamento. Aguarde a conclusão para gerar novamente."}</p>}<button type="button" className="button primary wide generate-button" onClick={generate} disabled={!selected || !sourceProcessable || !!busy || generationPending || sourcePending}>{busy === "generate" ? "Criando job…" : autoEdit ? "Gerar e editar automaticamente" : "Gerar cortes"}<Icon name="spark"/></button><p className="muted micro">Preparação, transcrição, análise e renderização. A quantidade depende dos trechos elegíveis encontrados.</p>
  </section>;
}
