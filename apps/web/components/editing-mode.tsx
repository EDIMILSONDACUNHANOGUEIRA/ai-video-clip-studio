"use client";
import { createContext, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { GenerativeStatus, HardwareReport } from "@/lib/types";

export type EditingMode = "normal" | "pro" | "generative";
type ModeOption = {id: EditingMode; label: string; description: string; available: boolean; reason: string | null};

/** Each mode adds to the previous one: Normal (FFmpeg editing) ⊂ Pro (professional models) ⊂ Generativo. */
export const EditingModeContext = createContext<EditingMode>("generative");
const PRO_FEATURES = ["segmentation", "upscale", "interpolation", "voice_enhancement", "object_tracking", "openclip", "mediapipe"];
const ORDER: EditingMode[] = ["normal", "pro", "generative"];
const STORAGE_KEY = "studio.editingMode";

function stored(): EditingMode | null {
  try {const value = window.localStorage.getItem(STORAGE_KEY); return ORDER.includes(value as EditingMode) ? value as EditingMode : null;} catch {return null;}
}

/** What each mode can do in this installation; unknown availability never hides anything. */
export function useEditingModes() {
  const [pro, setPro] = useState<{available: boolean; reason: string | null}>({available: true, reason: null});
  const [generative, setGenerative] = useState<{available: boolean; reason: string | null}>({available: true, reason: null});
  const [chosen, setChosen] = useState<EditingMode | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<HardwareReport>("/v1/system/hardware", {signal: controller.signal}).then(report => {
      if (controller.signal.aborted || !Array.isArray(report?.features)) return;
      const ready = report.features.some(feature => PRO_FEATURES.includes(feature.id) && (feature.status === "available" || feature.status === "slow"));
      setPro({available: ready, reason: ready ? null : "Nenhum recurso profissional está instalado e ligado. Veja Modelos e Recursos locais."});
    }).catch(() => undefined);
    api<GenerativeStatus>("/v1/system/generative", {signal: controller.signal}).then(status => {
      if (controller.signal.aborted || status?.version !== "generative-system-v1") return;
      const ready = status.enabled && status.providers.some(provider => provider.available);
      setGenerative({available: ready, reason: ready ? null : !status.enabled ? "A geração com IA está desligada nesta instalação."
        : !status.online ? "O serviço ComfyUI está fora do ar." : "Nenhum modelo generativo está instalado e liberado."});
    }).catch(() => undefined);
    return () => controller.abort();
  }, []);
  const options: ModeOption[] = [
    {id: "normal", label: "Normal", description: "Cortes, legendas, música e efeitos com FFmpeg.", available: true, reason: null},
    {id: "pro", label: "Pro", description: "Adiciona recorte, melhoria de imagem, câmera lenta e limpeza de voz.", ...pro},
    {id: "generative", label: "Generativo", description: "Adiciona B-roll gerado por IA local.", ...{available: pro.available && generative.available,
      reason: !generative.available ? generative.reason : !pro.available ? pro.reason : null}},
  ];
  const highest = [...options].reverse().find(option => option.available)!.id;
  const preferred = chosen ?? stored();
  const mode = preferred && options.find(option => option.id === preferred)?.available ? preferred : highest;
  const choose = (value: EditingMode) => {
    setChosen(value);
    try {window.localStorage.setItem(STORAGE_KEY, value);} catch {/* the choice still applies to this editor */}
  };
  return {options, mode, choose};
}

export function EditingModeSelector({options, mode, onChange}: {options: ModeOption[]; mode: EditingMode; onChange: (value: EditingMode) => void}) {
  return <fieldset className="editing-mode"><legend>Modo de edição</legend>
    <div className="editing-mode-options" role="radiogroup" aria-label="Modo de edição">{options.map(option =>
      <label key={option.id} className={`editing-mode-option${option.id === mode ? " selected" : ""}${option.available ? "" : " unavailable"}`}>
        <input type="radio" name="editing-mode" value={option.id} checked={option.id === mode} disabled={!option.available}
          aria-describedby={`editing-mode-${option.id}`} onChange={() => onChange(option.id)}/>
        <strong>{option.label}</strong>
        <small id={`editing-mode-${option.id}`} className="muted">{option.available ? option.description : option.reason}</small>
      </label>)}</div>
  </fieldset>;
}
