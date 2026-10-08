"use client";
import { memo, useCallback, useEffect, useState } from "react";
import { subscribeProject } from "@/lib/realtime";
import { EditorPlayer } from "./editor-player";
import { api, contentUrl, seconds } from "@/lib/api";
import { normalizeClip, normalizeRevision, revisionPayload, trimCaptions, validateRevision } from "@/lib/revisions";
import { captionStyles, type Caption, type CaptionStyle, type Clip, type Job, type Revision } from "@/lib/types";
import { Icon } from "./icons";
import { useDialog } from "./use-dialog";
import { MusicPanel } from "./music-panel";
import { PacingPanel } from "./pacing-panel";
import { RenderSummary } from "./render-summary";
import { AIEditingPanel } from "./ai-editing-panel";
import { AdvancedEditorPanel } from "./advanced-editor-panel";
import { EditingModeContext, EditingModeSelector, useEditingModes } from "./editing-mode";
import { EditorControlsPanel } from "./editor-controls-panel";
import { HistoryPanel } from "./history-panel";
import { PreviewPanel } from "./preview-panel";
import { SmartCut } from "./smart-cut";
import {OutputControls} from "./output-controls";
import {CaptionStylePreview} from "./caption-style-preview";
import {captionFonts, type CaptionFont} from "@/lib/types";

