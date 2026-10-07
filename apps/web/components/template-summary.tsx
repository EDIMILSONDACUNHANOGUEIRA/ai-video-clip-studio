"use client";
import { memo, useState } from "react";
import { api } from "@/lib/api";
import { colorPresets } from "@/lib/revisions";
import type { EditingTemplate } from "@/lib/types";

const levels: Record<string, string> = {contextual: "contextual", discreet: "discreta", fast: "rápido", frequent: "frequente", light: "leve", moderate: "moderado", narrative: "narrativo", natural: "natural", occasional: "ocasional", progressive: "progressivo", quick: "rápida", rare: "raro", smooth: "suave"};
const level = (value: string) => levels[value] ?? value;

/** Loaded only when opened: documents what the category template controls before any edit runs. */
export const TemplateSummary = memo(function TemplateSummary({category}: {category: string | null}) {
  const [templates, setTemplates] = useState<EditingTemplate[] | null>(null), [error, setError] = useState("");
  function load() {
    if (templates) return;
    void api<{templates: EditingTemplate[]}>("/v1/editor/templates").then(value => setTemplates(value.templates)).catch(cause => setError((cause as Error).message));
  }
  const template = templates?.find(item => item.category === category);
  return <details onToggle={event => {if ((event.target as HTMLDetailsElement).open) load();}}><summary>Template da categoria</summary>
    {error && <p role="alert" className="notice error">{error}</p>}
    {!category && <p className="muted micro">Com detecção automática, o template da categoria identificada é aplicado.</p>}
    {category && templates && !template && <p className="muted micro">Sem template específico; o perfil padrão é usado.</p>}
    {template && <ul className="micro">
      <li>Ritmo: {level(template.pacing)}{template.preserve_pauses ? " · preserva pausas" : ""}</li>
      <li>Zoom: intervalo mínimo {template.zoom.min_interval_s.toLocaleString("pt-BR")} s · até {template.zoom.max_scale.toLocaleString("pt-BR")}×</li>
      <li>Legendas: {template.captions.style} · {template.captions.font_size} px · até {template.captions.max_words} palavras{template.captions.keyword_emphasis ? " · palavras-chave" : ""}</li>
      <li>Transições: {level(template.transitions)} · SFX: {level(template.sfx)} · B-roll: {level(template.broll)}</li>
      <li>Música: volume {Math.round(template.music.volume * 100)}% com ducking{template.music.beat_sync_eligible ? " · pode sincronizar com a batida" : " · sem sincronia com a batida"}</li>
      <li>Cor: {template.color ? colorPresets[template.color] ?? template.color : "sem correção automática"}</li>
    </ul>}
  </details>;
});
