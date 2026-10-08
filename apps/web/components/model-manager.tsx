"use client";
import { useCallback, useEffect, useState } from "react";
import { api, externalUrl } from "@/lib/api";
import { formatBytes } from "@/lib/storage";
import type { ModelJob, ModelManagerStatus, ModelRow, ModelUninstallPreview } from "@/lib/types";
import { Icon } from "./icons";
import { useDialog } from "./use-dialog";

const FINAL = ["COMPLETED", "FAILED", "CANCELLED"];
export const modelStatusLabels: Record<ModelRow["status"], string> = {
  installed: "Instalado", not_installed: "Não instalado", partial: "Incompleto", damaged: "Com problema",
  unavailable: "Fora do Studio", unknown: "Sem informação",
};
const reasons: Record<string, string> = {
  MODEL_NOT_INSTALLABLE: "Não é instalado pelo Studio.", MODEL_MANAGER_OFFLINE: "Gerenciador de modelos desligado.",
  MODEL_JOB_ACTIVE: "Aguarde a tarefa em andamento.", MODEL_ALREADY_INSTALLED: "Já instalado.",
  MODEL_DAMAGED: "Arquivos diferentes do esperado: verifique ou desinstale.", MODEL_DISK_FULL: "Espaço livre insuficiente.",
  MODEL_REQUIRED: "Necessário para a transcrição.", MODEL_IN_USE: "Em uso por um recurso ligado.",
  MODEL_USAGE_UNKNOWN: "Uso não confirmado (worker desligado).", MODEL_NOT_INSTALLED: "Não instalado.",
  MODEL_MANAGED_EXTERNALLY: "Gerenciado fora do Studio.",
};
const jobErrors: Record<string, string> = {
  MODEL_SOURCE_UNREACHABLE: "Sem conexão com a fonte oficial.", MODEL_SOURCE_UNAVAILABLE: "A fonte oficial não entregou o arquivo.",
  MODEL_SOURCE_UNTRUSTED: "A fonte redirecionou para um endereço não permitido; nada foi instalado.",
  MODEL_SOURCE_CHANGED: "O arquivo na fonte oficial mudou; nada foi instalado.",
  MODEL_CHECKSUM_MISMATCH: "O arquivo baixado não confere com o SHA-256 fixado; nada foi instalado.",
  MODEL_FILE_CONFLICT: "Já existe um arquivo diferente no lugar do modelo; nada foi substituído.",
  MODEL_DISK_FULL: "Espaço livre insuficiente.", MODEL_PATH_UNSAFE: "A pasta do modelo contém um atalho ou arquivo inesperado.",
  MODEL_PLAN_CHANGED: "Os arquivos mudaram depois da prévia; nada foi removido.", MODEL_JOB_TIMEOUT: "A tarefa excedeu o tempo limite.",
  MODEL_JOB_CANCELLED: "Tarefa cancelada.", MODEL_JOB_EXPIRED: "O gerenciador não recebeu a tarefa a tempo.",
  MODEL_JOB_STALE: "O gerenciador parou durante a tarefa.", MODEL_ARCHIVE_INVALID: "O pacote oficial não tem o arquivo esperado.",
  MODEL_ARCHIVE_BUDGET: "O pacote oficial excedeu o limite de leitura.", MODEL_QUEUE_UNAVAILABLE: "Não foi possível enviar a tarefa.",
};
const runsOn: Record<string, string> = {cpu: "CPU", cpu_gpu: "CPU ou GPU", gpu: "GPU", comfy: "GPU (ComfyUI)", ollama: "Ollama"};
const commercial: Record<ModelRow["commercial_use"], string> = {allowed: "uso comercial permitido", conditional: "uso comercial condicionado", restricted: "uso comercial restrito"};
const actionLabels: Record<ModelJob["action"], string> = {install: "Instalando", uninstall: "Removendo", verify: "Verificando", clean_cache: "Limpando cache"};

