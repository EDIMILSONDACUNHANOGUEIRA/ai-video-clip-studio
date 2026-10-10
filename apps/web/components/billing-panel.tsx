"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";

type Billing = {enabled: boolean; test_mode: boolean; plan: string; status: string; has_subscription: boolean; cancel_at_period_end: boolean;
  period_end: string | null; plans: {id: "pro" | "studio"; configured: boolean}[]};
type Retention = {enabled: boolean; source_hours: number; edit_days: number; objects: {
  id: string; project_id: string; resource_id: string; kind: string; expires_at: string; remaining_hours: number; bytes: number}[]};

/** Prices come from configured provider ids. A successful redirect does not claim a paid plan. */
export function BillingPanel() {
  const [billing, setBilling] = useState<Billing | null>(null), [retention, setRetention] = useState<Retention | null>(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [message, setMessage] = useState("");
  const [promotion, setPromotion] = useState<string | null>(null);
  const command = useRef<{intent: string; id: string} | null>(null);
  async function load(signal?: AbortSignal) {
    const [plans, files] = await Promise.all([api<Billing>("/v1/billing", {signal}), api<Retention>("/v1/retention", {signal})]);
    setBilling(plans); setRetention(files);
  }
  useEffect(() => {
    const selected = new URLSearchParams(window.location.hash.slice(1)).get("promotion");
    if (selected !== null) {
      window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
      if (/^promo_[A-Za-z0-9]{1,90}$/.test(selected)) setPromotion(selected);
      else setError("O cupom recebido não foi reconhecido. Você pode continuar sem ele.");
    }
    const controller = new AbortController();
    load(controller.signal).catch(cause => {if (cause.name !== "AbortError") setError(cause.message);});
    return () => controller.abort();
  }, []);
  async function action(kind: string, plan?: string) {
    setBusy(true); setError(""); setMessage("");
    try {
      // Keep the same command after a lost/failed response: the provider may already have acted.
      const intent = `${kind}:${plan || ""}:${kind === "checkout" ? promotion || "" : ""}`;
      if (command.current?.intent !== intent) command.current = {intent, id: crypto.randomUUID()};
      const result = await api<{url?: string}>(`/v1/billing/${kind}`, {method: "POST",
        body: JSON.stringify({command_id: command.current.id, ...(plan ? {plan} : {}),
          ...(kind === "checkout" && promotion ? {promotion_id: promotion} : {})})});
      if (result.url) {
        const target = new URL(result.url);
        if (target.protocol !== "https:" || target.username || target.password || (target.port && target.port !== "443") || !["checkout.stripe.com", "billing.stripe.com"].includes(target.hostname)) throw new Error("O endereço do pagamento não foi reconhecido.");
        command.current = null;
        window.location.assign(target.href);
      } else {command.current = null; await load(); setMessage("Solicitação recebida. O plano reflete a confirmação do provedor.");}
    } catch (cause) {setError((cause as Error).message);} finally {setBusy(false);}
  }
  async function download(project: string) {
    setBusy(true); setError("");
    try {
      const result = await api<{url: string}>(`/v1/retention/projects/${project}/bundle`, {method: "POST"});
      if (!/^\/v1\/retention\/bundles\/[A-Za-z0-9_-]+$/.test(result.url)) throw new Error("O link de exportação não foi reconhecido.");
      const link = document.createElement("a"); link.href = `/api/backend${result.url}`;
      link.download = "clip-studio-projeto.zip"; link.rel = "noreferrer"; link.click();
      setMessage("Download iniciado. Se o link expirar, solicite outro após alguns minutos.");
    } catch (cause) {setError((cause as Error).message);} finally {setBusy(false);}
  }
  const projects = [...new Set(retention?.objects.filter(item => item.remaining_hours > 0).map(item => item.project_id) || [])];
  return <main className="mx-auto max-w-4xl p-6 md:p-10 space-y-8">
    <a href="/" className="button">← Voltar ao Studio</a>
    <header><h1>Plano e arquivos</h1><p className="muted">Gerencie sua assinatura e baixe os resultados antes da expiração.</p></header>
    {error && <p role="alert" className="text-red-300">{error}</p>}
    {message && <p role="status">{message}</p>}
    {promotion && <aside className="rounded-lg border border-white/15 p-4 space-y-2"><p>Cupom de retorno selecionado. O desconto será confirmado no checkout da sua conta.</p>
      <button className="button" disabled={busy} onClick={() => setPromotion(null)}>Continuar sem cupom</button></aside>}
    {!billing && !error && <p role="status">Carregando seu plano…</p>}
    {billing && <section className="space-y-4"><h2>Plano atual: {billing.plan === "free" ? "Free" : billing.plan}</h2>
      {!billing.enabled ? <p>Pagamentos ainda não ativados nesta instalação. Os preços de Pro e Studio aguardam configuração.</p> : <>
        <p>Ambiente de teste: os pagamentos não geram cobrança real. Estado da assinatura: {billing.status}.</p>
        {billing.cancel_at_period_end && <p>Renovação cancelada. A assinatura termina em {billing.period_end ? new Date(billing.period_end).toLocaleDateString("pt-BR") : "data aguardando confirmação"}.</p>}
        <p className="muted">Free permite três fontes por período de 30 dias e exporta com marca d’água. O checkout informa o preço configurado antes da confirmação.</p>
        <div className="flex flex-wrap gap-3">{billing.plans.map(plan => <button key={plan.id} className="button primary" disabled={busy || !plan.configured || billing.plan === plan.id}
          onClick={() => action(billing.has_subscription ? "change" : "checkout", plan.id)}>{billing.has_subscription ? "Trocar para" : "Escolher"} {plan.id === "pro" ? "Pro" : "Studio"}{!plan.configured && " · preço pendente"}</button>)}
          <button className="button" disabled={busy || billing.status === "free"} onClick={() => action("portal")}>Gerenciar cobrança</button>
          <button className="button" disabled={busy || !billing.has_subscription || billing.cancel_at_period_end} onClick={() => action("cancel")}>Cancelar renovação</button>
        </div></>}
    </section>}
    {retention && <section className="space-y-4"><h2>Prazo dos arquivos</h2>
      {!retention.enabled ? <p>A expiração automática está desativada. Seus arquivos existentes permanecem preservados.</p> : <>
        <p>Novos originais: {retention.source_hours} horas. Novas edições: {retention.edit_days} dias. A exclusão da fonte preserva os cortes até o prazo deles.</p>
        <ul className="space-y-2">{retention.objects.map(item => <li key={item.id} className="rounded-lg border border-white/15 p-3">
          {item.kind === "source" ? "Original" : "Edição"} · {item.remaining_hours > 0 ? `expira em ${Math.ceil(item.remaining_hours / 24)} dia(s)` : "prazo encerrado"}
          <span className="block muted">{new Date(item.expires_at).toLocaleString("pt-BR")}</span>
        </li>)}</ul>
        {projects.map((project, index) => <button key={project} className="button primary" disabled={busy} onClick={() => download(project)}>Baixar tudo · projeto {index + 1}</button>)}
        {!retention.objects.length && <p>Nenhum novo arquivo sob retenção.</p>}
      </>}
    </section>}
  </main>;
}
