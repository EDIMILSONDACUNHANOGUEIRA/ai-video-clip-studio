import type { ReactNode } from "react";

/** Terms and Privacy pages. The text between [colchetes] must be completed by the owner of the site,
 * and the whole text reviewed by a lawyer, before the site is opened to the public (docs/ACCOUNTS.md). */
export function LegalPage({title, version, children}: {title: string; version: string; children: ReactNode}) {
  return <main className="legal-page">
    <a className="brand" href="/"><span>Clip<span className="brand-light">Studio</span></span></a>
    <article>
      <h1>{title}</h1>
      <p className="muted micro">Versão {version}. <a href="/termos">Termos de Uso</a> · <a href="/privacidade">Política de Privacidade</a></p>
      {children}
    </article>
  </main>;
}

export function Section({title, children}: {title: string; children: ReactNode}) {
  return <section><h2>{title}</h2>{children}</section>;
}
