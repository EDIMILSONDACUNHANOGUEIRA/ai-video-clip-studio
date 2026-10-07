"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { formatBytes } from "@/lib/storage";
import type { FeatureStatus, HardwareReport } from "@/lib/types";
import { Icon } from "./icons";
import { useDialog } from "./use-dialog";

export const statusLabels: Record<FeatureStatus, string> = {available: "Recurso disponível", slow: "Recurso lento", requires_gpu: "Recurso requer GPU", unavailable: "Recurso indisponível"};
const reasons: Record<string, string> = {
  DISABLED_BY_FLAG: "Desligado na configuração local.", CPU_ONLY: "Funciona na CPU, mas pode demorar.", CUDA_REQUIRED: "Precisa de uma GPU NVIDIA com CUDA.",
  LIMITED_CPU_OR_MEMORY: "CPU ou memória limitadas para este recurso.", LOCAL_WEIGHTS_REQUIRED: "Os pesos do modelo ainda não foram instalados localmente.",
  LOCAL_MODEL_REQUIRED: "O modelo local ainda não foi instalado.", LOCAL_RUNTIME_REQUIRED: "O executável local ainda não foi instalado.",
  MODEL_NOT_CONFIGURED: "Nenhum modelo configurado.", ASR_MODEL_MISSING: "O modelo de transcrição não foi encontrado.",
  OFFLINE_VERIFICATION_REQUIRED: "Aguardando verificação offline dos modelos.", BINDING_NOT_INSTALLED: "Biblioteca não instalada nesta imagem.",
  NOT_INTEGRATED: "Avaliado, mas ainda não integrado.",
};

/** What this installation can run, as the service sees it; nothing is downloaded or loaded here. */
export function HardwarePanel({onClose}: {onClose: () => void}) {
  const dialog = useDialog(onClose);
  const [report, setReport] = useState<HardwareReport | null>(null), [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    api<HardwareReport>("/v1/system/hardware", {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setReport(value);})
      .catch(cause => {if (!controller.signal.aborted) setError((cause as Error).message);});
    return () => controller.abort();
  }, []);
  const hardware = report?.hardware;
  const memory = hardware ? hardware.memory_limit_bytes ?? hardware.ram_total_bytes : null;
  return <div className="modal-backdrop"><section {...dialog} role="dialog" aria-modal="true" aria-labelledby="hardware-title" className="modal storage-modal">
    <div className="modal-header"><div><span className="eyebrow">SEU COMPUTADOR</span><h2 id="hardware-title">Recursos locais</h2></div><button className="icon-button" onClick={onClose} aria-label="Fechar recursos locais"><Icon name="close"/></button></div>
    {!report && !error && <p role="status">Consultando…</p>}
    {error && <p role="alert" className="notice error">{error}</p>}
    {report && <p className="muted micro">{report.scope === "worker_view" ? `Visão do worker de processamento${report.observed_at ? ` · medida em ${new Date(report.observed_at).toLocaleString("pt-BR")}` : ""}.` : "Visão do serviço da API."}</p>}
    {hardware && <div className="storage-metrics">
      <div><span>CPU disponível</span><strong>{hardware.effective_cpus} de {hardware.cpu_count} núcleos</strong></div>
      <div><span>Memória</span><strong>{memory ? formatBytes(memory) : "Indisponível"}</strong></div>
      <div><span>GPU (CUDA)</span><strong>{hardware.cuda.available ? hardware.cuda.device ?? "Disponível" : "Indisponível"}</strong></div>
      <div><span>VRAM</span><strong>{hardware.cuda.vram_total_bytes ? formatBytes(hardware.cuda.vram_total_bytes) : "—"}</strong></div>
    </div>}
    {hardware && !hardware.cuda.available && <p className="muted micro">{hardware.cuda.reason === "GPU_USE_DISABLED" ? "O uso de GPU está desligado nesta instalação; os recursos rodam na CPU." : "Nenhuma GPU CUDA visível para o serviço."}{hardware.cuda.device ? ` GPU detectada no sistema: ${hardware.cuda.device}.` : ""}</p>}
    {report && <ul className="feature-list" aria-label="Recursos de edição">{report.features.map(feature => <li key={feature.id} className={`feature-${feature.status}`}>
      <strong>{feature.label}</strong> <span className="pill">{statusLabels[feature.status]}</span>
      {feature.reason && <small className="muted">{reasons[feature.reason] ?? feature.reason}{feature.flag && feature.reason === "DISABLED_BY_FLAG" ? ` (${feature.flag})` : ""}</small>}
    </li>)}</ul>}
    {report?.recommendations.map(text => <p key={text} className="notice micro">{text}</p>)}
    {report?.notes.map(text => <p key={text} className="muted micro">{text}</p>)}
  </section></div>;
}
