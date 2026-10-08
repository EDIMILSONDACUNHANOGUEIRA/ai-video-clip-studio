import { stages, scopeLabels, type AutoEditWorkflow, type Job } from "@/lib/types";
import { api } from "@/lib/api";
import { isAutoEditing } from "@/lib/jobs";
import { Icon } from "./icons";
import { memo, useRef, useState } from "react";
export const JobPanel = memo(function JobPanel({ jobs, onAutoEditCancelled }: { jobs: Job[]; onAutoEditCancelled?:(id:string,workflow:AutoEditWorkflow)=>void }) {
  const cancelling = useRef(new Set<string>());
  const [pending, setPending] = useState<string[]>([]), [cancelError, setCancelError] = useState("");
  async function cancel(job:Job) {
    if (!isAutoEditing(job) || cancelling.current.has(job.id)) return;
    cancelling.current.add(job.id);setPending([...cancelling.current]);setCancelError("");
    try {
      const result = await api<{auto_edit:AutoEditWorkflow;requested:boolean;requires_worker_ack:boolean}>(`/v1/jobs/${job.id}/auto-edit/cancel`,{method:"POST",body:JSON.stringify({})});
      onAutoEditCancelled?.(job.id,result.auto_edit);
    } catch(cause) {setCancelError((cause as Error).message);}
    finally {cancelling.current.delete(job.id);setPending([...cancelling.current]);}
  }
  const [requested, setRequested] = useState<string[]>([]);
  async function cancelJob(job:Job) {
    if (cancelling.current.has(job.id)) return;
    cancelling.current.add(job.id);setPending([...cancelling.current]);setCancelError("");
    try {await api<Job>(`/v1/jobs/${job.id}/cancel`,{method:"POST"});setRequested(current=>[...current,job.id]);}
    catch(cause) {setCancelError((cause as Error).message);}
    finally {cancelling.current.delete(job.id);setPending([...cancelling.current]);}
  }
  return <section className="panel job-panel"><div className="section-heading"><div><span className="eyebrow">02 · PROCESSAMENTO</span><h2>Da fonte ao corte</h2></div><Icon name="settings"/></div>
    {!jobs.length ? <div className="job-empty"><Icon name="clock" size={28}/><p>Os jobs aparecerão aqui.<br/><span>Você pode sair e retomar o acompanhamento depois.</span></p></div> : <div className="job-list">{jobs.map(job => {
      const retryPending = job.status === "PENDING" && !!job.error;
      const state = job.status === "COMPLETED" ? "Concluído" : job.status === "FAILED" ? "Falhou" : retryPending ? "Na fila para retomar" : job.status === "PENDING" ? "Na fila" : "Em andamento";
      const stage = job.status === "COMPLETED" && job.producer?.status === "FALLBACK" ? "Concluído com a seleção por regras · IA indisponível nesta tentativa" : retryPending ? "Aguardando retomada · último progresso registrado" : job.status === "PENDING" ? "Aguardando processamento" : stages[job.stage] || "Processando";
      const workflow=job.auto_edit;
      const autoLabel=workflow ? ({waiting_generation:"A edição automática começará após a geração",queued:"Edição automática na fila",editing:"Editando os cortes automaticamente",completed:"Edição automática concluída",partial:"Edição automática concluída com falhas em alguns cortes",failed:"A edição automática falhou",cancelled:"Edição automática cancelada"})[workflow.status] : "";
      return <article className="job-row" key={job.id}><div className="job-top"><span className={`job-state ${job.status.toLowerCase()}`}><Icon name={job.status === "COMPLETED" ? "check" : "clock"} size={16}/>{state}</span><span className="muted micro">{scopeLabels[job.scope] || "Processamento"} · {job.id.slice(0,8)}</span></div><div className="job-stage"><span>{stage}</span><b>{Math.min(100, Math.max(0, job.progress))}%</b></div><div className="progress-track" role="progressbar" aria-label={`Progresso do job ${job.id.slice(0,8)}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={job.progress}><span style={{width: `${Math.min(100, Math.max(0, job.progress))}%`}}/></div>{retryPending && <p role="status" className="muted micro">O processamento foi interrompido e será tentado novamente. Você não precisa gerar outro pedido.</p>}{job.status !== "COMPLETED" && job.status !== "FAILED" && !isAutoEditing(job) && (job.cancel_requested || requested.includes(job.id) ? <p role="status" className="muted micro">Cancelamento solicitado. O processamento para na próxima etapa; a fonte e as versões anteriores são preservadas.</p> : <button type="button" className="button secondary small" disabled={pending.includes(job.id)} onClick={()=>void cancelJob(job)}>{pending.includes(job.id) ? "Cancelando…" : "Cancelar processamento"}</button>)}{job.status === "FAILED" && job.error && <p role="alert" className="job-error">{job.error.code === "MEDIA_TIMEOUT" || job.error.code === "JOB_TIMEOUT" ? "O processamento da mídia excedeu o limite de tempo desta tentativa. O vídeo original foi preservado. Você pode gerar um novo pedido para reprocessá-lo." : job.error.message || "O processamento falhou."} <span>{job.error.code}</span></p>}{job.outcome === "no_eligible_candidates" && <p className="muted micro">A análise terminou sem trechos elegíveis para esta duração.</p>}{workflow && <div className="auto-edit-progress"><p role="status">{autoLabel}{workflow.total>0 ? ` · ${workflow.completed}/${workflow.total} revisões concluídas` : ""}</p>{workflow.failed>0 && <p className="muted micro">{workflow.failed} corte(s) mantiveram a versão anterior. Confira os jobs de renderização para os detalhes.</p>}{workflow.status==="cancelled" && <p className="muted micro">As etapas futuras foram interrompidas. As versões já concluídas permanecem disponíveis.</p>}{isAutoEditing(job) && onAutoEditCancelled && <button type="button" className="button secondary small" disabled={pending.includes(job.id)} onClick={()=>void cancel(job)}>{pending.includes(job.id) ? "Cancelando…" : "Cancelar edição automática"}</button>}</div>}</article>;
    })}</div>}
    {cancelError && <p role="alert" className="notice error">{cancelError}</p>}<p className="job-footnote"><span className="status-dot"/> Filas por tipo de tarefa · estado recuperado do banco · atualização automática</p>
  </section>;
});
