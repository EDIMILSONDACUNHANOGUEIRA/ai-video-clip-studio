import { contentUrl, durationLabel } from "@/lib/api";
import type { Clip } from "@/lib/types";
import { Icon } from "./icons";
import { RenderSummary } from "./render-summary";
export function ClipCard({ clip, index, onEdit }: { clip: Clip; index: number; onEdit: (clip: Clip) => void }) {
  const artifact = clip.artifacts.at(-1); const url = artifact && contentUrl(artifact.content_url);
  const duration = artifact?.metadata?.duration_us;
  const actualDuration = typeof duration === "number" && Number.isSafeInteger(duration) && duration >= 0 ? duration : clip.document.end_us - clip.document.start_us;
  return <article className="clip-card"><div className="clip-preview">{url ? <video src={url} controls preload="metadata" playsInline aria-label={`Preview do corte ${index + 1}`}/> : <div className="preview-empty"><Icon name="film" size={34}/><span>Revisão salva<br/>aguardando renderização</span></div>}<span className="clip-duration">{durationLabel(actualDuration)}</span></div>
    <div className="clip-info"><div className="clip-title"><h3>Corte {String(index + 1).padStart(2,"0")}</h3><span className="pill">v{clip.revision}</span></div><p className="muted micro">{durationLabel(clip.document.start_us)} – {durationLabel(clip.document.end_us)} da fonte · {clip.document.caption_style}</p>
      <div className="score-row"><div><span className="muted micro">CLIP SCORE</span><strong>{clip.score === null ? "—" : clip.score}<small>/100</small></strong></div><div><span className="muted micro">COBERTURA</span><b>{Math.round(clip.coverage * 100)}%</b></div></div><p className="score-note">Heurística da seleção original. Não prevê viralização e não é recalculada após a edição.</p>
      <details className="score-details"><summary>Entender esta escolha</summary><ul>{clip.reasons.map((reason,index) => <li key={index}>{reason}</li>)}</ul></details>
      <RenderSummary artifact={artifact}/>
      <div className="clip-actions"><button className="button secondary" onClick={() => onEdit(clip)}><Icon name="edit" size={16}/>Editar</button>{url ? <a className="button subtle" href={url} download><Icon name="download" size={17}/>MP4</a> : <span className="muted micro">MP4 pendente</span>}</div>
    </div></article>;
}
