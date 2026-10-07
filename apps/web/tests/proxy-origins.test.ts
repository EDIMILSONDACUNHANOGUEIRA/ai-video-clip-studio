// @vitest-environment node
import { expect, it, vi } from "vitest";
import { healthRequest, proxyRequest } from "../lib/proxy";
import { POST as backendPost } from "../app/api/backend/[...path]/route";
import { GET as statusGet } from "../app/api/status/route";

const endpoint = ["v1", "auth", "session"];
const custom = '["http://127.0.0.1:3300","http://localhost:3300"]';
function request(origin = "http://127.0.0.1:3300", method = "POST", suppliedOrigin: string | null = origin, host = new URL(origin).host) {
  return new Request(`${origin}/api/backend/v1/auth/session`, {method, headers: {host, ...(suppliedOrigin === null ? {} : {origin: suppliedOrigin})}});
}

it("accepts explicitly configured local port 3300 and forwards the original origin and cookie", async () => {
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => Response.json({status: "fictional"}));
  const incoming = request(); incoming.headers.set("cookie", "studio_session=fictitious; unrelated=omit");
  const output = await proxyRequest(incoming, endpoint, "http://api:8000", fetcher, custom);
  expect(output.status).toBe(200);
  expect(String(fetcher.mock.calls[0][0])).toBe("http://api:8000/v1/auth/session");
  const headers = new Headers(fetcher.mock.calls[0][1]!.headers);
  expect(headers.get("origin")).toBe("http://127.0.0.1:3300");
  expect(headers.get("cookie")).toBe("studio_session=fictitious");
});

it("applies the same explicit local origins to the readiness request", async () => {
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => new Response(null, {status: 200}));
  const output = await healthRequest(request("http://localhost:3300", "GET"), "http://api:8000", fetcher, custom);
  expect(output.status).toBe(200); expect(await output.json()).toEqual({status: "ready"});
  expect(String(fetcher.mock.calls[0][0])).toBe("http://api:8000/health/ready");
  expect(fetcher.mock.calls[0][1]!.redirect).toBe("manual");
});

