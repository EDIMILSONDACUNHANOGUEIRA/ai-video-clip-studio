"use client";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { formatBytes } from "@/lib/storage";
import { useDialog } from "./use-dialog";
import { Icon } from "./icons";

export type DeletionTarget = {id:string; scope:"projects"|"videos"; label:string};
type Preview = {id:string; status:string; files:number; bytes:number; counts:Record<string,number>; categories:Record<string,number>; friendly_categories?:Array<{id:string;label:string;bytes:number}>; semantic_cache_skipped?:boolean; shared_files_preserved:number; active_jobs:number; uploads_in_progress:number; limitations:string[]};
export function DeletionDialog({target,onClose,onDeleted}:{target:DeletionTarget;onClose:()=>void;onDeleted:()=>void}) {
  const [plan,setPlan]=useState<Preview|null>(null), [confirmed,setConfirmed]=useState(false), [busy,setBusy]=useState(false), [error,setError]=useState(""), [message,setMessage]=useState("");
  const pending=useRef(false), controller=useRef<AbortController|null>(null);
  const dialog=useDialog(()=>{if(!pending.current) onClose();});
  async function refresh() {
    if(pending.current) return;
    controller.current?.abort(); const abort=new AbortController(); controller.current=abort;
    setBusy(true); setError(""); setConfirmed(false); setPlan(null);
    try {const value=await api<Preview>(`/v1/${target.scope}/${target.id}/deletion-preview`,{method:"POST",signal:abort.signal}); if(!abort.signal.aborted) setPlan(value);}
    catch(cause){if(!abort.signal.aborted) setError((cause as Error).message);}
    finally{if(!abort.signal.aborted) setBusy(false);}
  }
  useEffect(()=>{void refresh();return()=>controller.current?.abort();},[target.id,target.scope]);
  async function cancelJobs() {
    if(!plan || pending.current) return;
    pending.current=true;setBusy(true);setError("");
    try{await api(`/v1/deletions/${plan.id}/cancel-jobs`,{method:"POST",body:JSON.stringify({confirmed:true})});setMessage("Cancelamento solicitado. Aguarde os workers pararem e atualize a prévia.");}
    catch(cause){setError((cause as Error).message);}
    finally{pending.current=false;setBusy(false);setConfirmed(false);}
  }
  async function remove() {
    if(!plan || !confirmed || pending.current) return;
    pending.current=true;setBusy(true);setError("");
    try{const result=await api<Preview>(`/v1/deletions/${plan.id}/execute`,{method:"POST",body:JSON.stringify({confirmed:true})});if(result.status==="DONE") onDeleted();}
    catch(cause){setError((cause as Error).message);}
    finally{pending.current=false;setBusy(false);}
  }
  return <div className="modal-backdrop"><section {...dialog} role="dialog" aria-modal="true" aria-labelledby="deletion-title" className="modal storage-modal">
    <div className="modal-header"><h2 id="deletion-title">Excluir {target.scope==="projects"?"projeto":"vídeo"}</h2><button className="icon-button" aria-label="Fechar exclusão" disabled={busy} onClick={onClose}><Icon name="close"/></button></div>
    <p><strong>{target.label}</strong></p><p>A exclusão remove os arquivos e as revisões relacionados. Essa ação não pode ser desfeita.</p>
    {busy && <p role="status">Processando…</p>}{error && <p role="alert" className="notice error">{error}</p>}{message && <p role="status" className="notice">{message}</p>}
    {plan && <><p>{plan.files} arquivos · {formatBytes(plan.bytes)} a remover</p><p>{plan.counts.videos || 0} vídeos · {plan.counts.clips || 0} cortes · {plan.counts.music || 0} músicas</p>
      <ul aria-label="O que será removido">{plan.friendly_categories?.length ? plan.friendly_categories.map(item=><li key={item.id}>{item.label}: {formatBytes(item.bytes)}</li>) : Object.entries(plan.categories).map(([kind,bytes])=><li key={kind}>{kind==="source"?"Originais":kind==="temporary"?"Temporários":kind==="music"?"Músicas":"Recurso "+kind}: {formatBytes(bytes)}</li>)}</ul>
      <p className="micro">Espaço liberado: {formatBytes(plan.bytes)}.</p>
      {plan.semantic_cache_skipped && <p className="micro muted">O cache de busca visual não pôde ser medido por completo; ele pode ser limpo depois no painel Espaço.</p>}
      {!!plan.shared_files_preserved && <p>Arquivos compartilhados preservados: {plan.shared_files_preserved}.</p>}
      {plan.limitations.map(text=><p className="micro muted" key={text}>{text}</p>)}
      {!!plan.uploads_in_progress && <p className="notice">Há uploads em andamento. Aguarde a conclusão.</p>}
      {plan.active_jobs>0 ? <><p className="notice">{plan.active_jobs} jobs precisam parar antes da exclusão.</p><button className="button secondary" disabled={busy} onClick={()=>void cancelJobs()}>Cancelar os jobs relacionados</button></> : <label className="checkbox-row"><input type="checkbox" disabled={busy || !!plan.uploads_in_progress} checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/>Conferi a prévia e confirmo a exclusão permanente.</label>}
      <button className="button secondary" disabled={busy} onClick={()=>void refresh()}>Atualizar prévia</button>{" "}<button className="button primary" disabled={busy || !confirmed || !!plan.active_jobs || !!plan.uploads_in_progress} onClick={()=>void remove()}>Excluir definitivamente</button>
    </>}
  </section></div>;
}
