"use client";

import {useEffect, useRef, useState} from "react";
import {api, ApiError} from "@/lib/api";

type Capability = {offer: string; token: string; open: string | null};
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
const token = /^[a-f0-9]{64}$/;
function readCapability(): Capability | null {
  const fragment = new URLSearchParams(window.location.hash.slice(1));
  // Capabilities never enter storage, query parameters or subsequent referrers.
  window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
  const offer = fragment.get("offer"), secret = fragment.get("token"), open = fragment.get("open");
  if (!offer || !uuid.test(offer) || !secret || !token.test(secret) || (open !== null && !token.test(open))) return null;
  return {offer, token: secret, open};
}
function messageFor(cause: unknown): string {
  if (cause instanceof ApiError && cause.code === "OFFER_EXPIRED") return "Esta oferta expirou. Você pode consultar os planos disponíveis.";
  if (cause instanceof ApiError && cause.code === "LINK_INVALID") return "Este link não está disponível. Confira o endereço recebido.";
  return (cause as Error).message || "Não foi possível validar este link.";
}
function LinkShell({title, children}: {title: string; children: React.ReactNode}) {
  return <main className="mx-auto max-w-xl p-6 md:p-10 space-y-6"><a href="/" className="button secondary">← Voltar ao Studio</a>
    <h1>{title}</h1>{children}<a href="/privacidade" className="muted">Política de Privacidade</a></main>;
}
export function OfferPage() {
  const capability = useRef<Capability | null>(null), initialized = useRef(false), request = useRef<AbortController | null>(null);
  const [ready, setReady] = useState(false), [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [promotion, setPromotion] = useState<{id: string; coupon: string} | null>(null);
  useEffect(() => {
    // StrictMode remounts effects; retain the in-memory capability after clearing the URL.
    if (!initialized.current) {capability.current = readCapability(); initialized.current = true;}
    const selected = capability.current;
    if (!selected) {setError("O link está incompleto ou inválido. Confira o endereço recebido."); return;}
    setReady(true);
    const controller = new AbortController(); request.current = controller;
    if (selected.open) void api(`/v1/marketing/offers/${selected.offer}/open`, {method: "POST", signal: controller.signal,
      body: JSON.stringify({token: selected.open})}).catch(cause => {if (!controller.signal.aborted) setError(messageFor(cause));});
    return () => request.current?.abort();
  }, []);
  async function choose() {
    const selected = capability.current; if (!selected || busy) return;
    request.current?.abort(); const controller = new AbortController(); request.current = controller;
    setBusy(true); setError("");
    try {
      const result = await api<{promotion_id: string | null; coupon: string | null; destination: string | null}>(
        `/v1/marketing/offers/${selected.offer}/click`, {method: "POST", signal: controller.signal, body: JSON.stringify({token: selected.token})});
      if (controller.signal.aborted) return;
      if (result.destination !== "/planos" || !result.promotion_id || !/^promo_[A-Za-z0-9]{1,90}$/.test(result.promotion_id)
        || typeof result.coupon !== "string" || result.coupon.length > 120) throw new Error("A oferta recebida não foi reconhecida.");
      setPromotion({id: result.promotion_id, coupon: result.coupon});
    } catch (cause) {if (!controller.signal.aborted) setError(messageFor(cause));}
    finally {if (!controller.signal.aborted) setBusy(false);}
  }
  return <LinkShell title="Sua oferta de retorno">
    <p>Confira o cupom e o valor final no checkout antes de confirmar seu plano. A oferta está vinculada à conta que recebeu o e-mail.</p>
    {error && <p role="alert" className="notice error">{error}</p>}
    {promotion ? <section className="space-y-4"><p role="status">Cupom disponível: <strong>{promotion.coupon}</strong></p>
      <a className="button primary" href={`/planos#promotion=${promotion.id}`}>Ver planos com este cupom</a></section>
      : <button className="button primary" disabled={!ready || busy} onClick={() => void choose()}>{busy ? "Consultando oferta…" : "Consultar meu cupom"}</button>}
    <p className="muted">Abrir e consultar a oferta só produz métricas se você tiver autorizado essa finalidade nas preferências da conta.</p>
    <a href="/planos" className="button secondary">Ver planos sem cupom</a>
  </LinkShell>;
}
export function UnsubscribePage() {
  const capability = useRef<Capability | null>(null), initialized = useRef(false), request = useRef<AbortController | null>(null);
  const [ready, setReady] = useState(false), [busy, setBusy] = useState(false), [done, setDone] = useState(false), [error, setError] = useState("");
  useEffect(() => {
    if (!initialized.current) {capability.current = readCapability(); initialized.current = true;}
    if (capability.current) setReady(true); else setError("O link está incompleto ou inválido. Você também pode alterar esta escolha em Minha conta.");
    return () => request.current?.abort();
  }, []);
  async function unsubscribe() {
    const selected = capability.current; if (!selected || busy || done) return;
    const controller = new AbortController(); request.current = controller; setBusy(true); setError("");
    try {
      await api("/v1/marketing/unsubscribe", {method: "POST", signal: controller.signal,
        body: JSON.stringify({offer_id: selected.offer, token: selected.token})});
      if (!controller.signal.aborted) {setDone(true); capability.current = null;}
    } catch (cause) {if (!controller.signal.aborted) setError(messageFor(cause));}
    finally {if (!controller.signal.aborted) setBusy(false);}
  }
  return <LinkShell title="Preferências de e-mail"><p>Confirme abaixo para parar de receber ofertas e lembretes. Os e-mails necessários à segurança da conta continuam ativos.</p>
    {error && <p role="alert" className="notice error">{error}</p>}
    {done ? <p role="status">Você não receberá mais ofertas e lembretes por e-mail.</p>
      : <button className="button primary" disabled={!ready || busy} onClick={() => void unsubscribe()}>{busy ? "Salvando escolha…" : "Parar de receber ofertas"}</button>}
  </LinkShell>;
}
