"use client";

import {useEffect, useRef, useState, type FormEvent} from "react";
import {api} from "@/lib/api";
import {administrativeDownload, centsLabel, dateLabel, type AdminClip, type AdminDashboard,
  type AdminPlan, type AdminProject, type AdminUser, type AuditEvent, type Campaign} from "@/lib/administration";

const pageSize = 50;
type Config = {enabled: boolean; marketing_enabled: boolean};
type Command = (path: string, method: "POST" | "PATCH" | "PUT", body: object) => Promise<boolean>;
const limits = ["storage_bytes", "cpu_render_seconds", "gpu_seconds", "generative_jobs"] as const;
const limitLabels = {storage_bytes: "Armazenamento (bytes)", cpu_render_seconds: "Render CPU (segundos)",
  gpu_seconds: "GPU (segundos)", generative_jobs: "Gerações por período"};
const limitMaximum = {storage_bytes: 8 * 1024 ** 4, cpu_render_seconds: 31536000, gpu_seconds: 31536000, generative_jobs: 100000};
const emptyLimits = {storage_bytes: "", cpu_render_seconds: "", gpu_seconds: "", generative_jobs: ""};
const freshCampaign = {title: "", subject: "Volte a editar com o ClipStudio", body: "Continue seu próximo vídeo com {discount}% de desconto no primeiro mês. Seu cupom é {code} e vale até {expires}.", enabled: false, inactivity_days: 14, discount_percent: 30, validity_days: 7, reason: ""};
function ReasonInput({value, onChange}: {value: string; onChange: (value: string) => void}) {
  return <label>Justificativa para auditoria<input value={value} onChange={event => onChange(event.target.value)} required
    minLength={5} maxLength={300} placeholder="Descreva o motivo desta ação"/></label>;
}
function FinancialMap({values}: {values: Record<string, string | number>}) {
  const rows = Object.entries(values);
  return rows.length ? <ul>{rows.map(([currency, value]) => <li key={currency}>{centsLabel(value, currency)}</li>)}</ul>
    : <p className="muted">Nenhum valor confirmado no período.</p>;
}
function Dashboard({data}: {data: AdminDashboard}) {
  return <section className="account-section" aria-labelledby="admin-dashboard-title"><h2 id="admin-dashboard-title">Visão geral</h2>
    <p className="muted">Valores do período iniciado em {dateLabel(data.period_start)}. Moedas são exibidas separadamente.</p>
    <dl className="grid gap-3 md:grid-cols-4">{Object.entries({Contas: data.users, "Contas ativas": data.active_users,
      "Assinantes ativos": data.active_subscribers, Projetos: data.projects, Vídeos: data.videos, Cortes: data.clips,
      "Jobs com falha": data.jobs_failed, "Visitas consentidas por dia": data.consented_daily_visits}).map(([name, value]) =>
      <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
    <h3>Receita recorrente mensal estimada</h3><FinancialMap values={data.mrr_cents_by_currency}/>
    {data.mrr_unknown_subscriptions > 0 && <p role="status">{data.mrr_unknown_subscriptions} assinatura(s) sem preço ou recorrência suficiente para calcular a receita.</p>}
    <h3>Pagamentos confirmados</h3><FinancialMap values={data.paid_cents_by_currency}/>
    <h3>Reembolsos confirmados</h3><FinancialMap values={data.refunds_cents_by_currency}/>
    <p>Pagamentos com falha: {data.failed_payments} · Cancelamentos confirmados: {data.cancellations}</p>
    <p>Churn: {data.churn_rate === null ? "Indisponível" : `${data.churn_rate}%`}</p><p className="muted micro">{data.churn_note}</p>
    <h3>Uso e estimativas de infraestrutura</h3><ul>{Object.entries(data.usage).map(([name, amount]) => <li key={name}>{name}: {amount}</li>)}</ul>
    <p>CPU: {centsLabel(data.estimated_cost_cents.cpu_render ?? null)} · GPU: {centsLabel(data.estimated_cost_cents.gpu ?? null)}</p>
    <p className="muted micro">{data.cost_note}</p>
    <h3>Funil de utilização</h3><p>Contas: {data.funnel.accounts} → Contas com projeto: {data.funnel.project_owners} → Contas com vídeo: {data.funnel.video_owners} → Assinaturas: {data.funnel.subscribers}</p>
    <h3>Campanhas</h3><p>Configuradas: {data.campaigns.total} · Ofertas enfileiradas: {data.campaigns.queued} · Aberturas consentidas: {data.campaigns.opened} · Cliques consentidos: {data.campaigns.clicked} · Conversões: {data.campaigns.converted}</p>
    <p className="muted micro">Enfileiramento não comprova entrega do e-mail. Aberturas e cliques dependem de consentimento para métricas.</p>
  </section>;
}

function CreateUser({plans, command, busy}: {plans: AdminPlan[]; command: Command; busy: boolean}) {
  const [email, setEmail] = useState(""), [password, setPassword] = useState(""), [role, setRole] = useState("user");
  const [plan, setPlan] = useState("free"), [reason, setReason] = useState("");
  async function submit(event: FormEvent) {
    event.preventDefault();
    try {if (await command("/v1/admin/users", "POST", {email, password, role, plan, reason})) {setEmail(""); setReason("");}}
    finally {setPassword("");}
  }
  return <details className="account-section"><summary>Criar conta</summary><form onSubmit={submit} className="space-y-3">
    <p className="muted">A pessoa ainda precisa confirmar seu e-mail. Esta ação não concede consentimento de marketing.</p>
    <label>E-mail da nova conta<input type="email" required maxLength={320} value={email} onChange={event => setEmail(event.target.value)} autoComplete="off"/></label>
    <label>Senha inicial<input type="password" required minLength={12} maxLength={256} value={password} onChange={event => setPassword(event.target.value)} autoComplete="new-password"/></label>
    <label>Papel da nova conta<select value={role} onChange={event => setRole(event.target.value)}><option value="user">Usuário</option><option value="admin">Administrador</option></select></label>
    <label>Plano inicial<select value={plan} onChange={event => setPlan(event.target.value)}>{plans.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label>
    <ReasonInput value={reason} onChange={setReason}/><button className="button primary" disabled={busy || reason.trim().length < 5}>Criar conta sem confirmação automática</button>
  </form></details>;
}

function UserEditor({user, plans, command, busy, onInspect}: {user: AdminUser; plans: AdminPlan[]; command: Command; busy: boolean; onInspect: (user: AdminUser, reason: string) => void}) {
  const [reason, setReason] = useState(""), [plan, setPlan] = useState(user.plan || "free");
  const [override, setOverride] = useState(false), [values, setValues] = useState(emptyLimits);
  const allowed = !busy && reason.trim().length >= 5;
  return <section className="account-section" aria-labelledby="admin-selected-user"><h3 id="admin-selected-user">Conta selecionada: {user.email}</h3>
    <p>{user.role === "admin" ? "Administrador com quota ilimitada" : "Usuário"} · {user.disabled ? "Bloqueada" : "Ativa"} · {user.email_verified ? "E-mail confirmado" : "E-mail ainda não confirmado"}</p>
    <p>Última atividade: {dateLabel(user.last_seen_at)}</p><ReasonInput value={reason} onChange={setReason}/>
    <div className="flex flex-wrap gap-3 mt-3"><button className="button secondary" disabled={!allowed} onClick={() => void command(`/v1/admin/users/${user.id}`, "PATCH", {disabled: !user.disabled, reason})}>
      {user.disabled ? "Desbloquear conta" : "Bloquear conta"}</button>
      <button className="button secondary" disabled={!allowed} onClick={() => void command(`/v1/admin/users/${user.id}`, "PATCH", {role: user.role === "admin" ? "user" : "admin", reason})}>
        {user.role === "admin" ? "Alterar para usuário" : "Conceder papel de administrador"}</button>
      <button className="button secondary" disabled={!allowed} onClick={() => onInspect(user, reason)}>Consultar projetos com justificativa</button></div>
    <form className="space-y-3 mt-3" onSubmit={event => {event.preventDefault(); void command(`/v1/admin/users/${user.id}/grant`, "POST", {plan, reason,
      ...(override ? Object.fromEntries(limits.map(name => [name, values[name] === "" ? null : Number(values[name])])) : {})});}}>
      <label>Plano para concessão administrativa<select value={plan} onChange={event => setPlan(event.target.value)}>{plans.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label>
      <p className="muted micro">Assinaturas geridas pelo provedor devem ser alteradas no fluxo de cobrança. Os limites individuais existentes são preservados.</p>
      <label><input type="checkbox" checked={override} onChange={event => setOverride(event.target.checked)}/> Substituir limites individuais da conta</label>
      {override && <fieldset><legend>Novos limites individuais</legend>{limits.map(name => <label key={name}>{limitLabels[name]} da conta<input type="number" min={0} max={limitMaximum[name]} step={1} value={values[name]} onChange={event => setValues(current => ({...current, [name]: event.target.value}))}/></label>)}
        <p className="muted micro">Campo vazio remove o limite individual e usa o padrão do plano. Zero impede novo consumo.</p></fieldset>}
      <button className="button secondary" disabled={!allowed || user.disabled}>Conceder plano</button>
    </form></section>;
}

function PlanEditor({plans, busy, command}: {plans: AdminPlan[]; busy: boolean; command: Command}) {
  const [selected, setSelected] = useState<AdminPlan | null>(null), [identifier, setIdentifier] = useState(""), [title, setTitle] = useState("");
  const [period, setPeriod] = useState(30), [reason, setReason] = useState("");
  const [values, setValues] = useState<Record<typeof limits[number], string>>(emptyLimits);
  function select(id: string) {
    const row = plans.find(item => item.id === id) || null; setSelected(row); setIdentifier(id); setTitle(row?.title || ""); setPeriod(row?.period_days ?? 30);
    setValues(Object.fromEntries(limits.map(name => [name, row?.[name] == null ? "" : String(row[name])])) as typeof values); setReason("");
  }
  async function submit(event: FormEvent) {
    event.preventDefault(); if (!/^[a-z][a-z0-9_-]{1,39}$/.test(identifier) || identifier === "local") return;
    const body = {title, period_days: period, reason, ...Object.fromEntries(limits.map(name => [name, values[name] === "" ? null : Number(values[name])]))};
    if (await command(`/v1/admin/plans/${identifier}`, "PUT", body)) {setSelected(null); setIdentifier(""); setTitle(""); setReason("");}
  }
  return <details className="account-section"><summary>Configurar limites dos planos</summary><form onSubmit={submit} className="space-y-3">
    <label>Plano existente<select value={selected?.id || ""} onChange={event => select(event.target.value)}><option value="">Criar um plano</option>{plans.filter(plan => plan.id !== "local").map(plan => <option key={plan.id} value={plan.id}>{plan.title}</option>)}</select></label>
    <label>Identificador do plano<input value={identifier} onChange={event => setIdentifier(event.target.value)} required pattern="[a-z][a-z0-9_-]{1,39}" maxLength={40} readOnly={selected !== null}/></label>
    <label>Nome do plano<input value={title} onChange={event => setTitle(event.target.value)} minLength={3} maxLength={80} required/></label>
    {limits.map(name => <label key={name}>{limitLabels[name]}<input type="number" min={0} max={limitMaximum[name]} step={1} value={values[name]} onChange={event => setValues(current => ({...current, [name]: event.target.value}))}/></label>)}
    <p className="muted micro">Campo vazio significa sem limite para aquela categoria. Zero impede novo consumo. A alteração afeta quem usa os limites padrão desse plano.</p>
    <label>Período da quota (dias)<input type="number" min={1} max={366} step={1} required value={period} onChange={event => setPeriod(Number(event.target.value))}/></label>
    <ReasonInput value={reason} onChange={setReason}/><p className="muted micro">Preços continuam configurados no provedor de cobrança. Este formulário não define valores de assinatura.</p>
    <button className="button secondary" disabled={busy || reason.trim().length < 5}>Salvar configuração do plano</button>
  </form></details>;
}

function CampaignEditor({campaigns, busy, enabled, command}: {campaigns: Campaign[]; busy: boolean; enabled: boolean; command: Command}) {
  const [selected, setSelected] = useState("");
  const [draft, setDraft] = useState(freshCampaign);
  function select(id: string) {
    setSelected(id); const row = campaigns.find(campaign => campaign.id === id);
    // Read responses also contain server timestamps; only closed command fields can be written back.
    setDraft(row ? {title: row.title, subject: row.subject, body: row.body, enabled: row.enabled,
      inactivity_days: row.inactivity_days, discount_percent: row.discount_percent, validity_days: row.validity_days, reason: ""} : freshCampaign);
  }
  async function submit(event: FormEvent) {event.preventDefault(); if (await command(`/v1/admin/campaigns${selected ? `/${selected}` : ""}`, selected ? "PUT" : "POST", draft)) setDraft(current => ({...current, reason: ""}));}
  return <details className="account-section"><summary>Campanhas de retorno</summary>
    {!enabled && <p role="status">O envio de campanhas está desativado na configuração do servidor. Salvar uma campanha não ativa o serviço.</p>}
    <form onSubmit={submit} className="space-y-3"><label>Campanha<select value={selected} onChange={event => select(event.target.value)}><option value="">Nova campanha</option>{campaigns.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label>
      <label>Nome da campanha<input required minLength={3} maxLength={100} value={draft.title} onChange={event => setDraft(current => ({...current, title: event.target.value}))}/></label>
      <label>Assunto<input required minLength={3} maxLength={120} value={draft.subject} onChange={event => setDraft(current => ({...current, subject: event.target.value}))}/></label>
      <label>Mensagem em texto simples<textarea required minLength={10} maxLength={2000} value={draft.body} onChange={event => setDraft(current => ({...current, body: event.target.value}))}/></label>
      <p className="muted micro">Campos disponíveis: {"{discount}"}, {"{code}"} e {"{expires}"}. Links e HTML externos não são aceitos.</p>
      <label>Dias sem atividade<input type="number" required min={1} max={365} value={draft.inactivity_days} onChange={event => setDraft(current => ({...current, inactivity_days: Number(event.target.value)}))}/></label>
      <label>Desconto na primeira cobrança (%)<input type="number" required min={1} max={80} value={draft.discount_percent} onChange={event => setDraft(current => ({...current, discount_percent: Number(event.target.value)}))}/></label>
      <label>Validade da oferta (dias)<input type="number" required min={1} max={30} value={draft.validity_days} onChange={event => setDraft(current => ({...current, validity_days: Number(event.target.value)}))}/></label>
      <label><input type="checkbox" checked={draft.enabled} onChange={event => setDraft(current => ({...current, enabled: event.target.checked}))}/> Habilitar esta campanha</label>
      <ReasonInput value={draft.reason} onChange={value => setDraft(current => ({...current, reason: value}))}/>
      <p className="muted micro">Ofertas são enviadas apenas para contas confirmadas com consentimento de e-mail, sem assinatura paga ativa. Métricas exigem consentimento independente.</p>
      <button className="button secondary" disabled={busy || draft.reason.trim().length < 5}>Salvar campanha</button>
    </form></details>;
}

function Pagination({offset, count, busy, label, onPage}: {offset: number; count: number; busy: boolean; label: string; onPage: (offset: number) => void}) {
  return <nav className="flex flex-wrap gap-3 mt-3" aria-label={`Paginação de ${label}`}><button className="button secondary" disabled={busy || offset === 0} onClick={() => onPage(Math.max(0, offset - pageSize))}>Anterior · {label}</button>
    <span>Página {Math.floor(offset / pageSize) + 1}</span><button className="button secondary" disabled={busy || count < pageSize || offset + pageSize > 1000000} onClick={() => onPage(offset + pageSize)}>Próxima · {label}</button></nav>;
}

export function AdminPanel() {
  const [config, setConfig] = useState<Config | null>(null), [dashboard, setDashboard] = useState<AdminDashboard | null>(null);
  const [plans, setPlans] = useState<AdminPlan[]>([]), [users, setUsers] = useState<AdminUser[]>([]), [events, setEvents] = useState<AuditEvent[]>([]), [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [selected, setSelected] = useState<AdminUser | null>(null), [projects, setProjects] = useState<AdminProject[]>([]), [clips, setClips] = useState<AdminClip[]>([]);
  const [inspection, setInspection] = useState(""), [download, setDownload] = useState<string | null>(null);
  const [usersOffset, setUsersOffset] = useState(0), [auditOffset, setAuditOffset] = useState(0);
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [error, setError] = useState(""), [message, setMessage] = useState("");
  const requests = useRef(new Set<AbortController>()), writing = useRef(false);
  function controller() {const item = new AbortController(); requests.current.add(item); return item;}
  useEffect(() => {
    const current = new AbortController(); requests.current.add(current);
    async function load() {
      try {
        const answer = await api<Config>("/v1/admin/config", {signal: current.signal}); if (current.signal.aborted) return; setConfig(answer);
        if (answer.enabled) {
          const results = await Promise.all([api<AdminDashboard>("/v1/admin/dashboard", {signal: current.signal}), api<AdminPlan[]>("/v1/admin/plans", {signal: current.signal}), api<AdminUser[]>("/v1/admin/users?limit=50&offset=0", {signal: current.signal}), api<AuditEvent[]>("/v1/admin/audit?limit=50&offset=0", {signal: current.signal}), api<Campaign[]>("/v1/admin/campaigns", {signal: current.signal})]);
          if (current.signal.aborted) return; setDashboard(results[0]); setPlans(results[1]); setUsers(results[2]); setEvents(results[3]); setCampaigns(results[4]);
        }
      } catch (cause) {if (!current.signal.aborted) setError((cause as Error).message);}
      finally {requests.current.delete(current); if (!current.signal.aborted) setLoading(false);}
    }
    void load(); return () => {for (const item of requests.current) item.abort(); requests.current.clear();};
  }, []);
  async function refresh(signal: AbortSignal) {
    const results = await Promise.all([api<AdminDashboard>("/v1/admin/dashboard", {signal}), api<AdminPlan[]>("/v1/admin/plans", {signal}), api<AdminUser[]>(`/v1/admin/users?limit=50&offset=${usersOffset}`, {signal}), api<Campaign[]>("/v1/admin/campaigns", {signal})]);
    if (signal.aborted) return; setDashboard(results[0]); setPlans(results[1]); setUsers(results[2]); setCampaigns(results[3]);
    setSelected(current => results[2].find(user => user.id === current?.id) || null);
  }
  const command: Command = async (path, method, body) => {
    if (writing.current) return false; writing.current = true; const request = controller(); setBusy(true); setError(""); setMessage("");
    try {await api(path, {method, body: JSON.stringify(body), signal: request.signal}); if (request.signal.aborted) return false;
      setMessage("Ação concluída e registrada na auditoria.");
      try {await refresh(request.signal);} catch (cause) {if (!request.signal.aborted) setError(`A ação foi concluída; não foi possível atualizar o painel: ${(cause as Error).message}`);}
      return true;
    } catch (cause) {if (!request.signal.aborted) setError((cause as Error).message); return false;}
    finally {requests.current.delete(request); writing.current = false; if (!request.signal.aborted) setBusy(false);}
  };
  async function page(kind: "users" | "audit", offset: number) {
    if (writing.current) return; writing.current = true; const request = controller(); setBusy(true); setError("");
    try {
      const result = await api<AdminUser[] | AuditEvent[]>(`/v1/admin/${kind}?limit=50&offset=${offset}`, {signal: request.signal}); if (request.signal.aborted) return;
      if (kind === "users") {setUsers(result as AdminUser[]); setUsersOffset(offset); setSelected(null); setProjects([]); setClips([]); setDownload(null);} else {setEvents(result as AuditEvent[]); setAuditOffset(offset);}
    } catch (cause) {if (!request.signal.aborted) setError((cause as Error).message);}
    finally {requests.current.delete(request); writing.current = false; if (!request.signal.aborted) setBusy(false);}
  }
  async function inspect(path: string, reason: string, kind: "projects" | "clips" | "download") {
    if (writing.current) return; writing.current = true; const request = controller(); setBusy(true); setError(""); setMessage(""); setDownload(null);
    try {
      const result = await api<AdminProject[] | AdminClip[] | {url: string}>(path, {method: "POST", body: JSON.stringify({reason}), signal: request.signal}); if (request.signal.aborted) return;
      if (kind === "projects") {setProjects(result as AdminProject[]); setClips([]); setInspection(reason);}
      else if (kind === "clips") setClips(result as AdminClip[]);
      else {const url = administrativeDownload((result as {url: string}).url); if (!url) throw new Error("O endereço de download não foi reconhecido."); setDownload(url);}
      setMessage(Array.isArray(result) && result.length === 0 ? "Consulta registrada na auditoria. Nenhum item disponível." : "Consulta concluída e registrada na auditoria.");
    } catch (cause) {if (!request.signal.aborted) setError((cause as Error).message);}
    finally {requests.current.delete(request); writing.current = false; if (!request.signal.aborted) setBusy(false);}
  }
  return <main className="mx-auto max-w-6xl p-6 md:p-10 space-y-6"><a href="/" className="button secondary">← Voltar ao Studio</a><h1>Administração</h1>
    <p className="muted">Acesso administrativo é verificado pelo servidor. Consultas de outros usuários e alterações deixam uma trilha de auditoria.</p>
    {loading && <p role="status">Carregando administração…</p>}{error && <p role="alert" className="notice error">{error}</p>}{message && <p role="status">{message}</p>}
    {config && !config.enabled && <p role="status">A administração está desativada ou sua conta não possui este acesso.</p>}
    {config?.enabled && !loading && <>
      {dashboard && <Dashboard data={dashboard}/>}
      <CreateUser plans={plans} command={command} busy={busy}/><PlanEditor plans={plans} command={command} busy={busy}/>
      <section className="account-section" aria-labelledby="admin-users-title"><h2 id="admin-users-title">Contas</h2><div className="overflow-x-auto"><table><thead><tr><th>E-mail</th><th>Papel</th><th>Plano</th><th>Situação</th><th>Ações</th></tr></thead><tbody>{users.map(user => <tr key={user.id}><td>{user.email}</td><td>{user.role}</td><td>{user.unlimited ? "Ilimitado" : user.plan || "Não informado"}</td><td>{user.disabled ? "Bloqueada" : "Ativa"}</td><td><button className="button secondary" disabled={busy} onClick={() => {setSelected(user); setProjects([]); setClips([]); setDownload(null);}}>Selecionar {user.email}</button></td></tr>)}</tbody></table></div>
        {users.length === 0 && <p>Nenhuma conta nesta página.</p>}<Pagination label="contas" offset={usersOffset} count={users.length} busy={busy} onPage={offset => void page("users", offset)}/>
      </section>
      {selected && <UserEditor key={selected.id} user={selected} plans={plans} command={command} busy={busy} onInspect={(user, reason) => void inspect(`/v1/admin/users/${user.id}/projects`, reason, "projects")}/>}
      {projects.length > 0 && <section className="account-section"><h3>Projetos consultados</h3><p className="muted micro">Até 100 projetos mais recentes. Justificativa: {inspection}</p><ul>{projects.map(project => <li key={project.id}>{project.title} · {dateLabel(project.created_at)} <button className="button secondary" disabled={busy} onClick={() => void inspect(`/v1/admin/projects/${project.id}/clips`, inspection, "clips")}>Consultar cortes de {project.title}</button></li>)}</ul></section>}
      {clips.length > 0 && <section className="account-section"><h3>Cortes consultados</h3><p className="muted micro">Até 100 cortes mais recentes.</p>{clips.map(clip => <details key={clip.id}><summary>Corte {clip.id.slice(0, 8)} · revisão {clip.revision}</summary><pre className="overflow-auto max-h-80">{JSON.stringify(clip.document, null, 2)}</pre>{clip.artifacts?.map(artifact => <button key={artifact.id} className="button secondary" disabled={busy} onClick={() => void inspect(`/v1/admin/artifacts/${artifact.id}/download-url`, inspection, "download")}>Preparar download de {artifact.filename || artifact.kind || "arquivo"}</button>)}</details>)}</section>}
      {download && <p role="status"><a className="button secondary" href={download} download rel="noreferrer">Baixar arquivo autorizado</a> O link expira em poucos minutos.</p>}
      <CampaignEditor campaigns={campaigns} busy={busy} enabled={config.marketing_enabled} command={command}/>
      <section className="account-section" aria-labelledby="admin-audit-title"><h2 id="admin-audit-title">Auditoria</h2><p className="muted micro">Cada consulta desta trilha também é registrada.</p><button className="button secondary" disabled={busy} onClick={() => void page("audit", auditOffset)}>Atualizar auditoria</button>
        <ol>{events.map(event => <li key={event.id}><strong>{event.action}</strong> · {dateLabel(event.occurred_at)}<p>{event.reason}</p><p className="muted micro">Operador: {event.actor_id} · Conta afetada: {event.target_id || "Não se aplica"}</p><details><summary>Detalhes registrados</summary><pre className="overflow-auto">{JSON.stringify(event.details, null, 2)}</pre></details></li>)}</ol>
        <Pagination label="auditoria" offset={auditOffset} count={events.length} busy={busy} onPage={offset => void page("audit", offset)}/>
      </section>
    </>}
  </main>;
}
