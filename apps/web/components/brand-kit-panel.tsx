"use client";
import { useEffect, useRef, useState } from "react";
import { api, durationLabel } from "@/lib/api";
import { formatBytes } from "@/lib/storage";
import { captionStyles, type AssetLibrary, type BrandKit, type CaptionStyle, type LibraryAsset, type MotionStatus, type Watermark } from "@/lib/types";
import { Icon } from "./icons";
import { useDialog } from "./use-dialog";

export const brandDefaults: BrandKit = {version: "brand-kit-v1", name: "Minha marca", text_color: "#FFFFFF", highlight_color: "#FFD43B", outline_color: "#101010", accent_color: "#7C5CFF", caption_preset: null, font: "DejaVu Sans", logo_asset_id: null, watermark: null, lower_third: null, intro_asset_id: null, outro_asset_id: null};
const licenses: Array<[string, string]> = [["owned", "Próprio"], ["cc0", "CC0 · domínio público"], ["cc_by", "CC BY · com atribuição"], ["licensed", "Licenciado"]];
const typeLabels: Record<string, string> = {logo: "Logo", watermark: "Marca d’água", overlay: "Overlay", image: "Imagem", video: "Vídeo", sfx: "Efeito sonoro", music: "Música", font: "Fonte", template: "Template", lut: "LUT"};
const colorLabels: Array<[keyof Pick<BrandKit, "text_color" | "highlight_color" | "outline_color" | "accent_color">, string]> = [["text_color", "Texto"], ["highlight_color", "Destaque"], ["outline_color", "Contorno"], ["accent_color", "Acento"]];
const positions: Array<[Watermark["position"], string]> = [["top_right", "Superior direito"], ["top_left", "Superior esquerdo"], ["bottom_right", "Inferior direito"], ["bottom_left", "Inferior esquerdo"]];
const plain = (value: string) => value.trim().length > 0 && !/[\u0000-\u001f{}<>\\]/.test(value);

