"use client";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, durationLabel, musicContentUrl } from "@/lib/api";
import type { MusicAsset, MusicGenre, MusicMood, Revision } from "@/lib/types";
import { Icon } from "./icons";

type Props = { projectId: string; document: Revision; onChange: <Key extends keyof Revision>(key: Key, value: Revision[Key]) => void; disabled: boolean; onBusyChange: (busy: boolean) => void; onValidationChange: (message: string | null) => void };
const moodLabels: Record<MusicMood,string> = {calm:"Calmo",neutral:"Neutro",bright:"Alegre",dramatic:"Dramático",energetic:"Energético"};
const genreLabels: Record<MusicGenre,string> = {ambient:"Ambient",acoustic:"Acústico",electronic:"Eletrônico",cinematic:"Cinematográfico",instrumental:"Instrumental",other:"Outro"};
// The server's worker probes and decodes the audio; the panel polls while it is still validating.
const validationErrors: Record<string,string> = {INVALID_MUSIC:"O arquivo não passou na validação de áudio. Envie um WAV ou MP3 válido.",MUSIC_DURATION_LIMIT:"A música deve ter duração de até dez minutos.",MUSIC_SIZE_LIMIT:"A música ultrapassa o limite de 100 MiB.",MUSIC_INTEGRITY:"O arquivo mudou depois do envio. Envie a música novamente.",MUSIC_VALIDATION_TIMEOUT:"A validação expirou. Envie a música novamente."};
const VALIDATION_POLL_MS = 2000; const VALIDATION_POLL_LIMIT = 90;
export function MusicPanel({ projectId, document, onChange, disabled, onBusyChange, onValidationChange }: Props) {
  const [assets, setAssets] = useState<MusicAsset[]>([]); const [loaded, setLoaded] = useState(false);
  const [loading, setLoading] = useState(false); const [uploading, setUploading] = useState(false);
  const [file, setFile] = useState<File | null>(null); const [authorized, setAuthorized] = useState(false);
  const [mood, setMood] = useState<MusicMood|"">(""); const [genre, setGenre] = useState<MusicGenre|"">("");
  const [error, setError] = useState(""); const [feedback, setFeedback] = useState("");
  const mounted = useRef(true); useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const selected = assets.find(asset => asset.id === document.music_asset_id && asset.status === "READY");
  const validation = document.music_asset_id && loaded && !selected ? "A música selecionada não está disponível nesta biblioteca. Selecione outra faixa ou use Sem música."
    : selected && document.music_offset_us >= selected.duration_us ? "O início na música deve ser menor que a duração da faixa selecionada." : null;
  useEffect(() => {onValidationChange(validation);}, [validation, onValidationChange]);
  async function refresh(signal?: AbortSignal) {
    setLoading(true); setError("");
    try {
      const result = await api<MusicAsset[]>(`/v1/projects/${projectId}/music-assets`, {signal});
      if (signal?.aborted) return;
      if (!Array.isArray(result)) throw new Error("Não foi possível ler a biblioteca de músicas.");
      setAssets(result.filter(asset => asset.status === "READY" && asset.project_id === projectId)); setLoaded(true);
    } catch (cause) {if (!signal?.aborted) setError((cause as Error).message);}
    finally {if (!signal?.aborted) setLoading(false);}
  }
  useEffect(() => { const controller = new AbortController(); void refresh(controller.signal); return () => controller.abort(); }, [projectId]);
  async function waitForValidation(id: string): Promise<MusicAsset | null> {
    for (let attempt = 0; attempt < VALIDATION_POLL_LIMIT; attempt++) {
      await new Promise(resolve => setTimeout(resolve, VALIDATION_POLL_MS));
      if (!mounted.current) return null;
      const library = await api<MusicAsset[]>(`/v1/projects/${projectId}/music-assets`);
      const found = Array.isArray(library) ? library.find(asset => asset.id === id && asset.project_id === projectId) : undefined;
      if (!found) throw new Error("A música enviada não está mais disponível neste projeto.");
      if (found.status === "READY") return found;
      if (found.status === "FAILED") throw new Error(validationErrors[found.error_code ?? ""] ?? "A música não passou na validação do servidor.");
    }
    return null;
  }
  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!file || !authorized || loading) return;
    const form = event.currentTarget;
    if (!/\.(wav|mp3)$/i.test(file.name) || file.size <= 0) {setError("Selecione um arquivo WAV ou MP3 com áudio válido."); return;}
    if (file.size > 100 * 1024 * 1024) {setError("A música ultrapassa o limite de 100 MiB."); return;}
    setUploading(true); onBusyChange(true); setError(""); setFeedback("");
    const body = new FormData(); body.set("file",file); body.set("authorized","true");
    if (mood) body.set("mood",mood); if (genre) body.set("genre",genre);
    try {
      let result = await api<MusicAsset>(`/v1/projects/${projectId}/music-assets`, {method:"POST",body});
      if (result.project_id === projectId && result.status === "QUARANTINED") {
        setFeedback("Música recebida. Validando o áudio no servidor…");
        const validated = await waitForValidation(result.id);
        if (!mounted.current) return;
        if (!validated) {setFeedback(""); throw new Error("A validação está demorando mais que o normal. Use Atualizar biblioteca em instantes.");}
        result = validated;
      }
      if (result.project_id !== projectId || result.status !== "READY") throw new Error("A música ainda não foi validada neste projeto. Atualize a biblioteca para consultar o resultado.");
      setAssets(previous => [result,...previous.filter(asset => asset.id !== result.id)]); setLoaded(true);
      onChange("music_asset_id",result.id); setFile(null); setAuthorized(false); setMood(""); setGenre(""); form.reset();
      setFeedback("Música validada e selecionada. Salve e renderize a revisão para ouvir a mistura no MP4.");
    } catch (cause) {setError((cause as Error).message);}
    finally {setUploading(false); onBusyChange(false);}
  }
  return <fieldset className="music-panel" disabled={disabled || uploading}><legend>Música de fundo</legend>
    <p className="muted micro">Biblioteca privada deste projeto. A faixa começa no offset escolhido, não repete e termina naturalmente; o restante fica sem música.</p>
    <div className="music-library-heading"><label htmlFor="music-selection">Música selecionada</label><button type="button" className="button subtle" onClick={() => void refresh()} disabled={loading || disabled}>Atualizar biblioteca</button></div>
    <select id="music-selection" value={document.music_asset_id || ""} onChange={event => onChange("music_asset_id",event.target.value || null)} disabled={loading || disabled || uploading}>
      <option value="">Sem música</option>{document.music_asset_id && !selected && <option value={document.music_asset_id} disabled>Faixa selecionada · verificando disponibilidade</option>}
      {assets.map(asset => <option key={asset.id} value={asset.id}>{asset.original_name} · {durationLabel(asset.duration_us)}</option>)}
    </select>
    <p className="muted micro">{loading ? "Consultando a biblioteca…" : `${assets.length} ${assets.length === 1 ? "faixa validada" : "faixas validadas"} · até 20 por projeto`}</p>
    {selected?.content_url && <div className="music-preview"><span className="music-selected-name">{selected.original_name}</span><audio src={musicContentUrl(selected.content_url)} controls preload="metadata" aria-label="Prévia da música selecionada"/><p className="muted micro">Prévia da faixa original. A mistura final só aparece no novo MP4 renderizado.</p></div>}
    {selected?.editorial_tags && (selected.editorial_tags.mood || selected.editorial_tags.genre) && <p className="muted micro">Tags informadas por você{selected.editorial_tags.mood ? ` · Clima: ${moodLabels[selected.editorial_tags.mood]}` : ""}{selected.editorial_tags.genre ? ` · Gênero: ${genreLabels[selected.editorial_tags.genre]}` : ""}.</p>}
    {selected?.rhythm && <p className="muted micro">{selected.rhythm.status==='regular_pulse' ? `Pulso de energia estimado: ${selected.rhythm.tempo_bpm} por minuto.` : "Pulso regular indisponível nesta amostra."} Análise local dos primeiros {Math.round(selected.rhythm.sampled_duration_us/1_000_000)} s; não determina o beat musical nem sincroniza cortes automaticamente.</p>}
    <div className="field-grid"><div><label htmlFor="music-volume">Volume da música · {Math.round(document.music_volume * 100)}%</label><input id="music-volume" type="range" min="0" max="1" step="0.01" value={document.music_volume} onChange={event => onChange("music_volume",Number(event.target.value))} disabled={!selected || disabled}/></div><div><label htmlFor="music-offset">Início na música (s)</label><input id="music-offset" type="number" min="0" max={selected ? Math.min(599_999_999,selected.duration_us - 1) / 1_000_000 : 599.999999} step="0.01" value={document.music_offset_us / 1_000_000} onChange={event => onChange("music_offset_us",Math.round(Number(event.target.value) * 1_000_000))} disabled={!selected || disabled}/></div></div>
    <label className="checkbox-row"><input type="checkbox" checked={document.music_ducking} onChange={event => onChange("music_ducking",event.target.checked)} disabled={!selected || disabled}/>Reduzir música quando houver áudio original</label>
    <p className="muted micro">O ducking acompanha a energia do áudio original; não classifica a fala.</p>
    <form onSubmit={upload} className="music-upload"><label htmlFor="music-file">Adicionar WAV ou MP3 autorizado</label><input id="music-file" type="file" accept=".wav,.mp3,audio/wav,audio/x-wav,audio/mpeg" onChange={event => {setFile(event.target.files?.[0] || null); setAuthorized(false); setMood(""); setGenre(""); setFeedback("");}} disabled={uploading || disabled}/>
      <p className="muted micro">Até 100 MiB e 600 s. O servidor valida e decodifica o áudio antes de disponibilizar.</p>
      <div className="field-grid"><div><label htmlFor="music-mood">Clima da música (opcional)</label><select id="music-mood" value={mood} onChange={event => setMood(event.target.value as MusicMood|"")} disabled={uploading || disabled}><option value="">Não informado</option>{Object.entries(moodLabels).map(([value,label]) => <option key={value} value={value}>{label}</option>)}</select></div><div><label htmlFor="music-genre">Gênero da música (opcional)</label><select id="music-genre" value={genre} onChange={event => setGenre(event.target.value as MusicGenre|"")} disabled={uploading || disabled}><option value="">Não informado</option>{Object.entries(genreLabels).map(([value,label]) => <option key={value} value={value}>{label}</option>)}</select></div></div>
      <p className="muted micro">Essas tags são declaradas por você e ajudam na escolha automática quando habilitada. Clima e gênero não são deduzidos pelo nome do arquivo.</p>
      <label className="checkbox-row"><input type="checkbox" checked={authorized} onChange={event => setAuthorized(event.target.checked)} disabled={uploading || disabled}/>Tenho autorização para usar esta música.</label>
      <button type="submit" className="button secondary wide" disabled={!file || !authorized || loading || uploading || disabled}>{uploading ? "Validando música…" : "Enviar música"}<Icon name="upload" size={16}/></button>
    </form>{error && <p className="notice error" role="alert">{error}</p>}{feedback && <p className="notice" role="status">{feedback}</p>}
  </fieldset>;
}
