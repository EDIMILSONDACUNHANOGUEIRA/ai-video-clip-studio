/** A fixed local upstream, signed session cookies, and streamed bodies only. */
const UUID = "[0-9a-fA-F-]{36}";
const timelineExportRoute = new RegExp(`^v1/clips/${UUID}/timeline\\.otio$`);
const routes: Array<[RegExp, string[]]> = [
  [/^v1\/billing$/, ["GET"]],
  [/^v1\/billing\/(checkout|portal|cancel|change)$/, ["POST"]],
  [/^v1\/retention$/, ["GET"]],
  [new RegExp(`^v1/retention/projects/${UUID}/bundle$`), ["POST"]],
  [/^v1\/retention\/bundles\/[A-Za-z0-9_-]{50,2048}$/, ["GET"]],
  [/^v1\/admin\/(config|dashboard|plans|audit)$/, ["GET"]],
  [/^v1\/admin\/plans\/[a-z][a-z0-9_-]{1,39}$/, ["PUT"]],
  [/^v1\/admin\/users$/, ["GET", "POST"]],
  [new RegExp(`^v1/admin/users/${UUID}$`), ["PATCH"]],
  [new RegExp(`^v1/admin/users/${UUID}/(grant|projects)$`), ["POST"]],
  [new RegExp(`^v1/admin/projects/${UUID}/clips$`), ["POST"]],
  [new RegExp(`^v1/admin/artifacts/${UUID}/download-url$`), ["POST"]],
  [/^v1\/admin\/campaigns$/, ["GET", "POST"]],
  [new RegExp(`^v1/admin/campaigns/${UUID}$`), ["PUT"]],
  [/^v1\/account\/marketing$/, ["GET", "PUT"]],
  [/^v1\/account\/(activity|visit)$/, ["POST"]],
  [/^v1\/marketing\/unsubscribe$/, ["POST"]],
  [new RegExp(`^v1/marketing/offers/${UUID}/(open|click)$`), ["POST"]],
  [/^v1\/storage\/usage$/, ["GET"]],
  [/^v1\/asset-providers$/, ["GET"]],
  [/^v1\/effects$/, ["GET"]],
  [/^v1\/ai-editor\/runtime$/, ["GET"]],
  [/^v1\/advanced\/runtime$/, ["GET"]],
  [/^v1\/editor\/color\/runtime$/, ["GET"]],
  [/^v1\/editor\/timeline\/runtime$/, ["GET"]],
  [/^v1\/editor\/color\/(preview|cube)$/, ["POST"]],
  [new RegExp(`^v1/jobs/${UUID}/auto-edit/cancel$`), ["POST"]],
  [new RegExp(`^v1/projects/${UUID}/assets$`), ["GET"]],
  [new RegExp(`^v1/clips/${UUID}/asset-jobs$`), ["POST"]],
  [new RegExp(`^v1/clips/${UUID}/local-assets$`), ["POST"]],
  [new RegExp(`^v1/(projects|videos)/${UUID}/deletion-preview$`), ["POST"]],
  [new RegExp(`^v1/deletions/${UUID}/(cancel-jobs|execute)$`), ["POST"]],
  [/^v1\/auth\/session$/, ["POST", "DELETE"]],
  // Accounts (cloud mode): login page configuration, password login, registration, the account,
  // email links and account changes (docs/ACCOUNTS.md).
  [/^v1\/auth\/(config|me|csrf)$/, ["GET"]],
  [/^v1\/auth\/(login|register|password\/(forgot|reset)|email\/(verify|resend|confirm-change))$/, ["POST"]],
  [/^v1\/account\/(usage|export)$/, ["GET"]],
  [/^v1\/account\/(password|email|deletion)$/, ["POST"]],
  [new RegExp(`^v1/jobs/${UUID}/cancel$`), ["POST"]],
  [/^v1\/projects$/, ["GET", "POST"]],
  [new RegExp(`^v1/projects/${UUID}$`), ["GET"]],
  [new RegExp(`^v1/projects/${UUID}/videos$`), ["GET", "POST"]],
  [new RegExp(`^v1/projects/${UUID}/processing-jobs$`), ["POST"]],
  [new RegExp(`^v1/projects/${UUID}/video-imports$`), ["POST"]],
  [new RegExp(`^v1/projects/${UUID}/events/stream$`), ["GET"]],
  [new RegExp(`^v1/projects/${UUID}/(clips|jobs)$`), ["GET"]],
  [new RegExp(`^v1/projects/${UUID}/music-assets$`), ["GET", "POST"]],
  [new RegExp(`^v1/music-assets/${UUID}/content$`), ["GET", "HEAD"]],
  [new RegExp(`^v1/jobs/${UUID}(/(events|transcript|candidates))?$`), ["GET"]],
  [new RegExp(`^v1/clips/${UUID}$`), ["GET", "PATCH"]],
  [new RegExp(`^v1/clips/${UUID}/revisions/[1-9][0-9]*$`), ["GET"]],
  [new RegExp(`^v1/clips/${UUID}/renders$`), ["POST"]],
  [new RegExp(`^v1/clips/${UUID}/ai-edits$`), ["POST"]],
  [timelineExportRoute, ["GET"]],
  [new RegExp(`^v1/clips/${UUID}/timeline/validate$`), ["POST"]],
  [new RegExp(`^v1/artifacts/${UUID}/content$`), ["GET", "HEAD"]],
  // Professional editor tools: suggestions, append-only history, previews and scene re-edits.
  [new RegExp(`^v1/clips/${UUID}/smart-cut$`), ["POST"]],
  [new RegExp(`^v1/clips/${UUID}/history$`), ["GET"]],
  [new RegExp(`^v1/clips/${UUID}/(undo|redo)$`), ["POST"]],
  [new RegExp(`^v1/clips/${UUID}/previews$`), ["GET", "POST"]],
  [new RegExp(`^v1/clips/${UUID}/(variants|scene-edits)$`), ["POST"]],
  [/^v1\/editor\/templates$/, ["GET"]],
  [/^v1\/editor\/category-packages$/, ["GET"]],
  [/^v1\/editor\/fonts\/(DejaVuSans|DejaVuSans-Bold|Poppins-Bold|Poppins-Black|Anton-Regular|BebasNeue-Regular)$/, ["GET"]],
  [new RegExp(`^v1/projects/${UUID}/brand-kit$`), ["GET", "PUT", "DELETE"]],
  [new RegExp(`^v1/projects/${UUID}/brand-assets$`), ["POST"]],
  [new RegExp(`^v1/projects/${UUID}/asset-library$`), ["GET"]],
  [/^v1\/system\/(hardware|motion|gpu|generative|services)$/, ["GET"]],
  [new RegExp(`^v1/clips/${UUID}/generative-assets$`), ["POST"]],
  // Model manager: catalog/inventory and confirmed jobs (ids are validated again by the API).
  [/^v1\/models$/, ["GET"]],
  [/^v1\/models\/[a-z0-9][a-z0-9._-]{1,63}\/(install|verify|uninstall-preview|uninstall)$/, ["POST"]],
  [/^v1\/models\/cache-cleanup$/, ["POST"]],
  [new RegExp(`^v1/models/jobs/${UUID}$`), ["GET"]],
  [new RegExp(`^v1/models/jobs/${UUID}/cancel$`), ["POST"]],
  [/^v1\/storage\/cache-cleanup(\/preview)?$/, ["POST"]],
  [/^v1\/deletions\/batch-(preview|execute)$/, ["POST"]],
  // Storage v2: signing, direct upload completion and short-lived local signed URLs.
  [/^v1\/storage\/capabilities$/, ["GET"]],
  [/^v1\/uploads\/presign$/, ["POST"]],
  [new RegExp(`^v1/uploads/${UUID}/complete$`), ["POST"]],
  [/^v1\/storage\/uploads\/[A-Za-z0-9_-]{50,2048}$/, ["PUT"]],
  [/^v1\/storage\/downloads\/[A-Za-z0-9_-]{50,2048}$/, ["GET", "HEAD"]],
  [new RegExp(`^v1/artifacts/${UUID}/download-url$`), ["GET"]],
];
/** Every method some allowlisted route accepts; the Next.js route must export each one. */
export const proxiedMethods = [...new Set(routes.flatMap(([, methods]) => methods))].sort();
const defaultOrigins = ["http://localhost:3000", "http://127.0.0.1:3000"];

