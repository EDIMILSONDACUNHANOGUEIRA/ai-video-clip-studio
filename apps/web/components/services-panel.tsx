"use client";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { ServiceStatus, ServicesSummary } from "@/lib/types";
import { Icon } from "./icons";
import { useDialog } from "./use-dialog";

const symbols: Record<ServiceStatus["status"], string> = {ok: "✓", degraded: "!", down: "✕", disabled: "○"};
export const serviceStatusText: Record<ServiceStatus["status"], string> = {ok: "Funcionando", degraded: "Com limitação", down: "Indisponível", disabled: "Desligado"};
const reasons: Record<string, string> = {
  WORKER_OFFLINE: "Não respondeu nos últimos 90 segundos.", REDIS_UNAVAILABLE: "A fila não respondeu.",
  STORAGE_UNAVAILABLE: "O armazenamento não está acessível.", CHECK_FAILED: "A verificação falhou.",
  MOTION_DISABLED: "Desligado; o FFmpeg faz as animações básicas.", MOTION_OFFLINE: "Fora do ar; o FFmpeg assume as animações.",
  GPU_DISABLED: "Desligado; tudo roda na CPU.", GPU_OFFLINE: "Fora do ar; tudo roda na CPU.",
  GENERATIVE_DISABLED: "Desligado; use o B-roll tradicional.", COMFY_OFFLINE: "Fora do ar; use o B-roll tradicional.",
  OLLAMA_NOT_CONFIGURED: "Não configurado; o editor usa regras.", OLLAMA_OFFLINE: "Fora do ar; o editor usa regras.",
  OLLAMA_MODEL_MISSING: "Sem o modelo configurado; o editor usa regras.",
  MODEL_MANAGER_OFFLINE: "Fora do ar; os modelos instalados continuam funcionando.",
};
const overallText: Record<ServicesSummary["overall"], string> = {ok: "Todos os serviços essenciais funcionando", degraded: "Algum serviço opcional está fora", down: "Um serviço essencial está fora"};

/** Top-bar indicator plus the Services panel (docs/CLOUD_MODE.md); refreshes every minute. */
export function ServicesButton() {
  const [summary, setSummary] = useState<ServicesSummary | null>(null), [open, setOpen] = useState(false), [error, setError] = useState("");
  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      const value = await api<ServicesSummary>("/v1/system/services", {signal});
      if (!signal?.aborted && value?.version === "services-v1") {setSummary(value); setError("");}
    } catch (cause) {if (!signal?.aborted) setError((cause as Error).message);}
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    const timer = window.setInterval(() => void refresh(controller.signal), 60_000);
    return () => {controller.abort(); window.clearInterval(timer);};
  }, [refresh]);
  const state = summary?.overall ?? "unknown";
  return <>
    <button type="button" className={`button secondary small services-button services-${state}`} onClick={() => {setOpen(true); void refresh();}}
      aria-label={summary ? `Serviços: ${overallText[summary.overall]}` : "Serviços"}><span className="service-dot" aria-hidden="true"/>Serviços</button>
    {open && <ServicesPanel summary={summary} error={error} onClose={() => setOpen(false)}/>}
  </>;
}

function ServicesPanel({summary, error, onClose}: {summary: ServicesSummary | null; error: string; onClose: () => void}) {
  const dialog = useDialog(onClose);
  return <div className="modal-backdrop"><section {...dialog} role="dialog" aria-modal="true" aria-labelledby="services-title" className="modal storage-modal">
    <div className="modal-header"><div><span className="eyebrow">ESTADO</span><h2 id="services-title">Serviços</h2></div><button className="icon-button" onClick={onClose} aria-label="Fechar serviços"><Icon name="close"/></button></div>
    {error && <p role="alert" className="notice error">{error}</p>}
    {!summary && !error && <p role="status">Consultando…</p>}
    {summary && <>
      <p className="muted micro" role="status">{overallText[summary.overall]}.{summary.deployment_mode === "cloud" ? " Modo nuvem." : ""}</p>
      <ul className="service-list" aria-label="Serviços do Studio">{summary.services.map(service => <li key={service.id} className={`service-${service.status}`}>
        <span className="service-symbol" aria-hidden="true">{symbols[service.status]}</span>
        <span className="service-main"><strong>{service.label}</strong> <span className="pill">{serviceStatusText[service.status]}</span>{!service.required && <span className="muted micro">opcional</span>}</span>
        {service.reason && <small className="muted">{reasons[service.reason] ?? service.reason}</small>}
      </li>)}</ul>
      <p className="muted micro">A edição normal com FFmpeg funciona sempre que os serviços essenciais estão no ar; os opcionais têm alternativa.</p>
    </>}
  </section></div>;
}
