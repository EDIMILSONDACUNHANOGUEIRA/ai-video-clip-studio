"use client";
import { memo, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { DirectorRuntime } from "@/lib/types";

export const DirectorRuntimePanel = memo(function DirectorRuntimePanel({ evidenceKey }: { evidenceKey: string }) {
  const [runtime, setRuntime] = useState<DirectorRuntime | null>(null);
  const [error, setError] = useState(false), [refresh, setRefresh] = useState(0), [loading, setLoading] = useState(true);
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError(false);
    void api<DirectorRuntime>("/v1/ai-editor/runtime", {signal:controller.signal}).then(result => {
      if (result?.version !== "director-runtime-v1" || !result.director) throw new Error("invalid runtime");
      if (!controller.signal.aborted) setRuntime(result);
    }).catch(() => {if (!controller.signal.aborted) {setRuntime(null);setError(true);}})
      .finally(() => {if (!controller.signal.aborted) setLoading(false);});
    return () => controller.abort();
  }, [evidenceKey, refresh]);
  const config = runtime?.director;
  const observation = runtime?.last_completed_edit;
  const label = !runtime ? "Verificando configuração da direção…" : !runtime.editor_enabled ? "Edição automática desativada" : config?.configuration_status === "rules_only" ? "Direção por regras locais" : config?.inference_enabled ? `${config.provider === "ollama" ? "Ollama" : "IA externa"} configurado · confirmação ao editar` : "IA indisponível na configuração · regras locais como alternativa";
  return <section className="notice director-runtime" aria-label="Configuração da direção de edição">
    <div className="job-top"><strong>{error ? "Não foi possível consultar a configuração da IA." : label}</strong><button type="button" className="button secondary small" disabled={loading} onClick={()=>setRefresh(value=>value+1)}>Atualizar IA</button></div>
    {config?.model && <p className="muted micro">Modelo configurado: {config.model}</p>}
    {runtime && <p className="muted micro">A disponibilidade do modelo é confirmada pelo worker durante cada edição.</p>}
    {observation && <p className="micro">Última edição registrada: {observation.llm_status === "applied" ? `${observation.provider === "ollama" ? "Ollama respondeu" : "a IA respondeu"}${observation.model ? ` (${observation.model})` : ""}` : observation.llm_status === "fallback" ? "o modelo não respondeu com um plano válido; foram usadas regras locais" : "regras locais aplicadas"}. {observation.visual_mode === "selected_frames" ? "O modelo recebeu frames selecionados." : "O contexto visual usou características medidas."}</p>}
    {runtime?.last_observation_status === "none" && <p className="muted micro">Ainda não há evidência registrada de uma edição com essa verificação.</p>}
    {runtime?.last_observation_status === "unavailable" && <p className="muted micro">O histórico da direção está temporariamente indisponível.</p>}
  </section>;
});