function webBoundary(configuration: string | undefined, cloud = process.env.STUDIO_DEPLOYMENT_MODE === "cloud") {
  if (configuration !== undefined && configuration.length > 4096) throw new Error("configuration");
  const values: unknown = configuration === undefined ? defaultOrigins : JSON.parse(configuration);
  if (!Array.isArray(values) || !values.length || values.length > 32) throw new Error("configuration");
  const origins = new Set<string>(), hosts = new Set<string>();
  for (const value of values) {
    if (typeof value !== "string") throw new Error("configuration");
    const url = new URL(value);
    // Local installs accept loopback only (fails closed on a public origin). Cloud mode also accepts a
    // public host, over HTTPS only (docs/CLOUD_MODE.md).
    const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
    const allowed = loopback ? ["http:", "https:"].includes(url.protocol) : cloud && url.protocol === "https:";
    if (!allowed
      || url.username || url.password || url.pathname !== "/" || url.search || url.hash || url.origin !== value
      || (url.port !== "" && (Number(url.port) < 1 || Number(url.port) > 65535))) throw new Error("configuration");
    origins.add(url.origin); hosts.add(url.host);
  }
  return {origins, hosts};
}

function clientAddress(value: string | null): string | null {
  if (!value || value.length > 45) return null;
  const candidate = value.trim();
  const ipv4 = /^(?:\d{1,3}\.){3}\d{1,3}$/.test(candidate);
  const ipv6 = /^[0-9a-fA-F:]{2,45}$/.test(candidate) && candidate.includes(":");
  return ipv4 || ipv6 ? candidate : null;
}

