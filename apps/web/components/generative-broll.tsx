"use client";
import { useContext, useEffect, useState } from "react";
import { api, externalUrl } from "@/lib/api";
import type { Clip, GenerativeStatus } from "@/lib/types";
import { EditingModeContext } from "./editing-mode";

const reasons: Record<string, string> = {
  GENERATIVE_DISABLED: "A geração com IA local está desativada nesta instalação.",
  PROVIDER_NOT_ENABLED: "Provedor não habilitado pelo administrador.",
  CUSTOM_NODES_NOT_INSTALLED: "Exige nós extras do ComfyUI que o Studio não instala.",
  COMFY_OFFLINE: "O serviço ComfyUI está desligado.",
  GENERATIVE_OFFLINE: "O serviço de geração não respondeu.",
  COMFY_WORKFLOW_INCOMPATIBLE: "A versão do ComfyUI não tem os nós deste fluxo.",
  MODEL_NOT_INSTALLED: "Os pesos do modelo não estão instalados.",
};

/** Shown only in the "Generativo" editing mode (the default when it is available). */
export function GenerativeBroll(props: {clip: Clip; locked: boolean; onStart: (jobId: string) => void}) {
  return useContext(EditingModeContext) === "generative" ? <GenerativeBrollSection {...props}/> : null;
}

/** AI B-roll from a frame of the clip, on the optional local ComfyUI service; stock B-roll stays the fallback. */
function GenerativeBrollSection({clip, locked, onStart}: {clip: Clip; locked: boolean; onStart: (jobId: string) => void}) {
  const [status, setStatus] = useState<GenerativeStatus | null>(null), [provider, setProvider] = useState("");
  const [prompt, setPrompt] = useState(""), [duration, setDuration] = useState<2 | 3 | 4>(3), [at, setAt] = useState(0);
  const [accepted, setAccepted] = useState(false), [error, setError] = useState(""), [sending, setSending] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    api<GenerativeStatus>("/v1/system/generative", {signal: controller.signal}).then(value => {
      if (controller.signal.aborted || value?.version !== "generative-system-v1") return;
      setStatus(value); setProvider(value.providers.find(p => p.available)?.id ?? "");
    }).catch(() => undefined);
    return () => controller.abort();
  }, []);
  const chosen = status?.providers.find(p => p.id === provider);
  const length = (clip.document.end_us - clip.document.start_us) / 1e6;
  async function generate() {
    if (!chosen?.available || !accepted) return;
    setSending(true); setError("");
    try {
      const job = await api<{id: string}>(`/v1/clips/${clip.id}/generative-assets`, {method: "POST", headers: {"Idempotency-Key": crypto.randomUUID()},
        body: JSON.stringify({provider, prompt, duration_s: duration, frame_us: Math.round(Math.min(Math.max(at, 0), length - 0.05) * 1e6), license_acknowledged: true})});
      onStart(job.id); setAccepted(false);
    } catch (cause) {setError((cause as Error).message);} finally {setSending(false);}
  }
  if (!status) return null;
  const available = status.providers.filter(p => p.available);
  return <details className="generative-broll"><summary>Gerar B-roll com IA local</summary>
    {!available.length && <p className="micro muted" role="status">{reasons[status.enabled ? (status.online ? status.providers.find(p => p.reason)?.reason ?? "" : "GENERATIVE_OFFLINE") : "GENERATIVE_DISABLED"] ?? "Nenhum provedor disponível."} Use a busca de B-roll abaixo.</p>}
    {available.length > 0 && <>
      <div className="field-grid">
        <label>Modelo<select value={provider} onChange={e => {setProvider(e.target.value); setAccepted(false);}}>{available.map(p => <option key={p.id} value={p.id}>{p.title}</option>)}</select></label>
        <label>Duração<select value={duration} onChange={e => setDuration(Number(e.target.value) as 2 | 3 | 4)}><option value={2}>2 s</option><option value={3}>3 s</option><option value={4}>4 s</option></select></label>
        <label>Quadro de partida (s)<input type="number" min={0} max={Math.max(0, length - 0.05)} step={0.1} value={at} onChange={e => setAt(Number(e.target.value))}/></label>
      </div>
      <label>Descrição da cena<input maxLength={300} value={prompt} onChange={e => setPrompt(e.target.value)} placeholder="Ex.: vista aérea de uma cidade à noite"/></label>
      {chosen && <p className="micro muted">Licença: <a href={externalUrl(chosen.license_url)} target="_blank" rel="noreferrer noopener">{chosen.license}</a>. {chosen.license_notes}</p>}
      <label className="check"><input type="checkbox" checked={accepted} onChange={e => setAccepted(e.target.checked)}/>Li a licença deste modelo e assumo o uso do conteúdo gerado.</label>
      <button type="button" className="button secondary" disabled={locked || sending || !accepted || prompt.trim().length < 3} onClick={() => void generate()}>Gerar B-roll</button>
      <p className="micro muted">Gerado no seu computador pelo ComfyUI. O resultado entra na biblioteca como B-roll de 4 s e só é usado se você o posicionar.</p>
    </>}
    {error && <p className="notice error" role="alert">{error}</p>}
  </details>;
}
