// @vitest-environment node
import { describe, expect, it, vi } from "vitest";
import { proxyRequest } from "../lib/proxy";
const id = "11111111-1111-4111-8111-111111111111";
const endpoint = ["v1", "projects"];
function request(method = "GET", headers: Record<string,string> = {}, body?: string) {
  return new Request("http://127.0.0.1:3000/api/backend/v1/projects", {
    method, headers: { host: "127.0.0.1:3000", ...(method === "GET" ? {} : { origin: "http://127.0.0.1:3000" }), ...headers }, body,
  });
}
describe("bounded authenticated proxy", () => {
  it.each([
    {method:"GET",path:["v1","effects"]},
    {method:"GET",path:["v1","ai-editor","runtime"]},
    {method:"POST",path:["v1","jobs",id,"auto-edit","cancel"]},
    {method:"POST",path:["v1","clips",id,"local-assets"]},
    {method:"POST",path:["v1","projects",id,"deletion-preview"]},
    {method:"POST",path:["v1","videos",id,"deletion-preview"]},
    {method:"POST",path:["v1","deletions",id,"cancel-jobs"]},
    {method:"POST",path:["v1","deletions",id,"execute"]},
  ])("forwards professional editor route $method $path with its original body and session", async ({method,path}) => {
    const fetcher=vi.fn(async (_input:RequestInfo|URL,_init?:RequestInit) => Response.json({status:"fixture"}));
    const incoming=request(method,{cookie:"other=private; studio_session=fixture","content-type":"application/json","idempotency-key":"professional-fixture"},method === "POST" ? JSON.stringify({confirmed:true}) : undefined);
    const output=await proxyRequest(incoming,path,"http://api:8000",fetcher);
    expect(output.status).toBe(200);
    expect(String(fetcher.mock.calls[0][0])).toBe(`http://api:8000/${path.join("/")}`);
    const init=fetcher.mock.calls[0][1]!;
    expect(new Headers(init.headers).get("cookie")).toBe("studio_session=fixture");
    if(method === "POST") expect(init.body).toBe(incoming.body);
  });
  it.each([
    {method:"POST",path:["v1","effects"]},
    {method:"POST",path:["v1","ai-editor","runtime"]},
    {method:"GET",path:["v1","jobs",id,"auto-edit","cancel"]},
    {method:"GET",path:["v1","clips",id,"local-assets"]},
    {method:"GET",path:["v1","projects",id,"deletion-preview"]},
    {method:"DELETE",path:["v1","videos",id]},
    {method:"GET",path:["v1","deletions",id,"execute"]},
    {method:"DELETE",path:["v1","deletions",id,"execute"]},
    {method:"POST",path:["v1","deletions",id,"purge"]},
  ])("blocks unsupported professional action $method $path before contacting the API", async ({method,path}) => {
    const fetcher=vi.fn();
    expect((await proxyRequest(request(method),path,"http://api:8000",fetcher)).status).toBe(404);
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("requires the trusted origin on professional writes without bypassing preview confirmation", async () => {
    const path=["v1","deletions",id,"execute"];
    const fetcher=vi.fn(async (_input:RequestInfo|URL,_init?:RequestInit) => Response.json({error:{code:"CONFIRMATION_REQUIRED"}},{status:422}));
    expect((await proxyRequest(request("POST",{origin:"https://evil.test"},"{}"),path,"http://api:8000",fetcher)).status).toBe(403);
    expect(fetcher).not.toHaveBeenCalled();
    const incoming=request("POST",{"content-type":"application/json"},JSON.stringify({confirmed:false}));
    const output=await proxyRequest(incoming,path,"http://api:8000",fetcher);
    expect(output.status).toBe(422);
    expect(await output.json()).toEqual({error:{code:"CONFIRMATION_REQUIRED"}});
    expect(fetcher.mock.calls[0][1]!.body).toBe(incoming.body);
  });
  it("streams authenticated AI edit requests and refuses a read on the same route", async () => {
    const fetcher = vi.fn(async (_input:RequestInfo|URL,_init?:RequestInit) => Response.json({id,status:"PENDING",scope:"render"},{status:202}));
    const incoming = request("POST",{cookie:"studio_session=fixture","content-type":"application/json","idempotency-key":"ai-fixture"},JSON.stringify({expected_revision:1,options:{zoom:true}}));
    const path = ["v1","clips",id,"ai-edits"];
    expect((await proxyRequest(incoming,path,"http://api:8000",fetcher)).status).toBe(202);
    const init = fetcher.mock.calls[0][1] as RequestInit;
    expect(init.body).toBe(incoming.body);
    expect(new Headers(init.headers).get("idempotency-key")).toBe("ai-fixture");
    expect((await proxyRequest(request(),path,"http://api:8000",fetcher)).status).toBe(404);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it.each(["example.com:3000", "localhost.evil:3000", "api:3000", "127.0.0.1:8000"])("rejects Host %s", async host => {
    const fetcher = vi.fn(); const response = await proxyRequest(request("GET", {host}), endpoint, "http://api:8000", fetcher);
    expect(response.status).toBe(403); expect(fetcher).not.toHaveBeenCalled();
  });
  it.each(["https://evil.test", "null", "http://localhost:3001"])("rejects Origin %s", async origin => {
    expect((await proxyRequest(request("POST", {origin}, "{}"), endpoint, "http://api:8000", vi.fn())).status).toBe(403);
  });
  it("requires Origin for cookie writes", async () => {
    const incoming = new Request("http://127.0.0.1:3000/api/backend/v1/projects", {method:"POST", headers:{host:"127.0.0.1:3000"}});
    expect((await proxyRequest(incoming, endpoint, "http://api:8000", vi.fn())).status).toBe(403);
  });
  it.each(["https://external.test", "http://api:8000/path", "http://user:password@api:8000", "file:///tmp/private", "http://api:8000/?next=evil"])("denies untrusted configuration %s", async url => {
    const fetcher = vi.fn(); expect((await proxyRequest(request(), endpoint, url, fetcher)).status).toBe(503); expect(fetcher).not.toHaveBeenCalled();
  });
  it.each([{path:["v1","..","projects"]}, {path:["v1","projects/secret"]}, {path:["health","ready"]}, {path:["v1","admin"]}])("denies arbitrary route $path", async ({path}) => {
    const fetcher=vi.fn(); expect((await proxyRequest(request(), path, "http://api:8000", fetcher)).status).toBeGreaterThanOrEqual(400); expect(fetcher).not.toHaveBeenCalled();
  });
  it("streams Range and forwards only the signed cookie, never Authorization", async () => {
    const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response(new Uint8Array([1,2,3]), {status:206, headers:{"Content-Range":"bytes 0-2/10", "Accept-Ranges":"bytes", "Content-Length":"3", "Content-Type":"video/mp4"}}));
    const output = await proxyRequest(request("GET", {range:"bytes=0-2",cookie:"other=private; studio_session=signed-value",authorization:"Bearer do-not-forward"}), ["v1","artifacts",id,"content"], "http://api:8000", fetcher);
    const init = fetcher.mock.calls[0][1] as RequestInit;
    expect(new Headers(init.headers).get("cookie")).toBe("studio_session=signed-value");
    expect(new Headers(init.headers).has("authorization")).toBe(false);
    expect(new Headers(init.headers).get("range")).toBe("bytes=0-2");
    expect(output.status).toBe(206); expect(output.headers.get("content-range")).toBe("bytes 0-2/10");
    expect(Array.from(new Uint8Array(await output.arrayBuffer()))).toEqual([1,2,3]);
  });
  it("passes login/logout Set-Cookie attributes and streams upload body", async () => {
    const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response("{}", {headers:{"Set-Cookie":"studio_session=signed; HttpOnly; SameSite=strict; Path=/"}}));
    const incoming=request("POST", {"content-type":"multipart/form-data; boundary=fixture", "idempotency-key":"fixture-only"}, "fixture-body");
    const output = await proxyRequest(incoming, ["v1","projects",id,"videos"], "http://localhost:8000", fetcher);
    const init = fetcher.mock.calls[0][1] as RequestInit & {duplex:string};
    expect(init.body).toBe(incoming.body); expect(init.duplex).toBe("half");
    expect(new Headers(init.headers).get("origin")).toBe("http://127.0.0.1:3000");
    expect(output.headers.get("set-cookie")).toContain("HttpOnly");
  });
  it("blocks redirects and sanitizes transport failures", async () => {
    const redirected=await proxyRequest(request(), endpoint, "http://api:8000", vi.fn(async () => new Response(null,{status:302,headers:{Location:"https://evil.test"}})));
    expect(redirected.status).toBe(502);
    const failed=await proxyRequest(request(), endpoint, "http://api:8000", vi.fn(async () => {throw new Error("private information");}));
    expect(await failed.text()).not.toContain("private information"); expect(failed.status).toBe(502);
  });
  it("permits revision query only on render route", async () => {
    const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response("{}"));
    const incoming = new Request(`http://127.0.0.1:3000/api/backend/v1/clips/${id}/renders?revision=2`, {method:"POST",headers:{host:"127.0.0.1:3000",origin:"http://127.0.0.1:3000"}});
    expect((await proxyRequest(incoming,["v1","clips",id,"renders"],"http://api:8000",fetcher)).status).toBe(200);
    expect(String(fetcher.mock.calls[0][0])).toContain("revision=2");
  });
  it.each(["GET","POST"])("allows %s only on project-scoped music library with a streamed body", async method => {
    const fetcher=vi.fn(async (_input:RequestInfo|URL,_init?:RequestInit) => new Response("[]"));
    const incoming=request(method,{cookie:"studio_session=fixture",...(method === "POST" ? {"content-type":"multipart/form-data; boundary=fixture"} : {})},method === "POST" ? "authorized=true" : undefined);
    const output=await proxyRequest(incoming,["v1","projects",id,"music-assets"],"http://api:8000",fetcher);
    expect(output.status).toBe(200); expect(String(fetcher.mock.calls[0][0])).toBe(`http://api:8000/v1/projects/${id}/music-assets`);
    if (method === "POST") expect(fetcher.mock.calls[0][1]!.body).toBe(incoming.body);
  });
  it("streams authenticated audio Range through the dedicated music content route", async () => {
    const fetcher=vi.fn(async (_input:RequestInfo|URL,_init?:RequestInit) => new Response(new Uint8Array([1,2]),{status:206,headers:{"Content-Type":"audio/wav","Content-Range":"bytes 0-1/20","Accept-Ranges":"bytes"}}));
    const output=await proxyRequest(request("GET",{range:"bytes=0-1",cookie:"studio_session=fixture"}),["v1","music-assets",id,"content"],"http://api:8000",fetcher);
    expect(output.status).toBe(206); expect(output.headers.get("content-type")).toBe("audio/wav");
    expect(new Headers(fetcher.mock.calls[0][1]!.headers).get("range")).toBe("bytes=0-1");
    expect(Array.from(new Uint8Array(await output.arrayBuffer()))).toEqual([1,2]);
  });
  it.each([{method:"DELETE",path:["v1","music-assets",id,"content"]},{method:"POST",path:["v1","music-assets",id,"content"]},{method:"GET",path:["v1","music-assets"]}])("denies unsupported music action $method $path", async ({method,path}) => {
    const fetcher=vi.fn(); expect((await proxyRequest(request(method),path,"http://api:8000",fetcher)).status).toBe(404); expect(fetcher).not.toHaveBeenCalled();
  });
});
