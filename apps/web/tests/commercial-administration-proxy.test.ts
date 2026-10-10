// @vitest-environment node
import {expect, it, vi} from "vitest";
import {proxyRequest} from "../lib/proxy";

const id = "11111111-1111-4111-8111-111111111111", ticket = "a".repeat(60);
function incoming(route: string, method = "GET", query = "", origin: string | null = "http://127.0.0.1:3000") {
  return new Request(`http://127.0.0.1:3000/api/backend/${route}${query}`, {method,
    headers: {host: "127.0.0.1:3000", cookie: "private_other=ignored; studio_session=fictional", "x-csrf-token": "fictional-csrf", ...(origin ? {origin} : {})},
    body: ["GET", "HEAD"].includes(method) ? undefined : JSON.stringify({reason: "Fixture authorized support"})});
}
const allowed = [
  ["v1/billing", "GET"], ["v1/billing/checkout", "POST"], ["v1/billing/portal", "POST"], ["v1/billing/cancel", "POST"], ["v1/billing/change", "POST"],
  ["v1/retention", "GET"], [`v1/retention/projects/${id}/bundle`, "POST"], [`v1/retention/bundles/${ticket}`, "GET"],
  ["v1/admin/config", "GET"], ["v1/admin/dashboard", "GET"], ["v1/admin/plans", "GET"], ["v1/admin/plans/pro", "PUT"],
  ["v1/admin/audit", "GET"], ["v1/admin/users", "GET"], ["v1/admin/users", "POST"], [`v1/admin/users/${id}`, "PATCH"],
  [`v1/admin/users/${id}/grant`, "POST"], [`v1/admin/users/${id}/projects`, "POST"], [`v1/admin/projects/${id}/clips`, "POST"],
  [`v1/admin/artifacts/${id}/download-url`, "POST"], ["v1/admin/campaigns", "GET"], ["v1/admin/campaigns", "POST"], [`v1/admin/campaigns/${id}`, "PUT"],
  ["v1/account/marketing", "GET"], ["v1/account/marketing", "PUT"], ["v1/account/activity", "POST"], ["v1/account/visit", "POST"],
  ["v1/marketing/unsubscribe", "POST"], [`v1/marketing/offers/${id}/open`, "POST"], [`v1/marketing/offers/${id}/click`, "POST"],
];
it.each(allowed)("allows only the explicit commercial/administrative route %s %s and forwards session/CSRF", async (route, method) => {
  const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => Response.json({fixture: true}));
  const request = incoming(route, method); const response = await proxyRequest(request, route.split("/"), "http://api:8000", fetcher);
  expect(response.status).toBe(200); const [url, init] = fetcher.mock.calls[0]; expect(String(url)).toBe(`http://api:8000/${route}`);
  expect(new Headers(init?.headers).get("cookie")).toBe("studio_session=fictional"); expect(new Headers(init?.headers).get("x-csrf-token")).toBe("fictional-csrf");
  if (method !== "GET") expect(init?.body).toBe(request.body);
});
it.each(["v1/billing/webhook", "v1/billing/webhook/extra", "v1/admin/users/delete", `v1/admin/users/${id}/password`,
  `v1/marketing/offers/${id}/other`, "v1/marketing/preferences", `v1/retention/bundles/${ticket}/extra`])(
  "does not expose provider webhooks or neighboring administrative routes to the browser: %s", async route => {
    const fetcher = vi.fn(); expect((await proxyRequest(incoming(route, "POST"), route.split("/"), "http://api:8000", fetcher)).status).toBe(404); expect(fetcher).not.toHaveBeenCalled();
  });
it.each([`v1/marketing/offers/${id}/open`, `v1/marketing/offers/${id}/click`, "v1/marketing/unsubscribe", "v1/admin/users", "v1/billing/checkout"])(
  "keeps origin protection on public capabilities and privileged writes: %s", async route => {
    for (const origin of [null, "https://hostile.example.invalid"]) {
      const fetcher = vi.fn(); expect((await proxyRequest(incoming(route, "POST", "", origin), route.split("/"), "http://api:8000", fetcher)).status).toBe(403); expect(fetcher).not.toHaveBeenCalled();
    }
  });
it.each(["v1/admin/users", "v1/admin/audit"])("accepts bounded pagination only on %s", async route => {
  const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => Response.json([]));
  expect((await proxyRequest(incoming(route, "GET", "?limit=100&offset=1000000"), route.split("/"), "http://api:8000", fetcher)).status).toBe(200);
  expect(String(fetcher.mock.calls[0][0])).toBe(`http://api:8000/${route}?limit=100&offset=1000000`);
});
it.each(["?offset=-1", "?limit=0", "?limit=101", "?offset=1000001", "?offset=01", "?limit=1.5", "?offset=0&offset=1", "?limit=50&limit=50", "?token=private", "?reason=private", "?revision=1"])(
  "rejects an invalid or private query before contacting administrative backend: %s", async query => {
    const fetcher = vi.fn(); expect((await proxyRequest(incoming("v1/admin/users", "GET", query), ["v1", "admin", "users"], "http://api:8000", fetcher)).status).toBe(400); expect(fetcher).not.toHaveBeenCalled();
  });
it.each([["v1/admin/dashboard", "GET"], ["v1/admin/users", "POST"], ["v1/billing", "GET"], [`v1/marketing/offers/${id}/click`, "POST"]])(
  "does not widen pagination support to unrelated routes or writes: %s %s", async (route, method) => {
    const fetcher = vi.fn(); expect((await proxyRequest(incoming(route, method, "?limit=50"), route.split("/"), "http://api:8000", fetcher)).status).toBe(400); expect(fetcher).not.toHaveBeenCalled();
  });