function denied(code: string, status: number) {
  return Response.json({ error: { code } }, { status, headers: { "Cache-Control": "no-store" } });
}

function localUpstream(apiUrl: string | undefined): URL {
  const url = new URL(apiUrl || "");
  if (!["http:","https:"].includes(url.protocol) || !["localhost","127.0.0.1","api"].includes(url.hostname)
    || url.username || url.password || url.search || url.hash || url.pathname !== "/") throw new Error("configuration");
  return url;
}

export async function healthRequest(request: Request, apiUrl: string | undefined, fetcher: typeof fetch = fetch, allowedOrigins?: string): Promise<Response> {
  let boundary: ReturnType<typeof webBoundary>;
  try {boundary = webBoundary(allowedOrigins);} catch {return denied("WEB_CONFIGURATION_REQUIRED",503);}
  if (!boundary.hosts.has(request.headers.get("host") || "") || (request.headers.get("origin") && !boundary.origins.has(request.headers.get("origin")!))) return denied("HOST_DENIED",403);
  if (request.method !== "GET" || new URL(request.url).search) return denied("ROUTE_DENIED",404);
  let url: URL;
  try {url = localUpstream(apiUrl); url.pathname = "/health/ready";} catch {return Response.json({status:"configuration_required"},{headers:{"Cache-Control":"no-store"}});}
  let status = "unavailable";
  try {
    const response = await fetcher(url,{method:"GET",redirect:"manual",cache:"no-store",signal:AbortSignal.any([request.signal,AbortSignal.timeout(5000)])});
    if (response.status === 200) status = "ready";
    else if (response.status === 503) status = "not_ready";
  } catch { /* Return only the public readiness state. */ }
  return Response.json({status},{headers:{"Cache-Control":"no-store"}});
}

const contentRoute = new RegExp(`^v1/(artifacts|music-assets)/${UUID}/content$`);

/** Allowlisted object-storage origins (JSON array), e.g. ["https://media.example.com"]. */
export function storageOriginSet(configuration: string | undefined): Set<string> {
  if (!configuration) return new Set();
  if (configuration.length > 4096) throw new Error("configuration");
  const values: unknown = JSON.parse(configuration);
  if (!Array.isArray(values) || values.length > 8) throw new Error("configuration");
  const origins = new Set<string>();
  for (const value of values) {
    if (typeof value !== "string") throw new Error("configuration");
    const url = new URL(value);
    const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
    if (!(url.protocol === "https:" || (url.protocol === "http:" && loopback)) || url.username || url.password
      || url.pathname !== "/" || url.search || url.hash || url.origin !== value) throw new Error("configuration");
    origins.add(url.origin);
  }
  return origins;
}

function storageRedirect(route: string, method: string, response: Response, configuration: string | undefined): string | null {
  if (response.status !== 307 || !["GET", "HEAD"].includes(method) || !contentRoute.test(route)) return null;
  let origins: Set<string>;
  try { origins = storageOriginSet(configuration); } catch { return null; }
  const location = response.headers.get("location");
  if (!location || location.length > 8192) return null;
  try {
    const target = new URL(location);
    return origins.has(target.origin) && !target.username && !target.password ? target.href : null;
  } catch {
    return null;
  }
}

