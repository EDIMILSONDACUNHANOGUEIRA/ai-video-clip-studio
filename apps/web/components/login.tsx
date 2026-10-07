"use client";
import { useEffect, useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import type { AuthConfig } from "@/lib/types";
import { Icon } from "./icons";
import { ConnectionHelp } from "./connection-help";

/** Local installations open with the operator token; cloud mode (docs/CLOUD_MODE.md) with an account. */
export function Login({ onEntered, initialError }: { onEntered: () => Promise<void>; initialError?: string }) {
  const [token, setToken] = useState("");
  const [email, setEmail] = useState(""), [password, setPassword] = useState(""), [registering, setRegistering] = useState(false);
  const [config, setConfig] = useState<AuthConfig | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(initialError || "");
  useEffect(() => {if (initialError) setError(initialError);}, [initialError]);
  useEffect(() => {
    const controller = new AbortController();
    api<AuthConfig>("/v1/auth/config", {signal: controller.signal}).then(value => {if (!controller.signal.aborted && value?.login) setConfig(value);}).catch(() => undefined);
    return () => controller.abort();
  }, []);
  const accounts = config?.login === "password";
  async function submit(event: FormEvent) {
    event.preventDefault(); setPending(true); setError("");
    try {
      if (accounts) {
        await api(registering ? "/v1/auth/register" : "/v1/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });
      } else {
        await api("/v1/auth/session", { method: "POST", body: JSON.stringify({ token }) }); setToken("");
      }
      setPassword(""); await onEntered();
    }
    catch (cause) { setError((cause as Error).message); }
    finally { setToken(""); setPassword(""); setPending(false); }
  }
  async function retrySession() {
    setPending(true); setError("");
    try {await onEntered();} catch (cause) {setError((cause as Error).message);} finally {setPending(false);}
  }
  return <main className="login-page">
    <div className="login-story"><a className="brand" href="/"><span className="brand-mark"><Icon name="spark" size={24}/></span><span>Clip<span className="brand-light">Studio</span><small>AI VIDEO WORKSPACE</small></span></a>
      <div className="login-copy"><span className="eyebrow">DO VÍDEO AO PRÓXIMO CORTE</span><h1>Boas histórias.<br/><span>Novos formatos.</span></h1><p>Transforme seus vídeos em cortes verticais. Revise cada escolha, edite legendas e preserve suas versões.</p>
        <div className="illustration" aria-hidden="true"><div className="illustration-frame"><span className="illustration-orb"/><div className="illustration-caption">Sua história,<br/><b>em destaque.</b></div></div><div className="illustration-wave">{Array.from({length: 28}, (_, index) => <i key={index} style={{height: `${12 + ((index * 17) % 35)}px`}}/>)}</div><span className="illustration-time">IDEIA → REVISÃO → EXPORTAÇÃO</span></div>
      </div><p className="local-note"><span className="status-dot"/> {accounts ? "Seus projetos ficam isolados na sua conta." : "Mídia e processamento no seu ambiente local."}</p></div>
    <div className="login-form-wrap"><form onSubmit={submit} className="login-form"><span className="form-icon"><Icon name="lock" size={26}/></span>
      {accounts ? <>
        <h2>{registering ? "Crie sua conta" : "Entre na sua conta"}</h2><p>{registering ? "Use um e-mail seu e uma senha com pelo menos 12 caracteres." : "Use o e-mail e a senha da sua conta."}</p>
        <label htmlFor="account-email">E-mail</label><input id="account-email" type="email" autoComplete="email" spellCheck={false} value={email} maxLength={320} required onChange={event => setEmail(event.target.value)}/>
        <label htmlFor="account-password">Senha</label><input id="account-password" type="password" autoComplete={registering ? "new-password" : "current-password"} value={password} minLength={registering ? 12 : 1} maxLength={256} required onChange={event => setPassword(event.target.value)}/>
      </> : <>
        <h2>Entre no seu Studio</h2><p>Use o token gerado na configuração local para abrir uma sessão segura.</p>
        <label htmlFor="local-token">Token local</label><input id="local-token" type="password" autoComplete="off" spellCheck={false} value={token} minLength={32} maxLength={256} required onChange={event => setToken(event.target.value)} placeholder="Cole seu token de acesso"/>
      </>}
      {error && <div role="alert" className="notice error">{error}</div>}
      {initialError && <button type="button" className="button secondary wide" disabled={pending} onClick={()=>void retrySession()}>Tentar novamente</button>}
      <button type="submit" className="button primary wide" disabled={pending}>{pending ? "Abrindo sessão…" : accounts ? (registering ? "Criar conta" : "Entrar") : "Entrar no Studio"}<Icon name="arrow"/></button>
      {accounts && config?.registration && <button type="button" className="button subtle wide" disabled={pending} onClick={() => {setRegistering(value => !value); setError("");}}>{registering ? "Já tenho conta" : "Criar uma conta"}</button>}
      <p className="form-footnote">{accounts ? "A senha não fica no navegador. A sessão usa um cookie protegido." : "O token é descartado após o envio. A sessão usa um cookie protegido."}</p>
      {!accounts && <ConnectionHelp/>}
    </form></div>
  </main>;
}
