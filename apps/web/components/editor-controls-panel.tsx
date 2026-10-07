"use client";
import { memo, useState } from "react";
import { seconds } from "@/lib/api";
import { editorDefaults, lockDefaults, smartCaptionDefaults } from "@/lib/revisions";
import type { EditorControls, EditorLocks, Revision, SmartCaptionOptions } from "@/lib/types";

type Props = {document: Revision; onChange: (value: Revision["editor"]) => void; disabled: boolean};
const lockLabels: Array<[keyof Omit<EditorLocks, "scenes">, string]> = [
  ["audio", "Bloquear áudio (volume, música e pausas)"], ["captions", "Bloquear legendas"],
  ["crop", "Bloquear enquadramento"], ["broll", "Bloquear B-roll e imagens"],
];
const smartLabels: Array<[keyof Pick<SmartCaptionOptions, "punctuation_breaks" | "keyword_emphasis" | "speaker_aware" | "dynamic_position" | "emoji">, string]> = [
  ["punctuation_breaks", "Quebrar nas pausas e na pontuação"], ["keyword_emphasis", "Destacar palavras-chave"],
  ["speaker_aware", "Separar legendas por falante"], ["dynamic_position", "Mover a legenda para fora de rostos"],
  ["emoji", "Emoji discreto em palavras-chave"],
];

/** Per-revision controls; with everything off the block is omitted and the legacy render is unchanged. */
export const EditorControlsPanel = memo(function EditorControlsPanel({document, onChange, disabled}: Props) {
  const [open, setOpen] = useState(false);
  const [scene, setScene] = useState<{start: string; end: string} | null>(null);
  const current: EditorControls = {...editorDefaults, ...document.editor};
  const locks = current.locks ?? lockDefaults;
  function update(change: Partial<EditorControls>) {
    const next = {...current, ...change};
    if (next.locks && !next.locks.scenes.length && !lockLabels.some(([key]) => next.locks![key])) next.locks = null;
    onChange(next.smart_captions || next.locks || next.brand_kit ? next : undefined);
  }
  function lock(change: Partial<EditorLocks>) { update({locks: {...locks, ...change}}); }
  function addScene() {
    const range = scene ?? {start: seconds(document.start_us), end: seconds(document.end_us)};
    const start = Math.round(Number(range.start) * 1_000_000), end = Math.round(Number(range.end) * 1_000_000);
    if (!Number.isFinite(start) || !Number.isFinite(end)) return;
    lock({scenes: [...locks.scenes, {start_us: start, end_us: end}].sort((a, b) => a.start_us - b.start_us)});
    setScene(null);
  }
  const smart = current.smart_captions;
  const sceneRange = scene ?? {start: seconds(document.start_us), end: seconds(document.end_us)};
  return <section className="ai-panel" aria-label="Controles do editor">
    <button type="button" className="button subtle" aria-expanded={open} onClick={() => setOpen(previous => !previous)}>{open ? "Recolher controles do editor" : "Controles do editor"}</button>
    {open && <fieldset disabled={disabled}><legend>Legendas inteligentes, bloqueios e marca</legend>
      <label className="checkbox-row"><input type="checkbox" checked={smart !== null} onChange={event => update({smart_captions: event.target.checked ? {...smartCaptionDefaults} : null})}/>Legendas inteligentes</label>
      {smart && <div className="field-grid">
        <label>Linhas por legenda<select value={smart.max_lines} onChange={event => update({smart_captions: {...smart, max_lines: Number(event.target.value) as 1 | 2}})}><option value={1}>1 linha</option><option value={2}>Até 2 linhas</option></select></label>
        {smartLabels.map(([key, label]) => <label key={key} className="checkbox-row"><input type="checkbox" checked={smart[key]} onChange={event => update({smart_captions: {...smart, [key]: event.target.checked}})}/>{label}</label>)}
        <p className="muted micro">Quebra equilibrada, fonte reduzida quando a palavra não cabe e legenda sempre dentro da área segura. A posição dinâmica usa as regiões de pessoas detectadas quando disponíveis.</p>
      </div>}
      <h4>Bloqueios para a próxima edição com IA</h4>
      <p className="muted micro">A IA não altera o que estiver bloqueado. Suas edições manuais continuam livres.</p>
      {lockLabels.map(([key, label]) => <label key={key} className="checkbox-row"><input type="checkbox" checked={locks[key]} onChange={event => lock({[key]: event.target.checked})}/>{label}</label>)}
      <div className="field-grid"><label>Cena: início (s)<input type="number" step="0.01" value={sceneRange.start} onChange={event => setScene({...sceneRange, start: event.target.value})}/></label><label>Cena: fim (s)<input type="number" step="0.01" value={sceneRange.end} onChange={event => setScene({...sceneRange, end: event.target.value})}/></label></div>
      <button type="button" className="button subtle" disabled={locks.scenes.length >= 32} onClick={addScene}>Bloquear cena</button>
      {locks.scenes.length > 0 && <ul aria-label="Cenas bloqueadas">{locks.scenes.map((item, index) => <li key={`${item.start_us}-${item.end_us}-${index}`} className="micro">Cena {seconds(item.start_us)}–{seconds(item.end_us)} s <button type="button" className="button subtle small" onClick={() => lock({scenes: locks.scenes.filter((_, other) => other !== index)})}>Desbloquear</button></li>)}</ul>}
      <label className="checkbox-row"><input type="checkbox" checked={current.brand_kit} onChange={event => update({brand_kit: event.target.checked})}/>Aplicar o Brand Kit do projeto</label>
      <p className="muted micro">Cores, fonte, marca d’água, lower third e intro/outro configurados em “Marca e biblioteca”. Sem kit salvo, nada é aplicado.</p>
    </fieldset>}
  </section>;
});
