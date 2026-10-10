"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { subscribeProject, type Resource } from "@/lib/realtime";
import { api, ApiError, forgetSession } from "@/lib/api";
import { platformLabels, presetLabels, type AccountInfo, type AutoEditWorkflow, type Clip, type Job, type Project, type Video } from "@/lib/types";
import { isJobActive } from "@/lib/jobs";
import { DirectorRuntimePanel } from "./director-runtime";
import { ClipCard } from "./clip-card";
import { ClipEditor } from "./editor";
import { Icon } from "./icons";
import { JobPanel } from "./job-panel";
import { Login } from "./login";
import { ProjectForm } from "./project-form";
import { UploadPanel } from "./upload-panel";
import { ConnectionHelp } from "./connection-help";
import { StoragePanel } from "./storage-panel";
import { DeletionDialog, type DeletionTarget } from "./deletion-dialog";
import { BrandKitPanel } from "./brand-kit-panel";
import { HardwarePanel } from "./hardware-panel";
import { ModelManagerPanel } from "./model-manager";
import { ServicesButton } from "./services-panel";
import { AccountDialog, VerifyEmailBanner } from "./account-dialog";
import { CloudNavigation } from "./cloud-navigation";

export function Studio() {
  const [authenticated, setAuthenticated] = useState<boolean | null>(null);
  const [projects, setProjects] = useState<Project[]>([]); const [selected, setSelected] = useState("");
  const [videos, setVideos] = useState<Video[]>([]); const [jobs, setJobs] = useState<Job[]>([]); const [clips, setClips] = useState<Clip[]>([]);
  const [error, setError] = useState(""); const [newProject, setNewProject] = useState(false); const [editing, setEditing] = useState<Clip | null>(null);
  const [workspaceLoading, setWorkspaceLoading] = useState(false);
  const [retryTick, setRetryTick] = useState(0), [storageOpen, setStorageOpen] = useState(false);
  const [brandOpen, setBrandOpen] = useState(false), [hardwareOpen, setHardwareOpen] = useState(false), [modelsOpen, setModelsOpen] = useState(false);
  const [account, setAccount] = useState<AccountInfo | null>(null), [accountOpen, setAccountOpen] = useState(false), [farewell, setFarewell] = useState("");
  useEffect(() => {
    if (!authenticated) {setAccount(null); return;}
    const controller = new AbortController();
    api<AccountInfo>("/v1/auth/me", {signal: controller.signal}).then(value => {if (!controller.signal.aborted && value?.id) setAccount(value);}).catch(() => undefined);
    return () => controller.abort();
  }, [authenticated]);
  const workspaceProject = useRef("");
  const [deletion,setDeletion]=useState<DeletionTarget|null>(null);
  const project = projects.find(item => item.id === selected);
  async function loadProjects(signal?: AbortSignal) {
    try {
      const result = await api<Project[]>("/v1/projects", { signal }); setProjects(result); setAuthenticated(true); setError("");
      const requested = new URLSearchParams(window.location.search).get("project");
      setSelected(previous => result.some(item => item.id === previous) ? previous : result.find(item => item.id === requested)?.id || result[0]?.id || "");
    } catch (cause) {
      if (signal?.aborted) return;
      if (cause instanceof ApiError && cause.status === 401) {setAuthenticated(false); setError(""); setEditing(null); setStorageOpen(false); setBrandOpen(false); setHardwareOpen(false); setProjects([]); setVideos([]); setJobs([]); setClips([]); setSelected(""); workspaceProject.current="";}
      else setError((cause as Error).message);
    }
  }
  useEffect(() => { const controller = new AbortController(); void loadProjects(controller.signal); return () => controller.abort(); }, [retryTick]);
  useEffect(() => {
    if (!authenticated || !selected) return;
    const controller = new AbortController(); let first = true; let loading = false;
    const pending = new Set<Resource>();
    setWorkspaceLoading(true);
    if (workspaceProject.current !== selected) {setVideos([]); setJobs([]); setClips([]); workspaceProject.current=selected;}
    async function refresh(resources: Resource[] = ["jobs", "videos", "clips"]) {
      resources.forEach(resource => pending.add(resource));
      if (loading || controller.signal.aborted) return;
      loading = true;
      const requested = new Set(pending); pending.clear();
      try {
        const [nextVideos, nextJobs, nextClips] = await Promise.all([
          requested.has("videos") ? api<Video[]>(`/v1/projects/${selected}/videos`, { signal: controller.signal }) : null,
          requested.has("jobs") ? api<Job[]>(`/v1/projects/${selected}/jobs`, { signal: controller.signal }) : null,
          requested.has("clips") ? api<Clip[]>(`/v1/projects/${selected}/clips`, { signal: controller.signal }) : null,
        ]);
        if (controller.signal.aborted) return;
        if (nextVideos) setVideos(previous => JSON.stringify(previous) === JSON.stringify(nextVideos) ? previous : nextVideos);
        if (nextJobs) setJobs(previous => JSON.stringify(previous) === JSON.stringify(nextJobs) ? previous : nextJobs);
        if (nextClips) setClips(previous => JSON.stringify(previous) === JSON.stringify(nextClips) ? previous : nextClips);
        setError("");
        if (first && nextClips) { const clipId = new URLSearchParams(window.location.search).get("clip"); const match = nextClips.find(item => item.id === clipId); if (match) setEditing(match); }
      } catch (cause) {
        if (controller.signal.aborted) return;
        if (cause instanceof ApiError && cause.status === 401) {setAuthenticated(false); setStorageOpen(false); setBrandOpen(false); setHardwareOpen(false); setEditing(null); setProjects([]);}
        setError((cause as Error).message);
      } finally {loading = false; if (!controller.signal.aborted) setWorkspaceLoading(false);}
      first = false;
      if (pending.size && !controller.signal.aborted) void refresh([]);
    }
    void refresh(); const unsubscribe = subscribeProject(selected, resources => void refresh(resources));
    return () => {controller.abort(); unsubscribe();};
  }, [authenticated, selected, retryTick]);
  function selectProject(id: string) {setSelected(id); setEditing(null); const query = new URLSearchParams({project: id}); window.history.replaceState(null,"",`/?${query}`);}
  function edit(clip: Clip) {setEditing(clip); window.history.replaceState(null,"",`/?${new URLSearchParams({project: selected, clip: clip.id})}`);}
  const closeEditor = useCallback(() => {setEditing(null); window.history.replaceState(null,"",`/?${new URLSearchParams({project: selected})}`);}, [selected]);
  const saved = useCallback((clip: Clip) => {setClips(previous => previous.map(item => item.id === clip.id ? clip : item));}, []);
  const jobCreated = useCallback((job: Job) => {setJobs(previous => previous.some(item => item.id === job.id && ["COMPLETED", "FAILED"].includes(item.status) && !["COMPLETED", "FAILED"].includes(job.status)) ? previous : [job, ...previous.filter(item => item.id !== job.id)]);}, []);
  const autoEditCancelled = useCallback((id:string,workflow:AutoEditWorkflow)=>{setJobs(previous=>previous.map(job=>job.id===id ? {...job,auto_edit:workflow} : job));},[]);
  const uploaded = useCallback((video: Video) => {setVideos(previous => previous.some(item => item.id === video.id) ? previous.map(item => item.id === video.id ? item.upload_complete && !video.upload_complete ? item : video : item) : [...previous, video]);}, []);
  async function logout() {try {await api("/v1/auth/session", {method: "DELETE"}); setAuthenticated(false); setProjects([]); setSelected(""); setStorageOpen(false); setBrandOpen(false); setHardwareOpen(false); workspaceProject.current=""; setVideos([]); setJobs([]); setClips([]); setEditing(null); window.history.replaceState(null,"","/");} catch (cause) {setError((cause as Error).message);}}
  function retry() {setError(""); setRetryTick(p=>p+1);}
  if (authenticated === null) return error ? <main className="recovery-page"><section><span className="brand-mark"><Icon name="spark" size={28}/></span><h1>Vamos reconectar seu Studio</h1><p role="alert" className="notice error">{error}</p><button className="button primary" onClick={retry}>Tentar novamente</button><ConnectionHelp/></section></main> : <main className="loading-page" role="status"><span className="brand-mark"><Icon name="spark" size={28}/></span><p>Abrindo seu Studio…</p></main>;
  if (!authenticated) return <Login initialError={error} initialNotice={farewell} onEntered={() => {setFarewell(""); return loadProjects();}}/>;
  const active = jobs.filter(isJobActive).length;
  const ready = clips.filter(item => item.artifacts.length).length;
  return <div className="studio-shell"><aside className="sidebar"><a className="brand" href="/"><span className="brand-mark"><Icon name="spark" size={23}/></span><span>Clip<span className="brand-light">Studio</span><small>AI VIDEO WORKSPACE</small></span></a><div className="workspace-label"><span className="status-dot"/> Workspace local</div><nav aria-label="Navegação principal"><a className="nav-link active" href="#workspace"><Icon name="grid"/>Visão geral</a><button className="nav-link" onClick={() => setNewProject(true)}><Icon name="plus"/>Novo projeto</button></nav>{account && <CloudNavigation key={account.id} account={account}/>}<div className="sidebar-heading"><span>SEUS PROJETOS</span><button className="icon-button" aria-label="Criar projeto" onClick={() => setNewProject(true)}><Icon name="plus" size={16}/></button></div><div className="project-nav">{projects.length ? projects.map(item => <button key={item.id} className={`project-link ${selected === item.id ? "selected" : ""}`} onClick={() => selectProject(item.id)}><span className="project-dot"/>{item.title}</button>) : <p className="muted micro">Seu primeiro projeto começa aqui.</p>}</div><div className="sidebar-bottom"><div className="local-card"><Icon name="lock" size={19}/><div><b>Seu ambiente. Seus vídeos.</b><span>Sessão local protegida</span></div></div><button className="operator" onClick={() => void logout()}><span className="avatar">{account?.deployment_mode === "cloud" ? (account.email?.[0] || "C").toUpperCase() : "L"}</span><span><b>{account?.deployment_mode === "cloud" ? "Sua conta" : "Operador local"}</b><small>Encerrar sessão</small></span><Icon name="arrow" size={17}/></button>{account?.deployment_mode === "cloud" && <p className="legal-links muted"><a href="/termos">Termos de Uso</a> · <a href="/privacidade">Privacidade</a></p>}</div></aside>
    <main className="workspace" id="workspace"><header className="topbar"><span>Workspace <span className="muted">/</span> <strong>{project ? project.title : "Visão geral"}</strong></span><div className="topbar-right"><button className="button secondary small" aria-label="Armazenamento" onClick={()=>setStorageOpen(true)}>Espaço</button><button className="button secondary small" onClick={()=>setHardwareOpen(true)}>Recursos locais</button>{(!account || account.role === "admin") && <button className="button secondary small" onClick={()=>setModelsOpen(true)}>Modelos</button>}<ServicesButton/>{account?.deployment_mode === "cloud" && account.email ? <button type="button" className="local-tag account-button" aria-label={`Minha conta: ${account.email}`} onClick={()=>setAccountOpen(true)}><span className="status-dot"/>{account.email}</button> : <span className="local-tag"><span className="status-dot"/>Sessão local</span>}<button className="button primary small" onClick={() => setNewProject(true)}><Icon name="plus" size={16}/>Novo projeto</button></div></header><div className="workspace-content">{account?.deployment_mode === "cloud" && account.email_verified === false && <VerifyEmailBanner email={account.email}/>}<div className="page-heading"><div><span className="eyebrow">SEU ESPAÇO DE CRIAÇÃO</span><h1>{project ? project.title : "Cada vídeo tem uma boa história."}</h1><p>{project ? "Encontre os melhores trechos, revise os detalhes e prepare sua próxima publicação." : "Crie um projeto e transforme seus vídeos em novos formatos."}</p></div><span className="version-tag">STUDIO / 0.3</span></div>
      {error && <div className="notice error" role="alert">{error}<button className="button secondary small" onClick={retry}>Tentar novamente</button></div>}
      {!project ? <section className="welcome-panel"><div className="welcome-art" aria-hidden="true"><Icon name="film" size={64}/><span className="welcome-spark"><Icon name="spark" size={32}/></span></div><span className="eyebrow">COMECE COM UMA IDEIA</span><h2>Um projeto. Muitas possibilidades.</h2><p>Organize seu vídeo original, escolha o formato e acompanhe os cortes gerados no seu ambiente.</p><button className="button primary" onClick={() => setNewProject(true)}><Icon name="plus"/>Criar meu primeiro projeto</button><div className="welcome-steps"><span><b>01</b> Envie seu vídeo</span><span><b>02</b> Gere e revise cortes</span><span><b>03</b> Edite e exporte</span></div></section> : <>
        <div className="project-meta"><button className="button secondary small" onClick={()=>setBrandOpen(true)}>Marca e biblioteca</button><button className="button secondary small" onClick={()=>setDeletion({id:project.id,scope:"projects",label:project.title})}>Prévia de exclusão do projeto</button><span className="pill">{platformLabels[project.platform]}</span><span>{presetLabels[project.duration_preset]}</span><span className="meta-separator"/> <span>{project.style}</span></div><div className="stats-grid"><div className="stat-card"><span className="stat-icon"><Icon name="film"/></span><div><span>Vídeos enviados</span><strong>{videos.length}</strong></div></div><div className="stat-card"><span className="stat-icon violet"><Icon name="spark"/></span><div><span>Cortes com MP4</span><strong>{ready}</strong></div></div><div className="stat-card"><span className="stat-icon orange"><Icon name="clock"/></span><div><span>Jobs ativos</span><strong>{active}<small>{active ? "em processamento" : "tudo em dia"}</small></strong></div></div></div>
        <DirectorRuntimePanel evidenceKey={`${project.id}:${jobs.filter(job=>job.scope==="render" && job.status==="COMPLETED").map(job=>job.id).sort().join(",")}`}/>
        {workspaceLoading && <p role="status" className="muted micro">Recuperando o projeto do banco…</p>}<div className="creation-grid"><UploadPanel key={project.id} project={project} videos={videos} jobs={jobs} onUploaded={uploaded} onJob={jobCreated} onDeleteVideo={video=>setDeletion({id:video.id,scope:"videos",label:"Vídeo selecionado"})}/><JobPanel jobs={jobs} onAutoEditCancelled={autoEditCancelled}/></div>
        <section className="clips-section"><div className="section-heading"><div><span className="eyebrow">03 · SUA SELEÇÃO</span><h2>Cortes do projeto <span className="count-badge">{clips.length}</span></h2></div><span className="muted micro">MP4 vertical · revisões preservadas</span></div>{clips.length ? <div className="clips-grid">{clips.map((clip,index) => <ClipCard key={clip.id} clip={clip} index={index} onEdit={edit}/>)}</div> : <div className="clips-empty"><Icon name="spark" size={30}/><div><h3>Seus cortes aparecerão aqui</h3><p>Envie um vídeo autorizado e clique em “Gerar cortes”. A seleção depende da transcrição e dos trechos elegíveis.</p></div></div>}</section>
      </>}<footer className="workspace-footer"><span>ClipStudio · criação com revisão humana</span><span>Scores heurísticos. Suas escolhas fazem a edição.</span></footer></div></main>
    {newProject && <ProjectForm onClose={() => setNewProject(false)} onCreated={result => {setProjects(previous => [result,...previous]); selectProject(result.id); setNewProject(false);}}/>}
    {editing && <ClipEditor initial={editing} onClose={closeEditor} onSaved={saved} onJob={jobCreated}/>}
    {storageOpen && <StoragePanel onClose={()=>setStorageOpen(false)} onOpenModels={()=>{setStorageOpen(false);setModelsOpen(true);}} onDelete={target=>{setStorageOpen(false); setBrandOpen(false); setHardwareOpen(false);setDeletion(target);}} onDeleted={()=>{setEditing(null);setRetryTick(value=>value+1);void loadProjects();}}/>}
    {brandOpen && project && <BrandKitPanel projectId={project.id} projectTitle={project.title} onClose={()=>setBrandOpen(false)}/>}
    {hardwareOpen && <HardwarePanel onClose={()=>setHardwareOpen(false)}/>}
    {accountOpen && account && <AccountDialog account={account} onClose={()=>setAccountOpen(false)} onDeleted={message=>{forgetSession(); setAccountOpen(false); setAuthenticated(false); setProjects([]); setSelected(""); setError(""); setFarewell(message);}}/>}
    {modelsOpen && <ModelManagerPanel onClose={()=>setModelsOpen(false)}/>}
    {deletion && <DeletionDialog target={deletion} onClose={()=>setDeletion(null)} onDeleted={()=>{setDeletion(null);setEditing(null);setRetryTick(value=>value+1);void loadProjects();}}/>}
  </div>;
}