export async function proxyRequest(
  request: Request,
  path: string[],
  apiUrl: string | undefined,
  fetcher: typeof fetch = fetch,
  allowedOrigins?: string,
  storageOrigins?: string,
): Promise<Response> {
  let boundary: ReturnType<typeof webBoundary>;
  try {boundary = webBoundary(allowedOrigins);} catch {return denied("WEB_CONFIGURATION_REQUIRED",503);}
  if (!boundary.hosts.has(request.headers.get("host") || "")) return denied("HOST_DENIED", 403);
  const method = request.method.toUpperCase();
  const origin = request.headers.get("origin");
  if ((origin && !boundary.origins.has(origin)) || (!["GET", "HEAD"].includes(method) && !origin)) {
    return denied("ORIGIN_DENIED", 403);
  }
  if (!Array.isArray(path) || !path.length || path.some((part) => typeof part !== "string")) return denied("INVALID_ROUTE", 400);
  const route = path.join("/");
  const isTimelineExport = timelineExportRoute.test(route);
  if (path.some((part) => !/^[A-Za-z0-9_-]+$/.test(part) && !(isTimelineExport && part === "timeline.otio"))) return denied("INVALID_ROUTE", 400);
  const allowed = routes.find(([pattern]) => pattern.test(route));
  if (!allowed || !allowed[1].includes(method)) return denied("ROUTE_DENIED", 404);

  let upstream: URL;
  try {
    upstream = localUpstream(apiUrl);
  } catch {
    return denied("API_CONFIGURATION_REQUIRED", 503);
  }
  upstream.pathname = `/${route}`;
  const incomingQuery = new URL(request.url).searchParams;
  const acceptsRevision = (method === "POST" && /^v1\/clips\/.+\/renders$/.test(route)) || (method === "GET" && isTimelineExport);
  if (incomingQuery.getAll("revision").length > 1) return denied("INVALID_QUERY", 400);
  const acceptsPagination = method === "GET" && /^v1\/admin\/(users|audit)$/.test(route);
  if (["offset", "limit"].some(key => incomingQuery.getAll(key).length > 1)) return denied("INVALID_QUERY", 400);
  for (const [key, value] of incomingQuery) {
    if (acceptsPagination && ["offset", "limit"].includes(key)) {
      if (!/^(0|[1-9][0-9]{0,6})$/.test(value) || Number(value) > (key === "limit" ? 100 : 1_000_000)
        || (key === "limit" && Number(value) < 1)) return denied("INVALID_QUERY", 400);
      upstream.searchParams.set(key, value); continue;
    }
    if (key !== "revision" || !acceptsRevision || !/^[1-9][0-9]{0,8}$/.test(value) || (isTimelineExport && Number(value) > 1_000_000)) {
      return denied("INVALID_QUERY", 400);
    }
    upstream.searchParams.set(key, value);
  }

  const headers = new Headers();
  for (const name of ["content-type", "content-length", "range", "if-range", "if-none-match", "idempotency-key", "x-csrf-token"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  // The gateway overwrites X-Real-IP with the address it saw; the API uses it for limits per address
  // (docs/SECURITY.md). A value sent by the browser itself never reaches the API under this name.
  const client = clientAddress(request.headers.get("x-real-ip"));
  if (client) headers.set("x-studio-client-ip", client);
  const cookie = request.headers.get("cookie")?.split(";").map((value) => value.trim())
    .find((value) => value.startsWith("studio_session="));
  if (cookie) headers.set("cookie", cookie);
  if (origin) headers.set("origin", origin);

  try {
    const init: RequestInit & { duplex?: "half" } = {
      method, headers, redirect: "manual", cache: "no-store",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(600_000)]),
    };
    if (!["GET", "HEAD"].includes(method) && request.body) {
      init.body = request.body;
      init.duplex = "half";
    }
    const response = await fetcher(upstream, init);
    if (response.status >= 300 && response.status < 400) {
      // Object storage: media content may redirect to a short signed URL, only on an allowlisted origin.
      const location = storageRedirect(route, method, response, storageOrigins);
      if (!location) return denied("UPSTREAM_REDIRECT_DENIED", 502);
      return new Response(null, { status: 307, headers: { Location: location, "Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer" } });
    }
    // API answers are data, never pages: even if one were opened as a document it could not run anything.
    const outputHeaders = new Headers({ "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; sandbox", "X-Frame-Options": "DENY" });
    for (const name of ["content-type", "content-length", "content-range", "accept-ranges", "content-disposition", "etag", "last-modified", "x-accel-buffering"]) {
      const value = response.headers.get(name);
      if (value) outputHeaders.set(name, value);
    }
    for (const value of response.headers.getSetCookie()) {
      if (value.startsWith("studio_session=")) outputHeaders.append("set-cookie", value);
    }
    return new Response(method === "HEAD" ? null : response.body, { status: response.status, headers: outputHeaders });
  } catch {
    return denied("API_UNAVAILABLE", 502);
  }
}
