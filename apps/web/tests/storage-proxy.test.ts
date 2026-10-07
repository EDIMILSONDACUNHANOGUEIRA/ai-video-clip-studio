// @vitest-environment node
import {describe, expect, it, vi} from "vitest";

import {proxyRequest, storageOriginSet} from "../lib/proxy";

const id = "11111111-1111-4111-8111-111111111111";
const token = "A".repeat(60) + "_-b";
function request(path: string[], method = "GET", headers: Record<string, string> = {}) {
  return new Request(`http://127.0.0.1:3000/api/backend/${path.join("/")}`, {
    method, headers: {host: "127.0.0.1:3000", origin: "http://127.0.0.1:3000", cookie: "studio_session=fixture", ...headers},
    ...(["GET", "HEAD"].includes(method) ? {} : {body: "payload"}),
  });
}

describe("storage v2 routes", () => {
  it.each([
    {method: "GET", path: ["v1", "storage", "capabilities"]},
    {method: "POST", path: ["v1", "uploads", "presign"]},
    {method: "POST", path: ["v1", "uploads", id, "complete"]},
    {method: "PUT", path: ["v1", "storage", "uploads", token]},
    {method: "GET", path: ["v1", "storage", "downloads", token]},
    {method: "HEAD", path: ["v1", "storage", "downloads", token]},
    {method: "GET", path: ["v1", "artifacts", id, "download-url"]},
  ])("forwards $method $path", async ({method, path}) => {
    const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => Response.json({ok: true}));
    const output = await proxyRequest(request(path, method, {"content-type": "video/mp4", range: "bytes=0-1"}), path, "http://api:8000", fetcher);
    expect(output.status).toBe(200);
    const init = fetcher.mock.calls[0][1]!;
    expect(init.method).toBe(method);
    if (method === "PUT") expect(new Headers(init.headers).get("content-type")).toBe("video/mp4");
    if (method === "GET") expect(new Headers(init.headers).get("range")).toBe("bytes=0-1");
  });

  it.each([
    {method: "POST", path: ["v1", "storage", "uploads", token]},
    {method: "PUT", path: ["v1", "storage", "downloads", token]},
    {method: "PUT", path: ["v1", "storage", "uploads", "short"]},
    {method: "GET", path: ["v1", "uploads", "presign"]},
    {method: "DELETE", path: ["v1", "uploads", id, "complete"]},
    {method: "GET", path: ["v1", "storage", "objects", token]},
  ])("denies $method $path before the network", async ({method, path}) => {
    const fetcher = vi.fn();
    expect((await proxyRequest(request(path, method), path, "http://api:8000", fetcher)).status).toBe(404);
    expect(fetcher).not.toHaveBeenCalled();
  });
});

describe("object storage redirects", () => {
  const origins = JSON.stringify(["https://media.example.com", "http://127.0.0.1:9000"]);
  const redirect = (location: string, status = 307) => vi.fn(async () => new Response(null, {status, headers: {location}}));
  const content = ["v1", "artifacts", id, "content"];

  it("passes a 307 from a content route to an allowlisted storage origin only", async () => {
    const output = await proxyRequest(request(content), content, "http://api:8000", redirect("https://media.example.com/b/k.mp4?X-Amz-Signature=x"), undefined, origins);
    expect(output.status).toBe(307);
    expect(output.headers.get("location")).toBe("https://media.example.com/b/k.mp4?X-Amz-Signature=x");
    expect(output.headers.get("cache-control")).toBe("private, no-store");
    const music = ["v1", "music-assets", id, "content"];
    expect((await proxyRequest(request(music), music, "http://api:8000", redirect("http://127.0.0.1:9000/b/m.wav"), undefined, origins)).status).toBe(307);
  });

  it.each([
    ["other origin", content, "https://evil.example.com/k.mp4", 307, origins],
    ["credentials in URL", content, "https://user:pass@media.example.com/k", 307, origins],
    ["not a content route", ["v1", "artifacts", id, "download-url"], "https://media.example.com/k", 307, origins],
    ["302 instead of 307", content, "https://media.example.com/k", 302, origins],
    ["no allowlist configured", content, "https://media.example.com/k", 307, undefined],
    ["invalid allowlist", content, "https://media.example.com/k", 307, "[\"ftp://x\"]"],
  ])("denies redirects: %s", async (_name, path, location, status, configured) => {
    const output = await proxyRequest(request(path as string[]), path as string[], "http://api:8000", redirect(location as string, status as number), undefined, configured as string | undefined);
    expect(output.status).toBe(502);
    expect(output.headers.get("location")).toBeNull();
  });

  it("validates the allowlist strictly", () => {
    expect([...storageOriginSet("[\"https://media.example.com\"]")]).toEqual(["https://media.example.com"]);
    for (const bad of ["[\"http://media.example.com\"]", "[\"https://media.example.com/path\"]", "[\"https://a@b.com\"]", "{}", "[1]"]) {
      expect(() => storageOriginSet(bad)).toThrow();
    }
    expect(storageOriginSet(undefined).size).toBe(0);
  });
});

