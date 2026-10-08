"use client";
import { useEffect, useRef } from "react";

type Options = {sitekey: string; action: string; language: string; theme: "auto"; callback: (token: string) => void;
  "expired-callback": () => void; "error-callback": () => void};
declare global {
  interface Window {turnstile?: {render(element: HTMLElement, options: Options): string; remove(id: string): void}}
}

const SCRIPT = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
let loading: Promise<void> | null = null;

function load(): Promise<void> {
  if (window.turnstile) return Promise.resolve();
  loading ??= new Promise<void>((resolve, reject) => {
    const script = document.createElement("script");
    script.src = SCRIPT; script.async = true;
    script.onload = () => resolve();
    script.onerror = () => {loading = null; reject(new Error("captcha"));};
    document.head.appendChild(script);
  });
  return loading;
}

/** Cloudflare Turnstile (docs/SECURITY.md). Loaded only on the forms that need it and only when the
 * site has a key; each answer is single-use, so the parent remounts it (new ``key``) after a submit. */
export function Turnstile({siteKey, action, onToken}: {siteKey: string; action: "register" | "password_reset"; onToken: (token: string) => void}) {
  const box = useRef<HTMLDivElement>(null);
  const notify = useRef(onToken);
  useEffect(() => {notify.current = onToken;}, [onToken]);
  useEffect(() => {
    let widget: string | undefined, cancelled = false;
    load().then(() => {
      if (cancelled || !box.current || !window.turnstile) return;
      widget = window.turnstile.render(box.current, {sitekey: siteKey, action, language: "pt-br", theme: "auto",
        callback: token => notify.current(token), "expired-callback": () => notify.current(""), "error-callback": () => notify.current("")});
    }).catch(() => notify.current(""));
    return () => {cancelled = true; if (widget && window.turnstile) window.turnstile.remove(widget);};
  }, [siteKey, action]);
  return <div ref={box} className="captcha-box" aria-label="Verificação de segurança"/>;
}
