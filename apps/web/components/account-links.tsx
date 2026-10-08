"use client";
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { api } from "@/lib/api";
import { Icon } from "./icons";

/** Pages opened from the account emails (docs/ACCOUNTS.md). The single-use token arrives in the URL
 * fragment (never sent to a server) and is removed from the address bar as soon as it is read. */
export function useLinkToken(): string | null | undefined {
  const [token, setToken] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    const value = new URLSearchParams(window.location.hash.slice(1)).get("token");
    setToken(value && /^[A-Za-z0-9_-]{43}$/.test(value) ? value : null);
    window.history.replaceState(null, "", window.location.pathname);
  }, []);
  return token;
}

function Shell({title, children}: {title: string; children: ReactNode}) {
  return <main className="login-page account-link-page"><div className="login-form-wrap"><section className="login-form">
    <a className="brand" href="/"><span className="brand-mark"><Icon name="spark" size={22}/></span><span>Clip<span className="brand-light">Studio</span></span></a>
    <h2>{title}</h2>{children}
  </section></div></main>;
}

const missing = "Este link está incompleto. Abra o link mais recente que enviamos por e-mail.";

export function ConfirmEmail() {
  const token = useLinkToken();
  const [state, setState] = useState<"pending" | "done" | "failed">("pending"), [message, setMessage] = useState("");
  useEffect(() => {
    if (token === undefined) return;
    if (token === null) {setState("failed"); setMessage(missing); return;}
    api("/v1/auth/email/verify", {method: "POST", body: JSON.stringify({token})})
      .then(() => setState("done")).catch(cause => {setState("failed"); setMessage((cause as Error).message);});
  }, [token]);
  return <Shell title="Confirmação de e-mail">
    {state === "pending" && <p role="status">Confirmando seu e-mail…</p>}
    {state === "done" && <><p role="status" className="notice success">E-mail confirmado. Agora você já pode enviar e editar vídeos.</p><a className="button primary wide" href="/">Ir para o Studio</a></>}
    {state === "failed" && <><p role="alert" className="notice error">{message}</p><a className="button secondary wide" href="/">Voltar ao Studio</a></>}
  </Shell>;
}

export function ResetPassword() {
  const token = useLinkToken();
  const [password, setPassword] = useState(""), [repeat, setRepeat] = useState("");
  const [state, setState] = useState<"form" | "done">("form"), [error, setError] = useState(""), [pending, setPending] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault(); setError("");
    if (password !== repeat) {setError("As duas senhas não são iguais."); return;}
    setPending(true);
    try {await api("/v1/auth/password/reset", {method: "POST", body: JSON.stringify({token, password})}); setState("done");}
    catch (cause) {setError((cause as Error).message);}
    finally {setPending(false); setPassword(""); setRepeat("");}
  }
  if (token === null) return <Shell title="Redefinir a senha"><p role="alert" className="notice error">{missing}</p><a className="button secondary wide" href="/">Voltar ao Studio</a></Shell>;
  if (state === "done") return <Shell title="Senha alterada"><p role="status" className="notice success">Sua nova senha já vale. As sessões abertas em outros aparelhos foram encerradas.</p><a className="button primary wide" href="/">Entrar com a nova senha</a></Shell>;
  return <Shell title="Escolha uma nova senha"><form onSubmit={submit} className="account-link-form">
    <p>Use pelo menos 12 caracteres. O link vale uma única vez.</p>
    <label htmlFor="reset-password">Nova senha</label><input id="reset-password" type="password" autoComplete="new-password" minLength={12} maxLength={256} required value={password} onChange={event => setPassword(event.target.value)}/>
    <label htmlFor="reset-repeat">Repita a nova senha</label><input id="reset-repeat" type="password" autoComplete="new-password" minLength={12} maxLength={256} required value={repeat} onChange={event => setRepeat(event.target.value)}/>
    {error && <p role="alert" className="notice error">{error}</p>}
    <button type="submit" className="button primary wide" disabled={pending || !token}>{pending ? "Salvando…" : "Salvar nova senha"}</button>
  </form></Shell>;
}

export function ConfirmNewEmail() {
  const token = useLinkToken();
  const [state, setState] = useState<"ask" | "done">("ask"), [error, setError] = useState(""), [pending, setPending] = useState(false);
  async function confirm() {
    setPending(true); setError("");
    try {await api("/v1/auth/email/confirm-change", {method: "POST", body: JSON.stringify({token})}); setState("done");}
    catch (cause) {setError((cause as Error).message);}
    finally {setPending(false);}
  }
  if (token === null) return <Shell title="Novo e-mail"><p role="alert" className="notice error">{missing}</p><a className="button secondary wide" href="/">Voltar ao Studio</a></Shell>;
  if (state === "done") return <Shell title="E-mail alterado"><p role="status" className="notice success">Pronto. Entre novamente usando o novo e-mail.</p><a className="button primary wide" href="/">Entrar</a></Shell>;
  // A button, not an automatic request: a link scanner that opens the page does not change the account.
  return <Shell title="Confirme o novo e-mail"><p>Depois da confirmação, este passa a ser o e-mail da sua conta e as sessões abertas são encerradas.</p>
    {error && <p role="alert" className="notice error">{error}</p>}
    <button type="button" className="button primary wide" disabled={pending || !token} onClick={() => void confirm()}>{pending ? "Confirmando…" : "Confirmar novo e-mail"}</button>
  </Shell>;
}
