// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { contentSecurityPolicy } from "../lib/csp";
import { proxyRequest } from "../lib/proxy";

function request(method: string, path: string, headers: Record<string, string> = {}, body?: string) {
  return new Request(`http://127.0.0.1:3000/api/backend/${path}`, {
    method, body,
    headers: {host: "127.0.0.1:3000", ...(method === "GET" ? {} : {origin: "http://127.0.0.1:3000"}), ...headers},
  });
}

describe("account routes through the web server (docs/ACCOUNTS.md)", () => {
  it.each([
    ["POST", "v1/auth/password/forgot"], ["POST", "v1/auth/password/reset"], ["POST", "v1/auth/email/verify"],
    ["POST", "v1/auth/email/resend"], ["POST", "v1/auth/email/confirm-change"], ["GET", "v1/auth/csrf"],
    ["POST", "v1/account/password"], ["POST", "v1/account/email"], ["POST", "v1/account/deletion"], ["GET", "v1/account/export"],
  ])("forwards %s %s", async (method, path) => {
    const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => Response.json({ok: true}));
    const output = await proxyRequest(request(method, path, {}, method === "POST" ? "{}" : undefined), path.split("/"), "http://api:8000", fetcher);
    expect(output.status).toBe(200);
    expect(String(fetcher.mock.calls[0][0])).toBe(`http://api:8000/${path}`);
  });

  it.each([["GET", "v1/auth/password/forgot"], ["DELETE", "v1/account/deletion"], ["POST", "v1/account/export"], ["POST", "v1/auth/password/other"]])(
    "refuses %s %s before reaching the API", async (method, path) => {
      const fetcher = vi.fn();
      expect((await proxyRequest(request(method, path), path.split("/"), "http://api:8000", fetcher)).status).toBe(404);
      expect(fetcher).not.toHaveBeenCalled();
    });

  it("forwards the CSRF token and the gateway's client address, never one sent by the browser", async () => {
    const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => Response.json({ok: true}));
    await proxyRequest(request("POST", "v1/projects", {"x-csrf-token": "t".repeat(43), "x-real-ip": "203.0.113.7",
      "x-studio-client-ip": "10.0.0.1", "content-type": "application/json"}, "{}"), ["v1", "projects"], "http://api:8000", fetcher);
    const headers = new Headers(fetcher.mock.calls[0][1]!.headers);
    expect(headers.get("x-csrf-token")).toBe("t".repeat(43));
    expect(headers.get("x-studio-client-ip")).toBe("203.0.113.7");
    await proxyRequest(request("POST", "v1/projects", {"x-real-ip": "not-an-address<script>", "x-studio-client-ip": "10.0.0.1"}, "{}"),
      ["v1", "projects"], "http://api:8000", fetcher);
    expect(new Headers(fetcher.mock.calls[1][1]!.headers).get("x-studio-client-ip")).toBeNull();
  });

  it("answers from the API can never render as a page", async () => {
    const fetcher = vi.fn(async () => new Response("<script>alert(1)</script>", {headers: {"content-type": "text/html"}}));
    const output = await proxyRequest(request("GET", "v1/projects"), ["v1", "projects"], "http://api:8000", fetcher);
    expect(output.headers.get("content-security-policy")).toContain("sandbox");
    expect(output.headers.get("content-security-policy")).toContain("default-src 'none'");
    expect(output.headers.get("x-content-type-options")).toBe("nosniff");
    expect(output.headers.get("x-frame-options")).toBe("DENY");
  });
});

describe("page Content Security Policy (docs/SECURITY.md)", () => {
  it("allows scripts only with the nonce and never inline or framed", () => {
    const policy = contentSecurityPolicy("bm9uY2U=", {storage: [], captcha: false, development: false, https: true});
    const script = policy.split("; ").find(part => part.startsWith("script-src"))!;
    expect(script).toBe("script-src 'self' 'nonce-bm9uY2U=' 'strict-dynamic'");
    expect(script).not.toContain("unsafe-inline");
    expect(policy).toContain("frame-ancestors 'none'");
    expect(policy).toContain("object-src 'none'");
    expect(policy).toContain("frame-src 'none'");
    expect(policy).toContain("upgrade-insecure-requests");
  });

  it("adds only the configured storage origins and Turnstile", () => {
    const policy = contentSecurityPolicy("n", {storage: ["https://media.exemplo.com"], captcha: true, development: false, https: false});
    expect(policy).toContain("media-src 'self' blob: https://media.exemplo.com");
    expect(policy).toContain("connect-src 'self' https://media.exemplo.com");
    expect(policy).toContain("frame-src https://challenges.cloudflare.com");
    expect(policy).not.toContain("upgrade-insecure-requests");
    expect(contentSecurityPolicy("n", {storage: [], captcha: false, development: true, https: false})).toContain("'unsafe-eval'");
  });
});