it("preserves port 3000 defaults and refuses a different port unless explicitly configured", async () => {
  const fetcher = vi.fn(async () => Response.json({status: "fictional"}));
  expect((await proxyRequest(request("http://127.0.0.1:3000"), endpoint, "http://api:8000", fetcher)).status).toBe(200);
  expect((await proxyRequest(request(), endpoint, "http://api:8000", fetcher)).status).toBe(403);
  expect((await healthRequest(request("http://localhost:3000", "GET"), "http://api:8000", fetcher)).status).toBe(200);
  expect((await healthRequest(request("http://localhost:3300", "GET"), "http://api:8000", fetcher)).status).toBe(403);
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it.each(["http://localhost", "https://127.0.0.1:3443", "http://[::1]:3300"])("accepts the canonical loopback HTTP(S) origin %s", async origin => {
  const fetcher = vi.fn(async () => Response.json({status: "fictional"}));
  expect((await proxyRequest(request(origin), endpoint, "http://api:8000", fetcher, JSON.stringify([origin]))).status).toBe(200);
});

it.each([
  "", "not-json", "null", '"http://localhost:3300"', "{}", "[]", "[1]",
  '["http://127.0.0.1:3300","https://external.test"]',
  '["https://external.test"]', '["http://localhost.evil:3300"]', '["http://api:3300"]',
  '["file:///tmp/private"]', '["ftp://localhost:3300"]', '["http://user:password@localhost:3300"]',
  '["http://localhost:3300/"]', '["http://localhost:3300/path"]', '["http://localhost:3300?query=1"]', '["http://localhost:3300#fragment"]',
  '["http://127.1:3300"]', '["http://LOCALHOST:3300"]', '["http://localhost:80"]', '["http://localhost:0"]', '["http://localhost:65536"]',
  '[" http://localhost:3300"]', '["http://localhost:03300"]', '["http://localhost.:3300"]',
])("fails closed for invalid origin configuration %s before proxy or readiness network access", async configuration => {
  const fetcher = vi.fn();
  const proxy = await proxyRequest(request(), endpoint, "http://api:8000", fetcher, configuration);
  const health = await healthRequest(request("http://127.0.0.1:3300", "GET"), "http://api:8000", fetcher, configuration);
  expect(proxy.status).toBe(503); expect(health.status).toBe(503);
  expect(await proxy.json()).toEqual({error: {code: "WEB_CONFIGURATION_REQUIRED"}});
  expect(await health.json()).toEqual({error: {code: "WEB_CONFIGURATION_REQUIRED"}});
  expect(fetcher).not.toHaveBeenCalled();
});

it.each([
  {host: "external.test:3300", origin: "http://127.0.0.1:3300"},
  {host: "localhost.evil:3300", origin: "http://localhost:3300"},
  {host: "127.0.0.1:3000", origin: "http://127.0.0.1:3300"},
  {host: "127.0.0.1:3300", origin: "http://127.0.0.1:3000"},
  {host: "127.0.0.1:3300", origin: "https://external.test"},
  {host: "127.0.0.1:3300", origin: "null"},
  {host: "127.0.0.1:3300", origin: null},
])("retains exact Host and CSRF checks with custom origins: $host $origin", async ({host, origin}) => {
  const fetcher = vi.fn();
  const output = await proxyRequest(request("http://127.0.0.1:3300", "POST", origin, host), endpoint, "http://api:8000", fetcher, custom);
  expect(output.status).toBe(403); expect(fetcher).not.toHaveBeenCalled();
});

it("does not widen the upstream allowlist when a custom origin is configured", async () => {
  const fetcher = vi.fn();
  expect((await proxyRequest(request(), endpoint, "https://external.test", fetcher, custom)).status).toBe(503);
  expect(fetcher).not.toHaveBeenCalled();
});

it.each([JSON.stringify(Array(33).fill("http://localhost:3300")), " ".repeat(4096) + custom])("bounds the origin configuration before network access", async configuration => {
  const fetcher = vi.fn();
  expect((await proxyRequest(request(), endpoint, "http://api:8000", fetcher, configuration)).status).toBe(503);
  expect((await healthRequest(request("http://localhost:3300", "GET"), "http://api:8000", fetcher, configuration)).status).toBe(503);
  expect(fetcher).not.toHaveBeenCalled();
});

it("rejects an untrusted readiness origin even when the configured Host is valid", async () => {
  const fetcher = vi.fn();
  expect((await healthRequest(request("http://localhost:3300", "GET", "https://external.test"), "http://api:8000", fetcher, custom)).status).toBe(403);
  expect(fetcher).not.toHaveBeenCalled();
});

it("passes runtime server configuration to the backend and readiness handlers", async () => {
  vi.stubEnv("STUDIO_API_URL", "http://api:8000"); vi.stubEnv("STUDIO_WEB_ALLOWED_ORIGINS", custom);
  const fetcher = vi.fn(async () => Response.json({status: "fictional"})); vi.stubGlobal("fetch", fetcher);
  try {
    expect((await backendPost(request(), {params: Promise.resolve({path: endpoint})})).status).toBe(200);
    expect(await (await statusGet(request("http://127.0.0.1:3300", "GET"))).json()).toEqual({status: "ready"});
    expect(fetcher).toHaveBeenCalledTimes(2);
  } finally {vi.unstubAllEnvs();}
});

it("accepts a public HTTPS origin only in cloud mode", async () => {
  const origin = "https://studio.example.test";
  const fetcher = vi.fn(async () => Response.json({status: "fictional"}));
  expect((await proxyRequest(request(origin), endpoint, "http://api:8000", fetcher, JSON.stringify([origin]))).status).toBe(503);
  vi.stubEnv("STUDIO_DEPLOYMENT_MODE", "cloud");
  try {
    expect((await proxyRequest(request(origin), endpoint, "http://api:8000", fetcher, JSON.stringify([origin]))).status).toBe(200);
    for (const unsafe of ['["http://studio.example.test"]', '["https://user:pw@studio.example.test"]', '["https://studio.example.test/path"]']) {
      expect((await proxyRequest(request(origin), endpoint, "http://api:8000", fetcher, unsafe)).status).toBe(503);
    }
  } finally {
    vi.unstubAllEnvs();
  }
});
