import { proxyRequest } from "@/lib/proxy";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 600;
type Context = { params: Promise<{ path: string[] }> };
async function handler(request: Request, context: Context) {
  return proxyRequest(request, (await context.params).path, process.env.STUDIO_API_URL, undefined, process.env.STUDIO_WEB_ALLOWED_ORIGINS, process.env.STUDIO_STORAGE_PUBLIC_ORIGINS);
}
export { handler as GET, handler as HEAD, handler as POST, handler as PUT, handler as PATCH, handler as DELETE };
