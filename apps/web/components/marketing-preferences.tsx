"use client";

import {useEffect, useRef, useState, type FormEvent} from "react";
import {api} from "@/lib/api";
import type {MarketingPreference} from "@/lib/administration";

/** Both choices are optional and independent. Loading preferences never records a visit. */
export function MarketingPreferences() {
  const [email, setEmail] = useState(false), [analytics, setAnalytics] = useState(false);
  const [loaded, setLoaded] = useState(false), [busy, setBusy] = useState(false);
  const [error, setError] = useState(""), [message, setMessage] = useState("");
  const requests = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController(); requests.current = controller;
    api<MarketingPreference>("/v1/account/marketing", {signal: controller.signal}).then(result => {
      if (controller.signal.aborted) return;
      setEmail(result.email_consent); setAnalytics(result.analytics_consent); setLoaded(true);
    }).catch(cause => {if (!controller.signal.aborted) setError((cause as Error).message);});
    return () => requests.current?.abort();
  }, []);
  async function save(event: FormEvent) {
    event.preventDefault(); if (!loaded || busy) return;
    requests.current?.abort(); const controller = new AbortController(); requests.current = controller;
    setBusy(true); setError(""); setMessage("");
    try {
      const result = await api<MarketingPreference>("/v1/account/marketing", {method: "PUT", signal: controller.signal,
        body: JSON.stringify({email_consent: email, analytics_consent: analytics})});
      if (controller.signal.aborted) return;
      setEmail(result.email_consent); setAnalytics(result.analytics_consent); setMessage("Preferências salvas.");
    } catch (cause) {if (!controller.signal.aborted) setError((cause as Error).message);}
    finally {if (!controller.signal.aborted) setBusy(false);}
  }
  return <form className="account-section" onSubmit={save} aria-labelledby="marketing-preferences-title">
    <h3 id="marketing-preferences-title">Comunicação e privacidade</h3>
    <p className="muted micro">Você pode mudar estas escolhas a qualquer momento. Elas não afetam a edição dos seus vídeos.</p>
    {!loaded && !error && <p role="status">Carregando preferências…</p>}
    <label><input type="checkbox" checked={email} disabled={!loaded || busy} onChange={event => setEmail(event.target.checked)}/> Receber ofertas e lembretes por e-mail</label>
    <label><input type="checkbox" checked={analytics} disabled={!loaded || busy} onChange={event => setAnalytics(event.target.checked)}/> Permitir métricas de visitas e interação com campanhas</label>
    <p className="muted micro">As métricas são opcionais. Os acessos necessários à segurança e ao funcionamento da conta continuam registrados.</p>
    {error && <p role="alert" className="notice error">{error}</p>}
    {message && <p role="status">{message}</p>}
    <button type="submit" className="button secondary" disabled={!loaded || busy}>{busy ? "Salvando preferências…" : "Salvar preferências"}</button>
  </form>;
}
