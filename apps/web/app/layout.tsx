import type { Metadata } from "next";
import { connection } from "next/server";
import "./globals.css";
export const metadata: Metadata = { title: "ClipStudio · AI Video Clip Studio", description: "Workspace para gerar, revisar e editar cortes de vídeos autorizados." };
export default async function RootLayout({ children }: Readonly<{children: React.ReactNode}>) {
  // Rendered per request, so every page carries the nonce of its Content Security Policy (proxy.ts).
  await connection();
  return <html lang="pt-BR"><body>{children}</body></html>;
}
