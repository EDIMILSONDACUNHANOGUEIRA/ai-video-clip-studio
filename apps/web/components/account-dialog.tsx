"use client";
import { useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import type { AccountInfo } from "@/lib/types";
import { AccountUsageSummary } from "./account-usage";
import { Icon } from "./icons";
import { useDialog } from "./use-dialog";

/** "Minha conta" in cloud mode (docs/ACCOUNTS.md): change the password or the email. Both ask for the
 * current password; a new email only replaces the old one after the link sent to it is opened. */
export function AccountDialog({account, onClose}: {account: AccountInfo; onClose: () => void}) {
  const dialog = useDialog(onClose);
  const [current, setCurrent] = useState(""), [next, setNext] = useState(""), [repeat, setRepeat] = useState("");
  const [emailPassword, setEmailPassword] = useState(""), [newEmail, setNewEmail] = useState("");
  const [busy, setBusy] = useState<"" | "password" | "email">("");
  const [message, setMessage] = useState<{kind: "error" | "success"; text: string; area: "password" | "email"} | null>(null);
  async function changePassword(event: FormEvent) {
    event.preventDefault(); setMessage(null);
    if (next !== repeat) {setMessage({kind: "error", text: "As duas senhas novas não são iguais.", area: "password"}); return;}
    setBusy("password");
    try {
      await api("/v1/account/password", {method: "POST", body: JSON.stringify({current_password: current, new_password: next})});
      setMessage({kind: "success", text: "Senha alterada. As sessões em outros aparelhos foram encerradas.", area: "password"});
    } catch (cause) {setMessage({kind: "error", text: (cause as Error).message, area: "password"});}
    finally {setBusy(""); setCurrent(""); setNext(""); setRepeat("");}
  }
  async function changeEmail(event: FormEvent) {
    event.preventDefault(); setMessage(null); setBusy("email");
    try {
      const answer = await api<{message: string}>("/v1/account/email", {method: "POST", body: JSON.stringify({current_password: emailPassword, new_email: newEmail})});
      setMessage({kind: "success", text: answer.message, area: "email"}); setNewEmail("");
    } catch (cause) {setMessage({kind: "error", text: (cause as Error).message, area: "email"});}
    finally {setBusy(""); setEmailPassword("");}
  }
  const feedback = (area: "password" | "email") => message?.area === area &&
    <p role={message.kind === "error" ? "alert" : "status"} className={`notice ${message.kind}`}>{message.text}</p>;
  return <div className="modal-backdrop"><section {...dialog} role="dialog" aria-modal="true" aria-labelledby="account-title" className="modal storage-modal account-modal">
    <div className="modal-header"><div><span className="eyebrow">SUA CONTA</span><h2 id="account-title">Minha conta</h2><p className="muted micro">{account.email}</p></div>
      <button className="icon-button" onClick={onClose} aria-label="Fechar minha conta"><Icon name="close"/></button></div>
    <AccountUsageSummary/>
    <form onSubmit={changePassword} className="account-section" aria-labelledby="account-password-title">
      <h3 id="account-password-title">Trocar a senha</h3>
      <label htmlFor="account-current">Senha atual</label><input id="account-current" type="password" autoComplete="current-password" required maxLength={256} value={current} onChange={event => setCurrent(event.target.value)}/>
      <label htmlFor="account-next">Nova senha</label><input id="account-next" type="password" autoComplete="new-password" required minLength={12} maxLength={256} value={next} onChange={event => setNext(event.target.value)}/>
      <label htmlFor="account-repeat">Repita a nova senha</label><input id="account-repeat" type="password" autoComplete="new-password" required minLength={12} maxLength={256} value={repeat} onChange={event => setRepeat(event.target.value)}/>
      {feedback("password")}
      <button type="submit" className="button secondary" disabled={busy !== ""}>{busy === "password" ? "Salvando…" : "Salvar nova senha"}</button>
    </form>
    <form onSubmit={changeEmail} className="account-section" aria-labelledby="account-email-title">
      <h3 id="account-email-title">Trocar o e-mail</h3>
      <p className="muted micro">Enviaremos um link para o novo endereço. O e-mail da conta só muda depois que o link for aberto.</p>
      <label htmlFor="account-new-email">Novo e-mail</label><input id="account-new-email" type="email" autoComplete="email" required maxLength={320} value={newEmail} onChange={event => setNewEmail(event.target.value)}/>
      <label htmlFor="account-email-password">Senha atual</label><input id="account-email-password" type="password" autoComplete="current-password" required maxLength={256} value={emailPassword} onChange={event => setEmailPassword(event.target.value)}/>
      {feedback("email")}
      <button type="submit" className="button secondary" disabled={busy !== ""}>{busy === "email" ? "Enviando…" : "Enviar link de confirmação"}</button>
    </form>
  </section></div>;
}

/** Shown while the account's email is not confirmed: work is blocked until then (docs/ACCOUNTS.md). */
export function VerifyEmailBanner({email}: {email: string | null}) {
  const [state, setState] = useState<"idle" | "sending" | "sent" | "error">("idle"), [error, setError] = useState("");
  async function resend() {
    setState("sending"); setError("");
    try {await api("/v1/auth/email/resend", {method: "POST"}); setState("sent");}
    catch (cause) {setState("error"); setError((cause as Error).message);}
  }
  return <div className="notice warning verify-banner" role="status">
    <span><strong>Confirme seu e-mail para começar.</strong> Enviamos um link para {email || "o seu e-mail"}. Enquanto isso, você pode explorar o Studio, mas não enviar nem editar vídeos.</span>
    {state === "sent" ? <span>Enviamos um novo link.</span> : <button type="button" className="button secondary small" disabled={state === "sending"} onClick={() => void resend()}>{state === "sending" ? "Enviando…" : "Reenviar e-mail"}</button>}
    {state === "error" && <span role="alert">{error}</span>}
  </div>;
}