describe("model manager routes", () => {
  const job = "44444444-4444-4444-8444-444444444444";
  it.each([
    {method: "GET", path: ["v1", "models"]},
    {method: "POST", path: ["v1", "models", "wan22-ti2v-5b", "install"]},
    {method: "POST", path: ["v1", "models", "sam2-hiera-tiny", "verify"]},
    {method: "POST", path: ["v1", "models", "openclip-vit-b-32", "uninstall-preview"]},
    {method: "POST", path: ["v1", "models", "openclip-vit-b-32", "uninstall"]},
    {method: "POST", path: ["v1", "models", "cache-cleanup"]},
    {method: "GET", path: ["v1", "models", "jobs", job]},
    {method: "POST", path: ["v1", "models", "jobs", job, "cancel"]},
  ])("forwards $method $path", async ({method, path}) => {
    const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => Response.json({ok: true}));
    expect((await proxyRequest(request(path, method), path, "http://api:8000", fetcher)).status).toBe(200);
  });

  it.each([
    {method: "DELETE", path: ["v1", "models", "wan22-ti2v-5b"]},
    {method: "GET", path: ["v1", "models", "wan22-ti2v-5b", "install"]},
    {method: "POST", path: ["v1", "models", "..", "install"]},
    {method: "POST", path: ["v1", "models", "Wan22", "install"]},
    {method: "POST", path: ["v1", "models", "wan22-ti2v-5b", "download"]},
    {method: "POST", path: ["v1", "models", "jobs", job]},
    {method: "GET", path: ["v1", "models", "jobs", job, "cancel"]},
  ])("denies $method $path", async ({method, path}) => {
    const fetcher = vi.fn(async () => Response.json({ok: true}));
    const output = await proxyRequest(request(path, method), path, "http://api:8000", fetcher);
    expect([400, 404]).toContain(output.status);  // ".." is refused before route matching
    expect(fetcher).not.toHaveBeenCalled();
  });
});

describe("account, services and cancellation routes", () => {
  const job = "55555555-5555-4555-8555-555555555555";
  it.each([
    {method: "GET", path: ["v1", "auth", "config"]},
    {method: "GET", path: ["v1", "auth", "me"]},
    {method: "POST", path: ["v1", "auth", "login"]},
    {method: "POST", path: ["v1", "auth", "register"]},
    {method: "GET", path: ["v1", "account", "usage"]},
    {method: "GET", path: ["v1", "system", "services"]},
    {method: "POST", path: ["v1", "jobs", job, "cancel"]},
  ])("forwards $method $path", async ({method, path}) => {
    const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => Response.json({ok: true}));
    expect((await proxyRequest(request(path, method), path, "http://api:8000", fetcher)).status).toBe(200);
  });

  it.each([
    {method: "GET", path: ["v1", "auth", "login"]},
    {method: "POST", path: ["v1", "auth", "config"]},
    {method: "DELETE", path: ["v1", "account", "usage"]},
    {method: "GET", path: ["v1", "jobs", job, "cancel"]},
    {method: "POST", path: ["v1", "auth", "users"]},
  ])("denies $method $path", async ({method, path}) => {
    const fetcher = vi.fn(async () => Response.json({ok: true}));
    expect((await proxyRequest(request(path, method), path, "http://api:8000", fetcher)).status).toBe(404);
    expect(fetcher).not.toHaveBeenCalled();
  });
});
