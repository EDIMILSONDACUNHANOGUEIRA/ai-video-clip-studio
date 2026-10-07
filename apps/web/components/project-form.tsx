"use client";
import { useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import { platformLabels, presetLabels, type Project } from "@/lib/types";
import { Icon } from "./icons";
import { useDialog } from "./use-dialog";

export function ProjectForm({ onClose, onCreated }: { onClose: () => void; onCreated: (project: Project) => void }) {
  const dialog = useDialog(onClose);
  const [error, setError] = useState(""); const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError("");
    const data = new FormData(event.currentTarget);
    try { const project = await api<Project>("/v1/projects", { method: "POST", body: JSON.stringify({ title: data.get("title"), platform: data.get("platform"), duration_preset: data.get("duration_preset"), style: data.get("style") }) }); onCreated(project); }
    catch (cause) { setError((cause as Error).message); } finally { setBusy(false); }
  }
  return <div className="modal-backdrop"><section {...dialog} className="modal project-modal" role="dialog" aria-modal="true" aria-labelledby="new-project-heading"><div className="modal-header"><div><span className="eyebrow">ORGANIZE SUA HISTÓRIA</span><h2 id="new-project-heading">Novo projeto</h2></div><button className="icon-button" onClick={onClose} aria-label="Fechar novo projeto"><Icon name="close"/></button></div>
    <form onSubmit={submit}><label htmlFor="project-title">Nome do projeto</label><input id="project-title" name="title" placeholder="Ex.: Conversa sobre ciência" maxLength={120} required autoFocus/>
      <div className="field-grid"><div><label htmlFor="project-platform">Plataforma</label><select id="project-platform" name="platform" defaultValue="youtube_shorts">{Object.entries(platformLabels).map(([value,label]) => <option key={value} value={value}>{label}</option>)}</select></div><div><label htmlFor="project-duration">Duração dos cortes</label><select id="project-duration" name="duration_preset" defaultValue="auto">{Object.entries(presetLabels).map(([value,label]) => <option key={value} value={value}>{label}</option>)}</select></div></div>
      <label htmlFor="project-style">Estilo do conteúdo</label><select id="project-style" name="style" defaultValue="podcast"><option value="podcast">Podcast</option><option value="educational">Educacional</option><option value="storytelling">Storytelling</option><option value="gameplay">Gameplay</option><option value="interview">Entrevista</option><option value="dynamic">Dinâmico</option></select>
      {error && <p role="alert" className="notice error">{error}</p>}<div className="modal-actions"><button type="button" className="button secondary" onClick={onClose}>Cancelar</button><button className="button primary" disabled={busy}>{busy ? "Criando…" : "Criar projeto"}<Icon name="arrow"/></button></div>
    </form></section></div>;
}
