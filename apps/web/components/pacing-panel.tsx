import type { Revision } from "@/lib/types";
type Props = {document: Revision; disabled: boolean; onChange: <Key extends keyof Revision>(key: Key, value: Revision[Key]) => void};
export function PacingPanel({document, disabled, onChange}: Props) {
  return <fieldset disabled={disabled}><legend>Pausas e ritmo</legend>
    <label className="checkbox-row"><input type="checkbox" checked={document.remove_silence} onChange={event => onChange("remove_silence",event.target.checked)}/>Remover pausas de baixa energia nesta revisão</label>
    <p className="muted micro">Desligado por padrão. A detecção usa energia e é heurística; pode confundir pausas com outros sons. Intervalos de fala registrados na ASR são protegidos. Revise o MP4 após renderizar.</p>
    <div className="field-grid"><div><label htmlFor="silence-min">Pausa mínima (s)</label><input id="silence-min" type="number" min="0.3" max="5" step="0.01" value={document.silence_min_us / 1_000_000} onChange={event => onChange("silence_min_us",Math.round(Number(event.target.value) * 1_000_000))} disabled={!document.remove_silence}/></div><div><label htmlFor="silence-padding">Margem em cada extremidade (s)</label><input id="silence-padding" type="number" min="0.05" max="0.5" step="0.01" value={document.silence_padding_us / 1_000_000} onChange={event => onChange("silence_padding_us",Math.round(Number(event.target.value) * 1_000_000))} disabled={!document.remove_silence}/></div></div>
    <p className="muted micro">A margem preserva áudio nas duas bordas da pausa. Períodos sem trecho útil suficiente ficam intactos. O Clip Score continua referente à seleção original.</p>
  </fieldset>;
}
