"use client";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { formatBytes } from "@/lib/storage";
import type { StorageCategory } from "@/lib/types";
import { Icon } from "./icons";
import { useDialog } from "./use-dialog";
import { AccountUsageSummary } from "./account-usage";
import type { DeletionTarget } from "./deletion-dialog";

type ProjectUsage = {id:string;title:string;bytes:number;sources_bytes:number;music_bytes:number;artifacts_bytes:number;objects:number;created_at?:string|null;last_activity_at?:string|null;categories?:StorageCategory[]};
type Usage = {registered_bytes:number; has_active_jobs:boolean; projects:ProjectUsage[];local:null|{bytes:number;files:number;temporary_bytes:number;temporary_files:number;complete:boolean;disk_free_bytes:number|null;disk_total_bytes:number|null};categories?:StorageCategory[];caches?:null|{semantic_bytes:number};cleanup:{minimum_age_days:number;offline_confirmation_required:boolean}};
type CachePlan = {files:number;bytes:number;complete:boolean;token:string;notes:string[]};
type BatchPlan = {items:Array<{project_id:string;ok:boolean;result?:{id:string;bytes:number;files:number;active_jobs:number;uploads_in_progress:number};error?:{code:string;message:string}}>;bytes:number;files:number;blocked:number};
type Sort = "largest" | "smallest" | "oldest" | "recent";
const sorters: Record<Sort, (a: ProjectUsage, b: ProjectUsage) => number> = {
  largest: (a, b) => b.bytes - a.bytes, smallest: (a, b) => a.bytes - b.bytes,
  oldest: (a, b) => (a.created_at ?? "").localeCompare(b.created_at ?? ""), recent: (a, b) => (b.last_activity_at ?? b.created_at ?? "").localeCompare(a.last_activity_at ?? a.created_at ?? ""),
};