export function validateBrandKit(kit: BrandKit): string | null {
  if (!plain(kit.name) || kit.name.length > 60) return "Informe um nome de marca de até 60 caracteres, sem marcação.";
  if (colorLabels.some(([key]) => !/^#[0-9A-Fa-f]{6}$/.test(kit[key]))) return "Use cores no formato #RRGGBB.";
  if (kit.lower_third && (!plain(kit.lower_third.title) || kit.lower_third.title.length > 60 || (kit.lower_third.subtitle != null && (kit.lower_third.subtitle.length > 60 || (kit.lower_third.subtitle !== "" && !plain(kit.lower_third.subtitle)))))) return "O lower third precisa de título e subtítulo simples, até 60 caracteres.";
  if (kit.intro_asset_id && kit.intro_asset_id === kit.outro_asset_id) return "Intro e outro precisam ser vídeos diferentes.";
  return null;
}

export function motionHint(motion: MotionStatus | null, style: "static" | "animated"): string {
  if (style === "static") return motion?.available ? "Versão estática desenhada pelo FFmpeg. A versão animada com HyperFrames está disponível nesta instalação." : "Versão estática desenhada pelo FFmpeg.";
  if (!motion?.enabled) return "A animação com HyperFrames está desativada nesta instalação; o render usa o lower third estático.";
  if (!motion.online || !motion.available) return "O worker de animação está offline; o render usa o lower third estático até ele voltar.";
  return "Animado pelo HyperFrames no worker de animação. Se ele falhar ou demorar, o render usa o lower third estático.";
}

/** Project brand kit, owned brand images with declared license, and the unified asset library. */
export function BrandKitPanel({projectId, projectTitle, onClose}: {projectId: string; projectTitle: string; onClose: () => void}) {
  const dialog = useDialog(onClose);
  const [draft, setDraft] = useState<BrandKit>(brandDefaults), [saved, setSaved] = useState(false);
  const [library, setLibrary] = useState<AssetLibrary | null>(null);
  const [motion, setMotion] = useState<MotionStatus | null>(null);
  const [busy, setBusy] = useState(true), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [upload, setUpload] = useState({asset_type: "logo", license: "owned", author: "", origin: "", tags: "", authorized: false});
  const file = useRef<HTMLInputElement>(null), uploadKey = useRef<string | null>(null);
  async function load(signal?: AbortSignal) {
    const [kit, assets] = await Promise.all([
      api<{brand_kit: BrandKit | null}>(`/v1/projects/${projectId}/brand-kit`, {signal}),
      api<AssetLibrary>(`/v1/projects/${projectId}/asset-library`, {signal}),
    ]);
    if (signal?.aborted) return;
    setDraft(kit.brand_kit ? {...brandDefaults, ...kit.brand_kit} : brandDefaults); setSaved(!!kit.brand_kit); setLibrary(assets);
  }
  useEffect(() => {
    // Optional: an unknown or failed status keeps the static (FFmpeg) lower third only.
    const controller = new AbortController();
    api<MotionStatus>("/v1/system/motion", {signal: controller.signal})
      .then(status => {if (!controller.signal.aborted && status?.version === "motion-status-v1") setMotion(status);})
      .catch(() => undefined);
    return () => controller.abort();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal).catch(cause => {if (!controller.signal.aborted) setError((cause as Error).message);}).finally(() => {if (!controller.signal.aborted) setBusy(false);});
    return () => controller.abort();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);
  async function run(action: () => Promise<void>) {
    setBusy(true); setError(""); setNotice("");
    try {await action();} catch (cause) {setError((cause as Error).message);} finally {setBusy(false);}
  }
  const validation = validateBrandKit(draft);
  const save = () => run(async () => {
    const body = {...draft, lower_third: draft.lower_third ? {...draft.lower_third, subtitle: draft.lower_third.subtitle || null} : null};
    const result = await api<{brand_kit: BrandKit}>(`/v1/projects/${projectId}/brand-kit`, {method: "PUT", body: JSON.stringify(body)});
    setDraft({...brandDefaults, ...result.brand_kit}); setSaved(true); setNotice("Brand Kit salvo. Ative “Aplicar o Brand Kit do projeto” no editor para usar na próxima renderização.");
  });
  const remove = () => run(async () => {
    await api(`/v1/projects/${projectId}/brand-kit`, {method: "DELETE"});
    setDraft(brandDefaults); setSaved(false); setNotice("Brand Kit removido. As imagens enviadas continuam na biblioteca.");
  });
  const send = () => run(async () => {
    const selected = file.current?.files?.[0];
    if (!selected) throw new Error("Escolha uma imagem PNG ou JPEG.");
    const form = new FormData();
    form.append("file", selected); for (const [key, value] of Object.entries(upload)) form.append(key, String(value));
    uploadKey.current ??= crypto.randomUUID();
    const asset = await api<LibraryAsset>(`/v1/projects/${projectId}/brand-assets`, {method: "POST", headers: {"Idempotency-Key": uploadKey.current}, body: form});
    uploadKey.current = null; if (file.current) file.current.value = "";
    setUpload(previous => ({...previous, authorized: false}));
    await load(); setNotice(`${typeLabels[asset.type] ?? "Imagem"} adicionada com licença registrada.`);
  });
  const images = library?.assets.filter(item => ["logo", "watermark", "overlay"].includes(item.type)) ?? [];
  const clips = library?.assets.filter(item => item.type === "video" && (item.duration_us ?? 0) >= 500_000 && (item.duration_us ?? 0) <= 10_000_000) ?? [];
  const imageOptions = images.map(item => <option key={item.id} value={item.id}>{typeLabels[item.type]} · {item.author ?? "autor não informado"}{item.width ? ` · ${item.width}×${item.height}` : ""}</option>);
  const clipOptions = clips.map(item => <option key={item.id} value={item.id}>{item.origin ?? "Vídeo"} · {durationLabel(item.duration_us ?? 0)}</option>);
  const field = <Key extends keyof BrandKit>(key: Key, value: BrandKit[Key]) => {setDraft(previous => ({...previous, [key]: value})); setNotice("");};
  return <div className="modal-backdrop"><section {...dialog} role="dialog" aria-modal="true" aria-labelledby="brand-title" className="modal storage-modal">
    <div className="modal-header"><div><span className="eyebrow">{projectTitle}</span><h2 id="brand-title">Marca e biblioteca</h2></div><button className="icon-button" onClick={onClose} aria-label="Fechar marca e biblioteca"><Icon name="close"/></button></div>
    {busy && <p role="status" className="micro">Carregando…</p>}
    {error && <p role="alert" className="notice error">{error}</p>}{notice && <p role="status" className="notice">{notice}</p>}
    <fieldset disabled={busy}><legend>Brand Kit {saved ? "· salvo" : "· não configurado"}</legend>
      <label>Nome da marca<input value={draft.name} maxLength={60} onChange={event => field("name", event.target.value)}/></label>
      <div className="field-grid">{colorLabels.map(([key, label]) => <label key={key}>{`Cor: ${label.toLowerCase()}`}<input type="color" value={draft[key]} onChange={event => field(key, event.target.value.toUpperCase())}/></label>)}</div>
      <div className="field-grid"><label>Estilo de legenda<select value={draft.caption_preset ?? ""} onChange={event => field("caption_preset", (event.target.value || null) as CaptionStyle | null)}><option value="">Manter o estilo da revisão</option>{captionStyles.map(style => <option key={style}>{style}</option>)}</select></label>
        <label>Fonte<select value={draft.font} onChange={event => field("font", event.target.value as BrandKit["font"])}>{["DejaVu Sans","DejaVu Sans Bold","Poppins","Poppins Black","Anton","Bebas Neue"].map(font=><option key={font}>{font}</option>)}</select></label></div>
      <p className="muted micro">Somente fontes empacotadas e verificadas são renderizadas; envio de fontes não é aceito por segurança.</p>
      <label>Logo<select value={draft.logo_asset_id ?? ""} onChange={event => field("logo_asset_id", event.target.value || null)}><option value="">Sem logo</option>{imageOptions}</select></label>
      <label>Marca d’água<select value={draft.watermark?.asset_id ?? ""} onChange={event => field("watermark", event.target.value ? {position: "top_right", opacity: 0.7, scale: 0.14, ...draft.watermark, asset_id: event.target.value} : null)}><option value="">Sem marca d’água</option>{imageOptions}</select></label>
      {draft.watermark && <div className="field-grid"><label>Posição<select value={draft.watermark.position} onChange={event => field("watermark", {...draft.watermark!, position: event.target.value as Watermark["position"]})}>{positions.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
        <label>Opacidade · {Math.round(draft.watermark.opacity * 100)}%<input type="range" min="0.2" max="1" step="0.05" value={draft.watermark.opacity} onChange={event => field("watermark", {...draft.watermark!, opacity: Number(event.target.value)})}/></label>
        <label>Tamanho · {Math.round(draft.watermark.scale * 100)}% da largura<input type="range" min="0.06" max="0.25" step="0.01" value={draft.watermark.scale} onChange={event => field("watermark", {...draft.watermark!, scale: Number(event.target.value)})}/></label></div>}
      <label className="checkbox-row"><input type="checkbox" checked={draft.lower_third !== null} onChange={event => field("lower_third", event.target.checked ? {title: draft.name, subtitle: null, duration_s: 4, style: "static"} : null)}/>Lower third no início</label>
      {draft.lower_third && <div className="field-grid"><label>Título do lower third<input maxLength={60} value={draft.lower_third.title} onChange={event => field("lower_third", {...draft.lower_third!, title: event.target.value})}/></label><label>Subtítulo<input maxLength={60} value={draft.lower_third.subtitle ?? ""} onChange={event => field("lower_third", {...draft.lower_third!, subtitle: event.target.value || null})}/></label><label>Duração (s)<input type="number" min="2" max="6" step="0.5" value={draft.lower_third.duration_s} onChange={event => field("lower_third", {...draft.lower_third!, duration_s: Number(event.target.value)})}/></label><label>Animação do lower third<select value={draft.lower_third.style ?? "static"} onChange={event => field("lower_third", {...draft.lower_third!, style: event.target.value as "static" | "animated"})}><option value="static">Estático (FFmpeg)</option><option value="animated" disabled={!motion?.enabled && draft.lower_third.style !== "animated"}>Animado (HyperFrames)</option></select></label></div>}
      {draft.lower_third && <p className="muted micro" role="status">{motionHint(motion, draft.lower_third.style ?? "static")}</p>}
      <div className="field-grid"><label>Intro<select value={draft.intro_asset_id ?? ""} onChange={event => field("intro_asset_id", event.target.value || null)}><option value="">Sem intro</option>{clipOptions}</select></label><label>Outro<select value={draft.outro_asset_id ?? ""} onChange={event => field("outro_asset_id", event.target.value || null)}><option value="">Sem outro</option>{clipOptions}</select></label></div>
      <p className="muted micro">Intro e outro geram uma cópia adicional; o MP4 principal continua sem eles. Use vídeos autorizados deste projeto, de 0,5 a 10 s.</p>
      {validation && <p role="alert" className="notice error">{validation}</p>}
      <button type="button" className="button primary" disabled={!!validation} onClick={() => void save()}>Salvar Brand Kit</button>{" "}
      {saved && <button type="button" className="button secondary" onClick={() => void remove()}>Remover Brand Kit</button>}
    </fieldset>
    <fieldset disabled={busy}><legend>Adicionar imagem da marca</legend>
      <label>Imagem PNG ou JPEG (até 8 MB, 4096 px)<input ref={file} type="file" accept="image/png,image/jpeg" onChange={() => {uploadKey.current = null;}}/></label>
      <div className="field-grid"><label>Tipo<select value={upload.asset_type} onChange={event => setUpload({...upload, asset_type: event.target.value})}><option value="logo">Logo</option><option value="watermark">Marca d’água</option><option value="overlay">Overlay</option></select></label>
        <label>Licença<select value={upload.license} onChange={event => setUpload({...upload, license: event.target.value})}>{licenses.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label></div>
      <div className="field-grid"><label>Autor<input maxLength={120} value={upload.author} onChange={event => setUpload({...upload, author: event.target.value})}/></label><label>Origem<input maxLength={120} value={upload.origin} placeholder="Ex.: arquivo próprio da empresa" onChange={event => setUpload({...upload, origin: event.target.value})}/></label></div>
      <label>Etiquetas (separadas por vírgula)<input maxLength={200} value={upload.tags} onChange={event => setUpload({...upload, tags: event.target.value})}/></label>
      <label className="checkbox-row"><input type="checkbox" checked={upload.authorized} onChange={event => setUpload({...upload, authorized: event.target.checked})}/>Tenho os direitos de uso desta imagem</label>
      <button type="button" className="button secondary" disabled={!upload.authorized || !plain(upload.author) || !plain(upload.origin)} onClick={() => void send()}>Enviar imagem</button>
    </fieldset>
    {library && <section aria-label="Biblioteca de recursos"><h3>Biblioteca do projeto</h3>
      {library.missing_license.length > 0 && <p className="notice micro">{library.missing_license.length} recursos sem licença registrada não devem ser publicados até a origem ser conferida.</p>}
      {library.assets.length ? <ul className="storage-projects">{library.assets.map(item => <li key={item.id}><strong>{typeLabels[item.type] ?? item.type}</strong><span>{item.license ?? "licença não informada"} · {item.author ?? "autor não informado"}</span><small>{[item.origin, item.orientation, item.duration_us ? durationLabel(item.duration_us) : null, item.bytes ? formatBytes(item.bytes) : null, ...(item.tags ?? [])].filter(Boolean).join(" · ")}</small></li>)}</ul> : <p className="muted micro">Nenhum recurso próprio neste projeto.</p>}
      <details><summary>Recursos incluídos no Studio ({library.builtin.length})</summary><ul className="micro">{library.builtin.map(item => <li key={item.id}>{typeLabels[item.type] ?? item.type}: {item.name ?? item.id} · {item.license}</li>)}</ul></details>
    </section>}
  </section></div>;
}
