export class ApiError extends Error {
  constructor(public code: string, public status: number, message: string) { super(message); }
}
const messages: Record<string, string> = {
  AUTH_REQUIRED: "Sua sessão expirou. Entre novamente.",
  REVISION_CONFLICT: "Este corte mudou em outra sessão. Recarregue a revisão atual antes de salvar.",
  UPLOAD_TOO_LARGE: "O vídeo ultrapassa o limite de upload configurado.",
  JOB_QUOTA: "O limite de jobs ativos foi atingido. Aguarde um processamento terminar.",
  API_UNAVAILABLE: "A API local está indisponível. Verifique se os serviços estão ativos.",
  API_CONFIGURATION_REQUIRED: "Configure STUDIO_API_URL no servidor Web.",
  DATABASE_UNAVAILABLE: "O banco local está indisponível. Inicie o Studio e tente novamente após os serviços ficarem prontos.",
  STORAGE_UNAVAILABLE: "Não foi possível acessar o armazenamento. Verifique o espaço livre e as permissões antes de repetir a ação.",
  VALIDATION_ERROR: "Confira os campos preenchidos e os limites indicados no formulário.",
  ORIGIN_DENIED: "Abra o Studio pelo endereço oficial do site e tente novamente.",
  CSRF_ORIGIN_REQUIRED: "Reabra o Studio pelo endereço oficial para iniciar uma sessão válida.",
  CSRF_INVALID: "Sua sessão precisa ser renovada. Recarregue a página e tente novamente.",
  RATE_LIMITED: "Muitas tentativas em pouco tempo. Aguarde alguns minutos e tente novamente.",
  INVALID_RESPONSE: "O serviço respondeu em um formato inesperado. Verifique os serviços e tente novamente.",
  ASSET_PROVIDER_DISABLED: "O provedor está desativado. Configure-o no arquivo .env privado para buscar recursos.",
  ASSET_LICENSE_REQUIRED: "Confirme os direitos de uso da conta na configuração local antes de gerar sons.",
  ASSET_CACHE_QUOTA: "O projeto atingiu o limite de recursos externos. Os recursos já importados continuam disponíveis.",
  NOT_FOUND: "Este item não está disponível nesta sessão. Atualize o projeto e tente novamente.",
  INVALID_MUSIC: "A música não passou pela validação de áudio. Use WAV ou MP3 decodificável.",
  UNSUPPORTED_MUSIC: "Este formato de música não é aceito. Use WAV ou MP3.",
  MUSIC_SIZE_LIMIT: "A música ultrapassa o limite de 100 MiB.",
  MUSIC_DURATION_LIMIT: "A música ultrapassa o limite de 600 segundos.",
  MUSIC_QUOTA: "O projeto atingiu o limite de 20 músicas.",
};

/** The session's CSRF token (docs/SECURITY.md). It comes with the login and /v1/auth/me answers and is
 * kept in memory only; a write refused with CSRF_INVALID fetches a fresh one and is sent once more. */
let csrf: string | null = null;
const safeMethods = new Set(["GET", "HEAD", "OPTIONS"]);
export function forgetSession() { csrf = null; }
function remember(data: unknown) {
  const token = (data as {csrf_token?: unknown} | null)?.csrf_token;
  if (typeof token === "string" && /^[A-Za-z0-9_-]{32,128}$/.test(token)) csrf = token;
}
async function refreshCsrf(): Promise<boolean> {
  try {
    const response = await fetch("/api/backend/v1/auth/csrf", {credentials: "same-origin", cache: "no-store"});
    if (!response.ok) return false;
    remember(await response.json());
    return csrf !== null;
  } catch {return false;}
}

export async function api<T>(path: string, init: RequestInit = {}, retried = false): Promise<T> {
  const method = (init.method || "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (typeof init.body === "string") headers.set("Content-Type", "application/json");
  if (!safeMethods.has(method) && csrf) headers.set("X-CSRF-Token", csrf);
  let response: Response;
  try { response = await fetch(`/api/backend${path}`, { ...init, headers, credentials: "same-origin", cache: "no-store" }); }
  catch (error) { if ((error as Error).name === "AbortError") throw error; throw new ApiError("API_UNAVAILABLE", 502, messages.API_UNAVAILABLE); }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const code = data?.error?.code || "REQUEST_FAILED";
    if (code === "CSRF_INVALID" && !retried && (typeof init.body === "string" || init.body instanceof FormData || init.body == null) && await refreshCsrf()) {
      return api<T>(path, init, true);
    }
    if (response.status === 401) forgetSession();
    throw new ApiError(code, response.status, messages[code] || data?.error?.message || "Não foi possível concluir esta ação.");
  }
  if (response.status === 204) {if (method === "DELETE" && path === "/v1/auth/session") forgetSession(); return undefined as T;}
  let data: T;
  try {data = await response.json() as T;} catch {throw new ApiError("INVALID_RESPONSE",502,messages.INVALID_RESPONSE);}
  remember(data);
  return data;
}
export function contentUrl(path: string): string {
  if (!/^\/v1\/artifacts\/[0-9a-f-]{36}\/content$/i.test(path)) throw new Error("Artefato inválido");
  return `/api/backend${path}`;
}
export function musicContentUrl(path: string): string {
  if (!/^\/v1\/music-assets\/[0-9a-f-]{36}\/content$/i.test(path)) throw new Error("Música inválida");
  return `/api/backend${path}`;
}
/** Links to other sites (licenses, sources): http(s) only, so a stored value can never run script. */
export function externalUrl(value: unknown): string | undefined {
  if (typeof value !== "string" || value.length > 2048) return undefined;
  try {const url = new URL(value); return ["https:", "http:"].includes(url.protocol) && !url.username && !url.password ? url.href : undefined;}
  catch {return undefined;}
}
export function seconds(us: number): string { return (us / 1_000_000).toFixed(2); }
export function durationLabel(us: number): string { const total = Math.max(0, Math.round(us / 1_000_000)); return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`; }