export function StoragePanel({onClose,onDelete,onDeleted,onOpenModels}:{onClose:()=>void;onDelete?:(target:DeletionTarget)=>void;onDeleted?:()=>void;onOpenModels?:()=>void}) {
  const dialog=useDialog(onClose), request=useRef<AbortController|null>(null);
  const [usage,setUsage]=useState<Usage|null>(null), [error,setError]=useState(""), [busy,setBusy]=useState(false), [notice,setNotice]=useState("");
  const [sort,setSort]=useState<Sort>("largest"), [selected,setSelected]=useState<string[]>([]);
  const [cache,setCache]=useState<CachePlan|null>(null), [cacheConfirmed,setCacheConfirmed]=useState(false);
  const [batch,setBatch]=useState<BatchPlan|null>(null), [batchConfirmed,setBatchConfirmed]=useState(false);
  async function refresh() {
    request.current?.abort(); const controller=new AbortController(); request.current=controller; setBusy(true); setError("");
    try {const result=await api<Usage>("/v1/storage/usage",{signal:controller.signal}); if (!controller.signal.aborted) {setUsage(result); setSelected(previous=>previous.filter(id=>result.projects.some(p=>p.id===id)));}}
    catch (cause) {if (!controller.signal.aborted) setError((cause as Error).message);} finally {if (!controller.signal.aborted) setBusy(false);}
  }
  useEffect(() => {void refresh(); return () => request.current?.abort();}, []);
  async function action(run: () => Promise<void>) {
    setBusy(true); setError(""); setNotice("");
    try {await run();} catch (cause) {setError((cause as Error).message);} finally {setBusy(false);}
  }
  const previewCache = () => action(async () => {setCacheConfirmed(false); setCache(await api<CachePlan>("/v1/storage/cache-cleanup/preview",{method:"POST"}));});
  const cleanCache = () => action(async () => {
    const result=await api<{removed_files:number;removed_bytes:number}>("/v1/storage/cache-cleanup",{method:"POST",body:JSON.stringify({confirmed:true,token:cache!.token})});
    setCache(null); setCacheConfirmed(false); await refresh(); setNotice(`${result.removed_files} arquivos de cache removidos · ${formatBytes(result.removed_bytes)} liberados.`);
  });
  const previewBatch = () => action(async () => {setBatchConfirmed(false); setBatch(await api<BatchPlan>("/v1/deletions/batch-preview",{method:"POST",body:JSON.stringify({project_ids:selected})}));});
  const ready = batch?.items.filter(item=>item.ok && item.result && !item.result.active_jobs && !item.result.uploads_in_progress) ?? [];
  const executeBatch = () => action(async () => {
    const result=await api<{items:Array<{operation_id:string;ok:boolean;error?:{message:string}}>;deleted:number}>("/v1/deletions/batch-execute",{method:"POST",body:JSON.stringify({operation_ids:ready.map(item=>item.result!.id),confirmed:true})});
    const failed=result.items.filter(item=>!item.ok);
    setBatch(null); setBatchConfirmed(false); setSelected([]); await refresh(); onDeleted?.();
    setNotice(`${result.deleted} projetos excluídos.${failed.length ? ` ${failed.length} não puderam ser excluídos: ${failed[0].error?.message ?? "gere uma nova prévia"}` : ""}`);
  });
  const projects = usage ? [...usage.projects].sort(sorters[sort]) : [];
  const title = (id: string) => usage?.projects.find(p=>p.id===id)?.title ?? "Projeto";
  return <div className="modal-backdrop"><section {...dialog} role="dialog" aria-modal="true" aria-labelledby="storage-title" className="modal storage-modal">
    <div className="modal-header"><div><span className="eyebrow">SEU AMBIENTE LOCAL</span><h2 id="storage-title">Armazenamento</h2></div><button className="icon-button" onClick={onClose} aria-label="Fechar armazenamento"><Icon name="close"/></button></div>
    <AccountUsageSummary/>
    <p className="muted micro">Consulte o uso de espaço. Toda remoção mostra uma prévia e pede confirmação.</p>
    <button className="button secondary small" disabled={busy} onClick={() => void refresh()}>{busy ? "Medindo…" : "Atualizar espaço"}</button>
    {error && <p role="alert" className="notice error">{error}</p>}{notice && <p role="status" className="notice">{notice}</p>}
    {usage && <><div className="storage-metrics"><div><span>Mídia registrada nos projetos</span><strong>{formatBytes(usage.registered_bytes)}</strong></div><div><span>Arquivos locais medidos</span><strong>{usage.local ? formatBytes(usage.local.bytes) : "Indisponível"}</strong></div><div><span>Temporários de processamento</span><strong>{usage.local ? formatBytes(usage.local.temporary_bytes) : "Indisponível"}</strong></div><div><span>Espaço livre no disco do armazenamento</span><strong>{usage.local?.disk_free_bytes != null ? formatBytes(usage.local.disk_free_bytes) : "Indisponível"}</strong></div></div>
      {usage.local && !usage.local.complete && <p className="notice" role="status">Medição parcial: alguns arquivos não puderam ser lidos ou o limite da consulta foi atingido. Os números locais são um mínimo observado.</p>}
      {!!usage.categories?.length && <><h3>Por tipo</h3><ul className="storage-categories" aria-label="Uso por tipo">{usage.categories.map(item=><li key={item.id}><span>{item.label}</span><strong>{formatBytes(item.bytes)}</strong></li>)}</ul></>}
      <div className="section-heading"><h3>Por projeto</h3><label>Ordenar<select value={sort} onChange={event=>setSort(event.target.value as Sort)}><option value="largest">Maior</option><option value="smallest">Menor</option><option value="oldest">Mais antigo</option><option value="recent">Mais recente</option></select></label></div>
      {projects.length ? <ul className="storage-projects">{projects.map(p=><li key={p.id}><label className="checkbox-row"><input type="checkbox" aria-label={`Selecionar ${p.title}`} checked={selected.includes(p.id)} disabled={busy || selected.length>=20 && !selected.includes(p.id)} onChange={event=>{setBatch(null); setSelected(previous=>event.target.checked ? [...previous,p.id] : previous.filter(id=>id!==p.id));}}/><strong>{p.title}</strong></label><span>{formatBytes(p.bytes)} · {p.objects} registros</span>
        <small>{p.categories?.length ? p.categories.map(item=>`${item.label} ${formatBytes(item.bytes)}`).join(" · ") : `Fontes ${formatBytes(p.sources_bytes)} · músicas ${formatBytes(p.music_bytes)} · exports e recursos ${formatBytes(p.artifacts_bytes)}`}</small>
        {onDelete && <button className="button secondary small" onClick={()=>onDelete({id:p.id,scope:"projects",label:p.title})}>Prévia de exclusão</button>}</li>)}</ul> : <p className="muted">Nenhum projeto cadastrado.</p>}
      {selected.length > 0 && <div className="storage-batch"><button className="button secondary small" disabled={busy} onClick={()=>void previewBatch()}>Prévia de exclusão dos {selected.length} selecionados</button>
        {batch && <div role="status"><p>{formatBytes(batch.bytes)} em {batch.files} arquivos a remover.</p>
          <ul>{batch.items.map(item=><li key={item.project_id} className="micro">{title(item.project_id)}: {item.ok && item.result ? item.result.active_jobs ? `${item.result.active_jobs} jobs ativos; use a prévia individual para cancelá-los` : item.result.uploads_in_progress ? "upload em andamento" : formatBytes(item.result.bytes) : item.error?.message ?? "indisponível"}</li>)}</ul>
          {ready.length < batch.items.length && <p className="notice micro">Projetos bloqueados não serão excluídos; os demais seguem independentes.</p>}
          <label className="checkbox-row"><input type="checkbox" checked={batchConfirmed} disabled={busy || !ready.length} onChange={event=>setBatchConfirmed(event.target.checked)}/>Conferi a prévia e confirmo a exclusão permanente de {ready.length} projetos.</label>
          <button className="button primary small" disabled={busy || !batchConfirmed || !ready.length} onClick={()=>void executeBatch()}>Excluir selecionados</button></div>}</div>}
      {onOpenModels && <p className="micro muted">Modelos de IA e seus caches ficam fora dos projetos. <button type="button" className="button subtle small" onClick={onOpenModels}>Gerenciar modelos</button></p>}
      <details className="storage-cleanup"><summary>Limpar cache não usado</summary><p>Caches são recriados automaticamente quando necessários (por exemplo, embeddings visuais). Vídeos, cortes, músicas e recursos não são afetados.</p>
        {usage.caches && <p className="micro">Cache semântico atual: {formatBytes(usage.caches.semantic_bytes)}.</p>}
        <button className="button secondary small" disabled={busy || usage.has_active_jobs} onClick={()=>void previewCache()}>Prévia da limpeza de cache</button>
        {usage.has_active_jobs && <p className="micro muted">Disponível quando não houver processamento ativo.</p>}
        {cache && <div role="status"><p>{cache.files} arquivos · {formatBytes(cache.bytes)} a liberar.{cache.complete ? "" : " A varredura foi parcial."}</p>{cache.notes.map(text=><p key={text} className="micro muted">{text}</p>)}
          <label className="checkbox-row"><input type="checkbox" checked={cacheConfirmed} disabled={busy || !cache.files} onChange={event=>setCacheConfirmed(event.target.checked)}/>Confirmo a limpeza do cache listado.</label>
          <button className="button primary small" disabled={busy || !cacheConfirmed || !cache.files} onClick={()=>void cleanCache()}>Limpar cache</button></div>}</details>
      <details className="storage-cleanup"><summary>Limpeza controlada de temporários</summary><p>Temporários não são automaticamente descartáveis. A ferramenta local gera uma prévia e exige confirmação antes de remover arquivos sem referência com mais de {usage.cleanup.minimum_age_days} dias.</p>
        {usage.has_active_jobs && <p role="status" className="notice">Há processamento ativo. Aguarde todos os jobs terminarem antes da manutenção.</p>}
        <p>Na pasta do app, use <code>.\Limpar-Temporarios.ps1</code> para preparar o plano. Depois confira a prévia e execute o mesmo comando com <code>-Apply -Plan caminho-do-plano</code>, conforme as instruções exibidas.</p><p className="micro">A aplicação exige sessão de terminal interativa, pausa os serviços que escrevem arquivos e os retoma depois. A manutenção de temporários sem ownership registrado é feita pelo terminal. A exclusão de projetos usa a prévia na interface. Vídeos originais, MP4s publicados, músicas, cache externo e arquivos referenciados permanecem protegidos.</p></details>
    </>}
  </section></div>;
}
