import { api, ApiError } from "./api";
import type { Video } from "./types";

type SignedUpload = { method: "PUT"; url: string; headers: Record<string, string>; expires_at: number };
const LOCAL_SIGNED = /^\/v1\/storage\/(uploads|downloads)\/[A-Za-z0-9_-]{50,2048}$/;
const TYPES: Record<string, string> = { mp4: "video/mp4", mov: "video/quicktime", webm: "video/webm" };

/** Where the browser sends a signed request: the local API through the proxy, or the bucket itself. */
export function signedTarget(url: string): { href: string; credentials: RequestCredentials } {
  if (LOCAL_SIGNED.test(url)) return { href: `/api/backend${url}`, credentials: "same-origin" };
  let parsed: URL;
  try { parsed = new URL(url); } catch { throw new ApiError("SIGNED_URL_INVALID", 400, "Link de envio inválido. Tente novamente."); }
  const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(parsed.hostname);
  if (!(parsed.protocol === "https:" || (parsed.protocol === "http:" && loopback)) || parsed.username || parsed.password) {
    throw new ApiError("SIGNED_URL_INVALID", 400, "Link de envio inválido. Tente novamente.");
  }
  // Object storage must never receive the Studio session cookie.
  return { href: parsed.href, credentials: "omit" };
}

export function videoContentType(file: File): string {
  const extension = file.name.split(".").pop()?.toLowerCase() ?? "";
  return file.type || TYPES[extension] || "application/octet-stream";
}

/** presign -> PUT straight to storage -> complete; the same flow for local disk and S3-compatible storage. */
export async function uploadVideo(projectId: string, file: File, onReserved?: (video: Video) => void): Promise<Video> {
  const signed = await api<{ video: Video; upload: SignedUpload }>("/v1/uploads/presign", {
    method: "POST",
    body: JSON.stringify({ project_id: projectId, filename: file.name, content_type: videoContentType(file), size: file.size, authorized: true }),
  });
  onReserved?.(signed.video);
  const target = signedTarget(signed.upload.url);
  let response: Response;
  try {
    response = await fetch(target.href, { method: "PUT", body: file, headers: signed.upload.headers, credentials: target.credentials, cache: "no-store" });
  } catch {
    throw new ApiError("UPLOAD_TRANSFER_FAILED", 502, "O envio do arquivo foi interrompido. Verifique a conexão e tente novamente.");
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new ApiError(data?.error?.code || "UPLOAD_TRANSFER_FAILED", response.status, data?.error?.message || "O armazenamento recusou o envio. Gere um novo envio e tente novamente.");
  }
  return api<Video>(`/v1/uploads/${signed.video.id}/complete`, { method: "POST" });
}