export const ClipEditor = memo(function ClipEditor({ initial, onClose, onSaved, onJob }: { initial: Clip; onClose: () => void; onSaved: (clip: Clip) => void; onJob: (job: Job) => void }) {
  const dialog = useDialog(onClose);
  const editingModes = useEditingModes();
  const [clip, setClip] = useState(() => normalizeClip(initial)); const [document, setDocument] = useState<Revision>(() => normalizeRevision(initial.document));
  const [latestRevision, setLatestRevision] = useState(initial.revision);
  const [lastRendered, setLastRendered] = useState(initial.artifacts.length ? initial : null);
  const [busy, setBusy] = useState(""); const [error, setError] = useState(""); const [notice, setNotice] = useState("");
  const [musicBusy, setMusicBusy] = useState(false); const [musicValidation, setMusicValidation] = useState<string | null>(null);
  const [aiBusy, setAiBusy] = useState(false), [toolBusy, setToolBusy] = useState(false);
  const automation = aiBusy || toolBusy;
  const [render, setRender] = useState<{job: Job; revision: number} | null>(null);
  const [renderKey, setRenderKey] = useState<{revision: number; key: string} | null>(null);
  const dirty = JSON.stringify(document) !== JSON.stringify(clip.document);
  const validation = validateRevision(document, clip.source_duration_us) || musicValidation;
  const artifact = lastRendered?.artifacts.at(-1);
  const toolsBlocked = dirty ? "Salve as alterações antes de usar estas ferramentas." : clip.revision !== latestRevision ? "Abra a revisão atual para usar estas ferramentas." : render ? "Aguarde a renderização em andamento." : busy || musicBusy || aiBusy ? "Aguarde a ação em andamento." : null;
  const aiSaved = useCallback((value: Clip) => {
    const result = normalizeClip(value);
    setClip(result); setDocument(structuredClone(result.document)); setLatestRevision(result.revision);
    if (result.artifacts.length) setLastRendered(result);
    setRenderKey(null); onSaved(result); setNotice(`Edição da revisão ${result.revision} pronta. Revise as decisões e exporte o MP4.`);
  }, [onSaved]);
  const restored = useCallback((value: Clip) => {
    setClip(value); setDocument(structuredClone(value.document)); setLatestRevision(value.revision);
    if (value.artifacts.length) setLastRendered(value);
    setRenderKey(null); onSaved(value);
    setNotice(value.history?.restores ? `Revisão ${value.revision} restaura o estado da revisão ${value.history.restores}. Renderize para gerar o MP4.` : `Revisão ${value.revision} pronta. Renderize para gerar o MP4.`);
  }, [onSaved]);
  function field<Key extends keyof Revision>(key: Key, value: Revision[Key]) { setDocument(previous => ({ ...previous, [key]: value })); setNotice(""); }
  function trim(key: "start_us" | "end_us", value: number) {
    const start = key === "start_us" ? value : document.start_us;
    const end = key === "end_us" ? value : document.end_us;
    setDocument(previous => ({ ...previous, [key]: value, captions: trimCaptions(previous.captions, start, end) }));
    setNotice("Legendas manuais parcialmente fora do novo trecho são removidas; os tempos das demais são preservados.");
  }
  async function loadRevision(revision?: number) {
    setBusy("load"); setError(""); setNotice("");
    try {
      const result = normalizeClip(await api<Clip>(`/v1/clips/${clip.id}${revision ? `/revisions/${revision}` : ""}`));
      setClip(result); setDocument(structuredClone(result.document)); setRenderKey(null);
      if (!revision) setLatestRevision(result.revision);
      if (result.artifacts.length) setLastRendered(result);
    } catch (cause) { setError((cause as Error).message); } finally { setBusy(""); }
  }
  async function save() {
    if (validation) { setError(validation); return; } setBusy("save"); setError(""); setNotice("");
    try {
      const result = normalizeClip(await api<Clip>(`/v1/clips/${clip.id}`, { method: "PATCH", body: JSON.stringify(revisionPayload(clip, document, latestRevision)) }));
      setClip(result); setLatestRevision(result.revision); setDocument(structuredClone(result.document)); setRenderKey(null); onSaved(result);
      setNotice(`Revisão ${result.revision} salva. Renderize para gerar o novo MP4. Os arquivos anteriores continuam disponíveis.`);
    } catch (cause) { setError((cause as Error).message); } finally { setBusy(""); }
  }
  async function rerender() {
    setBusy("render"); setError(""); setNotice("");
    const key = renderKey?.revision === clip.revision ? renderKey.key : crypto.randomUUID(); setRenderKey({revision: clip.revision, key});
    try {
      const accepted = await api<Pick<Job,"id"|"status"|"scope">>(`/v1/clips/${clip.id}/renders?revision=${clip.revision}`, { method: "POST", headers: {"Idempotency-Key": key} });
      const job = await api<Job>(`/v1/jobs/${accepted.id}`);
      setRender({job, revision: clip.revision}); onJob(job); setRenderKey(null); setNotice("Renderização na fila. O último MP4 continua disponível enquanto a nova versão é preparada.");
    } catch (cause) { setError((cause as Error).message); } finally { setBusy(""); }
  }
  async function editCaptions() {
    setBusy("captions"); setError("");
    try {
      const source = await api<{segments: Array<{start_us: number; end_us: number; text: string; words: Caption[]}>}>(`/v1/jobs/${clip.job_id}/transcript`);
      const captions = source.segments.flatMap(segment => segment.words.length ? segment.words : [{start_us: segment.start_us, end_us: segment.end_us, text: segment.text, timestamp_source: "asr_segment"}]);
      field("captions", trimCaptions(captions, document.start_us, document.end_us));
      setNotice("Tempos observados da transcrição carregados. Ao salvar, as legendas editadas passam a ser manuais.");
    } catch (cause) { setError((cause as Error).message); } finally { setBusy(""); }
  }
  useEffect(() => {
    if (!render) return;
    const controller = new AbortController(); let checking = false;
    async function poll() {
      if (checking || controller.signal.aborted) return; checking = true;
      try {
        const job = await api<Job>(`/v1/jobs/${render!.job.id}`, { signal: controller.signal });
        if (job.status === "COMPLETED") {
          // Fetch everything before clearing `render`: that ends this effect and aborts its requests.
          const result = normalizeClip(await api<Clip>(`/v1/clips/${initial.id}/revisions/${render!.revision}`, { signal: controller.signal }));
          const latest = normalizeClip(await api<Clip>(`/v1/clips/${initial.id}`, { signal: controller.signal }));
          setClip(result); if (result.artifacts.length) setLastRendered(result); setRender(null);
          onSaved(latest); setNotice(`MP4 da revisão ${result.revision} pronto para exportar.`); return;
        }
        if (job.status === "FAILED") { setError(job.error?.message || "A nova renderização falhou. O MP4 anterior foi preservado."); setRender(null); return; }
      } catch (cause) { if (controller.signal.aborted) return; setError((cause as Error).message); }
      finally {checking = false;}
    }
    void poll(); const unsubscribe = subscribeProject(initial.project_id, resources => {if (resources.includes("jobs")) void poll();});
    return () => {controller.abort(); unsubscribe();};
  // Callbacks are intentionally a snapshot for the immutable render revision.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [render?.job.id]);
  return <EditingModeContext.Provider value={editingModes.mode}><div className="modal-backdrop editor-backdrop"><section {...dialog} className="modal editor-modal" role="dialog" aria-modal="true" aria-labelledby="editor-heading"><div className="modal-header"><div><span className="eyebrow">SEU CORTE, SUA DIREÇÃO</span><h2 id="editor-heading">Editor de corte <span className="muted">· v{clip.revision}</span></h2></div><button className="icon-button" onClick={onClose} aria-label="Fechar editor"><Icon name="close"/></button></div>
    <div className="editor-body"><div className="editor-preview-pane"><div className="editor-video">{artifact ? <EditorPlayer key={artifact.id} src={contentUrl(artifact.content_url)}/> : <div className="preview-empty"><Icon name="film" size={40}/><p>Nenhum MP4 disponível.</p></div>}</div><p className="muted micro">{lastRendered ? `MP4 salvo da revisão ${lastRendered.revision}.` : "A revisão ainda não foi renderizada."} Alterações serão aplicadas ao gerar um novo MP4.</p>
      <RenderSummary artifact={artifact}/><div className="editor-version"><label htmlFor="revision-number">Abrir revisão</label><select id="revision-number" value={clip.revision} disabled={!!busy || musicBusy || !!render || automation} onChange={event => void loadRevision(Number(event.target.value))}>{Array.from({length: latestRevision}, (_, index) => <option key={index + 1} value={index + 1}>Revisão {index + 1}{index + 1 === latestRevision ? " · atual" : " · preservada"}</option>)}</select><button className="button subtle" onClick={() => void loadRevision()} disabled={!!busy || musicBusy || !!render || automation}>Recarregar atual</button></div>
      {artifact && <a className="button secondary wide" href={contentUrl(artifact.content_url)} download><Icon name="download"/>Exportar MP4 v{lastRendered!.revision}</a>}<p className="score-note">Clip Score {clip.score ?? "—"} · cobertura {Math.round(clip.coverage * 100)}%. Avaliação da seleção original; edição não recalcula o score.</p>
    </div><div className="editor-controls"><EditingModeSelector options={editingModes.options} mode={editingModes.mode} onChange={editingModes.choose}/><fieldset disabled={!!busy || musicBusy || automation}><legend>Trecho na fonte original</legend><div className="field-grid"><div><label htmlFor="trim-start">Início (s)</label><input id="trim-start" type="number" step="0.01" min="0" max={clip.source_duration_us / 1_000_000} value={seconds(document.start_us)} onChange={event => trim("start_us", Math.round(Number(event.target.value) * 1_000_000))}/></div><div><label htmlFor="trim-end">Fim (s)</label><input id="trim-end" type="number" step="0.01" min="0" max={clip.source_duration_us / 1_000_000} value={seconds(document.end_us)} onChange={event => trim("end_us", Math.round(Number(event.target.value) * 1_000_000))}/></div></div><p className="muted micro">Fonte: {seconds(clip.source_duration_us)} s · trecho: {seconds(document.end_us - document.start_us)} s</p><SmartCut clipId={clip.id} startUs={document.start_us} endUs={document.end_us} disabled={!!busy || musicBusy || automation} onApply={(start, end) => {setDocument(previous => ({...previous, start_us: start, end_us: end, captions: trimCaptions(previous.captions, start, end)})); setNotice("Limites sugeridos aplicados. Salve para criar a nova revisão.");}}/></fieldset>
      <fieldset disabled={!!busy || musicBusy || automation}><legend>Enquadramento e áudio</legend><OutputControls format={document.output_format || "9:16"} mode={document.crop_mode} onFormat={value=>field("output_format",value)} onMode={value=>field("crop_mode",value)} idPrefix="edit"/><div className="field-grid"><div><label htmlFor="zoom">Zoom · {document.zoom.toFixed(2)}×</label><input id="zoom" type="range" min="1" max="2" step="0.05" value={document.zoom} onChange={event => field("zoom", Number(event.target.value))}/></div><div><label htmlFor="volume">Volume · {Math.round(document.volume * 100)}%</label><input id="volume" type="range" min="0" max="2" step="0.05" value={document.volume} onChange={event => field("volume", Number(event.target.value))}/></div></div><div className="field-grid"><div><label htmlFor="crop-x">Centro horizontal (0–1)</label><input id="crop-x" type="number" min="0" max="1" step="0.05" value={document.crop_x ?? ""} placeholder="Automático" onChange={event => field("crop_x", event.target.value === "" ? null : Number(event.target.value))}/></div><div><label htmlFor="crop-y">Centro vertical (0–1)</label><input id="crop-y" type="number" min="0" max="1" step="0.05" value={document.crop_y ?? ""} placeholder="Automático" onChange={event => field("crop_y", event.target.value === "" ? null : Number(event.target.value))}/></div></div></fieldset>
      <AIEditingPanel clip={clip} disabled={!!busy || musicBusy || toolBusy || !!render || dirty || clip.revision !== latestRevision} onSaved={aiSaved} onJob={onJob} onBusy={setAiBusy}/>
      <MusicPanel projectId={clip.project_id} document={document} onChange={field} disabled={!!busy || !!render || automation} onBusyChange={setMusicBusy} onValidationChange={setMusicValidation}/>
      <PacingPanel document={document} onChange={field} disabled={!!busy || musicBusy || !!render || automation}/>
      {editingModes.mode !== "normal" && <AdvancedEditorPanel value={document.advanced} onChange={value=>field("advanced",value)} disabled={!!busy || musicBusy || !!render || automation} artifact={artifact} clipId={clip.id} renderedRevision={lastRendered?.revision}/>}
      <EditorControlsPanel document={document} onChange={value=>field("editor",value)} disabled={!!busy || musicBusy || !!render || automation}/>
      <HistoryPanel clip={clip} latestRevision={latestRevision} blocked={toolsBlocked} onRestored={restored}/>
      <PreviewPanel clip={clip} latestRevision={latestRevision} document={document} blocked={toolsBlocked} onJob={onJob} onRevision={restored} onBusy={setToolBusy}/>
      <fieldset disabled={!!busy || musicBusy || automation}><legend>Legendas</legend><label htmlFor="caption-font">Família da fonte</label><select id="caption-font" value={document.font_family || ""} onChange={event=>field("font_family",(event.target.value || null) as CaptionFont|null)}><option value="">Fonte do estilo</option>{captionFonts.map(font=><option key={font}>{font}</option>)}</select><CaptionStylePreview document={document}/><div className="field-grid"><div><label htmlFor="edit-caption-style">Estilo</label><select id="edit-caption-style" value={document.caption_style} onChange={event => field("caption_style", event.target.value as CaptionStyle)}>{captionStyles.map(style => <option key={style}>{style}</option>)}</select></div><div><label htmlFor="font-size">Fonte (px)</label><input id="font-size" type="number" min="28" max="100" value={document.font_size} onChange={event => field("font_size", Number(event.target.value))}/></div></div><div className="field-grid"><div><label htmlFor="caption-x">Posição horizontal (0.1–0.9)</label><input id="caption-x" type="number" min="0.1" max="0.9" step="0.05" value={document.caption_x} onChange={event => field("caption_x", Number(event.target.value))}/></div><div><label htmlFor="caption-y">Posição vertical (0.1–0.9)</label><input id="caption-y" type="number" min="0.1" max="0.9" step="0.05" value={document.caption_y} onChange={event => field("caption_y", Number(event.target.value))}/></div></div><label htmlFor="max-words">Palavras por legenda</label><input id="max-words" type="number" min="1" max="12" value={document.max_words} onChange={event => field("max_words", Number(event.target.value))}/>
        <div className="caption-tools">{document.captions === null ? <button className="button subtle" onClick={() => void editCaptions()}>Editar texto da transcrição</button> : <button className="button subtle" onClick={() => field("captions", null)}>Usar transcrição original</button>}<button className="button subtle" onClick={() => field("captions", [])}>Sem legendas</button></div>
        {document.captions !== null && <div className="caption-list" aria-label="Legendas manuais">{document.captions.length === 0 ? <p className="muted micro">Esta revisão será renderizada sem legendas.</p> : document.captions.map((caption,index) => <label key={index} className="caption-row"><span>{seconds(caption.start_us)} – {seconds(caption.end_us)} s</span><input aria-label={`Texto da legenda ${index + 1}`} value={caption.text} maxLength={500} onChange={event => field("captions", document.captions!.map((item, itemIndex) => itemIndex === index ? {...item, text: event.target.value, timestamp_source: "manual"} : item))}/></label>)}</div>}
      </fieldset></div></div>
    <div className="editor-footer">{validation && <p role="alert" className="notice error">{validation}</p>}{error && <p role="alert" className="notice error">{error}</p>}{notice && <p role="status" className="notice">{notice}</p>}<div className="editor-footer-actions"><span className="muted micro">{dirty ? "Alterações ainda não salvas" : `Revisão ${clip.revision} salva`}{render ? " · renderização em andamento" : ""}</span><div><button className="button secondary" onClick={save} disabled={!!busy || musicBusy || automation || !dirty || !!validation || !!render}>{busy === "save" ? "Salvando…" : "Salvar nova revisão"}</button><button className="button primary" onClick={rerender} disabled={!!busy || musicBusy || automation || dirty || !!validation || !!render}>{busy === "render" ? "Criando job…" : "Renderizar revisão"}<Icon name="play" size={16}/></button></div></div></div>
  </section></div></EditingModeContext.Provider>;
});
