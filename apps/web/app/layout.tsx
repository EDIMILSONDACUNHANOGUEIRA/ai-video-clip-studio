import type { Metadata } from "next";
import "./globals.css";
export const metadata: Metadata = { title: "ClipStudio · AI Video Clip Studio", description: "Workspace local para gerar, revisar e editar cortes de vídeos autorizados." };
export default function RootLayout({ children }: Readonly<{children: React.ReactNode}>) {
  return <html lang="pt-BR"><body>{children}</body></html>;
}
