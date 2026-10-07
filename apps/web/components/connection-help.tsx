"use client";
import { useEffect, useRef, useState } from "react";

const states: Record<string,string> = {ready:"API, banco e fila estão disponíveis. Você pode tentar novamente.",not_ready:"A API está iniciando ou aguarda o banco e a fila. Aguarde os serviços e tente novamente.",unavailable:"Não foi possível alcançar a API. Inicie o Studio na pasta do aplicativo.",configuration_required:"A configuração do servidor Web precisa ser revisada. Consulte o guia de instalação."};
export function ConnectionHelp() {
  const [checking,setChecking] = useState(false), [message,setMessage] = useState("");
  const request=useRef<AbortController|null>(null);
  useEffect(() => {return () => request.current?.abort();}, []);
  async function check() {
    request.current?.abort(); const controller=new AbortController(); request.current=controller;
    setChecking(true); setMessage("");
    try {
      const response = await fetch("/api/status",{cache:"no-store",credentials:"same-origin",signal:AbortSignal.any([controller.signal,AbortSignal.timeout(8000)])});
      const result = response.ok ? await response.json() : {};
      if (!controller.signal.aborted) setMessage(states[result.status] ?? states.unavailable);
    } catch {if (!controller.signal.aborted) setMessage(states.unavailable);} finally {if (!controller.signal.aborted) setChecking(false);}
  }
  return <div className="connection-help"><button type="button" className="button secondary small" disabled={checking} onClick={() => void check()}>{checking ? "Verificando…" : "Verificar serviços"}</button>
    {message && <p role="status" className="micro">{message}</p>}
    <details><summary>Como acessar pela primeira vez</summary><ol><li>Na pasta do aplicativo, execute <code>.\Iniciar-Studio.ps1</code>.</li><li>Abra o arquivo <code>.env</code> dessa pasta e copie apenas o valor de <code>STUDIO_LOCAL_API_TOKEN</code>.</li><li>Cole esse valor no campo Token local e clique em Entrar no Studio.</li></ol><p className="micro">O token é uma credencial desta instalação. O diagnóstico não lê nem mostra esse valor.</p></details>
  </div>;
}