function summary(job: ModelJob, title: string) {
  if (job.status === "COMPLETED") {
    const result = job.result ?? {};
    if (job.action === "install") return `${title} instalado e conferido.`;
    if (job.action === "uninstall") return `${title} removido · ${formatBytes(Number(result.freed_bytes ?? 0))} liberados.`;
    if (job.action === "verify") return (result.mismatched_files as string[] | undefined)?.length ? `${title}: há arquivos diferentes do esperado.` : `${title} conferido por SHA-256.`;
    return `Cache limpo · ${formatBytes(Number(result.removed_bytes ?? 0))} liberados.`;
  }
  return job.status === "CANCELLED" ? "Tarefa cancelada." : jobErrors[job.error_code ?? ""] ?? "A tarefa não pôde ser concluída.";
}

/** Local models: what is installed, size, VRAM and last use; every install, uninstall and cleanup is confirmed. */
export function ModelManagerPanel({onClose}: {onClose: () => void}) {
  const dialog = useDialog(onClose);
  const [status, setStatus] = useState<ModelManagerStatus | null>(null), [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false), [job, setJob] = useState<ModelJob | null>(null);
  const [installing, setInstalling] = useState<ModelRow | null>(null), [accepted, setAccepted] = useState(false);
  const [removal, setRemoval] = useState<{row: ModelRow; plan: ModelUninstallPreview} | null>(null), [typed, setTyped] = useState("");
  const [areas, setAreas] = useState<string[]>([]), [cacheConfirmed, setCacheConfirmed] = useState(false);
  const refresh = useCallback(async (signal?: AbortSignal) => {
    const value = await api<ModelManagerStatus>("/v1/models", {signal});
    if (signal?.aborted || value?.version !== "model-manager-v1") return;
    setStatus(value);
    if (value.job) setJob(value.job);
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    refresh(controller.signal).catch(cause => {if (!controller.signal.aborted) setError((cause as Error).message);});
    return () => controller.abort();
  }, [refresh]);
  const running = job && !FINAL.includes(job.status) ? job.id : null;
  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => {
      api<ModelJob>(`/v1/models/jobs/${running}`).then(next => {
        setJob(next);
        if (FINAL.includes(next.status)) {
          setNotice(summary(next, status?.models.find(row => row.id === next.model_id)?.title ?? "Modelo"));
          void refresh().catch(() => undefined);
        }
      }).catch(() => undefined);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [running, refresh, status]);
  async function act(action: () => Promise<void>) {
    setBusy(true); setError(""); setNotice("");
    try {await action();} catch (cause) {setError((cause as Error).message);} finally {setBusy(false);}
  }
  const install = () => act(async () => {
    const next = await api<ModelJob>(`/v1/models/${installing!.id}/install`, {method: "POST", body: JSON.stringify({license_acknowledged: true, confirmed: true})});
    setJob(next); setInstalling(null); setAccepted(false);
  });
  const verify = (row: ModelRow) => act(async () => {setJob(await api<ModelJob>(`/v1/models/${row.id}/verify`, {method: "POST"}));});
  const previewRemoval = (row: ModelRow) => act(async () => {
    setTyped(""); setRemoval({row, plan: await api<ModelUninstallPreview>(`/v1/models/${row.id}/uninstall-preview`, {method: "POST"})});
  });
  const remove = () => act(async () => {
    const next = await api<ModelJob>(`/v1/models/${removal!.row.id}/uninstall`, {method: "POST", body: JSON.stringify({token: removal!.plan.token, confirm_model_id: typed})});
    setJob(next); setRemoval(null); setTyped("");
  });
  const cleanCache = () => act(async () => {
    setJob(await api<ModelJob>("/v1/models/cache-cleanup", {method: "POST", body: JSON.stringify({areas, confirmed: true})}));
    setAreas([]); setCacheConfirmed(false);
  });
  const cancel = () => act(async () => {setJob(await api<ModelJob>(`/v1/models/jobs/${running}/cancel`, {method: "POST"}));});
  const manager = status?.manager, locked = busy || Boolean(running);
  const percent = job && job.bytes_total ? Math.min(100, Math.round(job.bytes_done / job.bytes_total * 100)) : 0;
  return <div className="modal-backdrop"><section {...dialog} role="dialog" aria-modal="true" aria-labelledby="models-title" className="modal storage-modal models-modal">
    <div className="modal-header"><div><span className="eyebrow">SEU COMPUTADOR</span><h2 id="models-title">Modelos</h2></div><button className="icon-button" onClick={onClose} aria-label="Fechar modelos"><Icon name="close"/></button></div>
    {!status && !error && <p role="status">Consultando…</p>}
    {error && <p role="alert" className="notice error">{error}</p>}
    {notice && <p role="status" className="notice">{notice}</p>}
    {manager && !manager.online && <p className="notice micro" role="status">O gerenciador de modelos está desligado; a lista mostra só o catálogo. Inicie o Studio novamente para instalar ou remover modelos.</p>}
    {manager?.online && <p className="muted micro">Espaço livre no disco dos modelos: {manager.free_bytes === null ? "indisponível" : formatBytes(manager.free_bytes)}{status?.hardware.vram_total_bytes ? ` · VRAM da GPU: ${formatBytes(status.hardware.vram_total_bytes)}` : " · GPU não informada"}.</p>}
    {running && job && <div className="model-job" role="status"><strong>{actionLabels[job.action]}{job.model_id ? ` · ${status?.models.find(row => row.id === job.model_id)?.title ?? job.model_id}` : ""}</strong>
      <progress max={100} value={percent} aria-label="Progresso da tarefa de modelos">{percent}%</progress>
      <span className="micro muted">{job.bytes_total ? `${formatBytes(job.bytes_done)} de ${formatBytes(job.bytes_total)}` : "Preparando…"}</span>
      <button type="button" className="button secondary small" disabled={busy} onClick={() => void cancel()}>Cancelar</button></div>}
    {status && <table className="model-table"><caption className="sr-only">Modelos locais</caption>
      <thead><tr><th scope="col">Modelo</th><th scope="col">Status</th><th scope="col">Tamanho</th><th scope="col">VRAM</th><th scope="col">Instalado?</th><th scope="col">Último uso</th><th scope="col">Ações</th></tr></thead>
      <tbody>{status.models.map(row => {
        const blocked = [row.actions.install, row.actions.uninstall].find(action => !action.allowed && action.reason && ["MODEL_IN_USE", "MODEL_REQUIRED", "MODEL_DISK_FULL", "MODEL_DAMAGED", "MODEL_USAGE_UNKNOWN"].includes(action.reason));
        return <tr key={row.id} className={`model-${row.status}`}>
          <th scope="row"><strong>{row.title}</strong><small className="muted">{row.purpose} {runsOn[row.runs_on] ? `· ${runsOn[row.runs_on]}` : ""}</small>
            {row.in_use_by.length > 0 && <small className="muted">Em uso: {row.in_use_by.join(", ")}</small>}
            {row.note && <small className="muted">{row.note}</small>}</th>
          <td><span className="pill">{modelStatusLabels[row.status]}</span>{row.verified && <small className="muted">SHA-256 conferido</small>}</td>
          <td>{row.size_bytes ? formatBytes(row.size_bytes) : "—"}</td>
          <td>{row.vram_gb ? `${row.vram_gb} GB${row.fits_vram === false ? " · acima da sua GPU" : ""}` : "—"}</td>
          <td>{row.installed ? "Sim" : row.status === "partial" ? "Em parte" : "Não"}</td>
          <td>{row.last_used_at ? new Date(row.last_used_at).toLocaleString("pt-BR") : "Nunca"}</td>
          <td className="model-actions">
            {row.actions.install.allowed && <button type="button" className="button secondary small" disabled={locked} aria-label={`Instalar ${row.title}`} onClick={() => {setInstalling(row); setAccepted(false); setRemoval(null);}}>Instalar</button>}
            {row.actions.verify.allowed && <button type="button" className="button secondary small" disabled={locked} aria-label={`Verificar ${row.title}`} onClick={() => void verify(row)}>Verificar</button>}
            {row.actions.uninstall.allowed && <button type="button" className="button secondary small" disabled={locked} aria-label={`Desinstalar ${row.title}`} onClick={() => {setInstalling(null); void previewRemoval(row);}}>Desinstalar</button>}
            {blocked && <small className="muted">{reasons[blocked.reason!]}</small>}
          </td>
        </tr>;
      })}</tbody></table>}
    {installing && <div className="confirm-box" role="group" aria-label={`Confirmar instalação de ${installing.title}`}>
      <p><strong>Instalar {installing.title}?</strong> Serão baixados {formatBytes(installing.missing_bytes)} das fontes oficiais fixadas; cada arquivo é conferido por SHA-256 antes de entrar na pasta de modelos.</p>
      <p className="micro muted">Licença: <a href={externalUrl(installing.license_url)} target="_blank" rel="noreferrer noopener">{installing.license}</a> · {commercial[installing.commercial_use]}.{installing.note ? ` ${installing.note}` : ""}</p>
      <label className="checkbox-row"><input type="checkbox" checked={accepted} onChange={event => setAccepted(event.target.checked)}/>Li a licença deste modelo e autorizo o download.</label>
      <div className="button-row"><button type="button" className="button primary small" disabled={locked || !accepted} onClick={() => void install()}>Confirmar instalação</button>
        <button type="button" className="button secondary small" onClick={() => setInstalling(null)}>Voltar</button></div>
    </div>}
    {removal && <div className="confirm-box" role="group" aria-label={`Confirmar remoção de ${removal.row.title}`}>
      <p><strong>Desinstalar {removal.row.title}?</strong> {removal.plan.file_count} arquivos · {formatBytes(removal.plan.bytes)}; {formatBytes(removal.plan.freed_bytes)} serão liberados no disco.</p>
      {removal.plan.freed_bytes < removal.plan.bytes && <p className="micro muted">Parte dos arquivos também existe em outra pasta (ligação física); o espaço dela só é liberado quando a última cópia sair.</p>}
      {removal.plan.kept.length > 0 && <p className="micro muted">Mantidos por serem usados por outros modelos: {removal.plan.kept.map(item => item.path).join(", ")}.</p>}
      <label>Digite <code>{removal.row.id}</code> para confirmar<input value={typed} onChange={event => setTyped(event.target.value)} autoComplete="off"/></label>
      <div className="button-row"><button type="button" className="button primary small" disabled={locked || typed !== removal.row.id} onClick={() => void remove()}>Desinstalar</button>
        <button type="button" className="button secondary small" onClick={() => setRemoval(null)}>Voltar</button></div>
    </div>}
    {status && <details className="storage-cleanup"><summary>Limpar cache de modelos</summary>
      <p>Caches são recriados automaticamente quando necessários. Modelos instalados, vídeos e projetos não são afetados.</p>
      {status.cache.map(area => <label key={area.id} className="checkbox-row"><input type="checkbox" checked={areas.includes(area.id)} disabled={locked || !area.files}
        onChange={event => setAreas(current => event.target.checked ? [...current, area.id] : current.filter(item => item !== area.id))}/>{area.title}: {formatBytes(area.bytes)} ({area.files} arquivos). <span className="micro muted">{area.note}</span></label>)}
      <label className="checkbox-row"><input type="checkbox" checked={cacheConfirmed} disabled={locked || !areas.length} onChange={event => setCacheConfirmed(event.target.checked)}/>Confirmo a limpeza das áreas marcadas.</label>
      <button type="button" className="button primary small" disabled={locked || !areas.length || !cacheConfirmed || !manager?.online} onClick={() => void cleanCache()}>Limpar cache</button>
    </details>}
    <p className="muted micro">Nada é baixado ou removido sem a sua confirmação. VRAM e RAM são estimativas para planejar o uso.</p>
  </section></div>;
}
