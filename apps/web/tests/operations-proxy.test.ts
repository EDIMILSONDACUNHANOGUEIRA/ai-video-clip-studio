// @vitest-environment node
import { expect, it, vi } from "vitest";
import { healthRequest, proxyRequest } from "../lib/proxy";
function incoming(host="127.0.0.1:3000") {return new Request("http://127.0.0.1:3000/api/status",{headers:{host,cookie:"studio_session=private-cookie",authorization:"Bearer private-header"}});}
it("uses only the fixed readiness endpoint without forwarding credentials or upstream details",async()=>{
  const fetcher=vi.fn(async(_url:RequestInfo|URL,_init?:RequestInit)=>Response.json({status:"ready",private:"must not appear"}));
  const output=await healthRequest(incoming(),"http://api:8000",fetcher);
  expect(String(fetcher.mock.calls[0][0])).toBe("http://api:8000/health/ready");
  expect(fetcher.mock.calls[0][1]?.headers).toBeUndefined();
  expect(await output.json()).toEqual({status:"ready"});
  expect(output.headers.get("cache-control")).toBe("no-store");
});
it.each(["https://external.test","http://private:secret@api:8000","http://api:8000/path"])("rejects readiness configuration %s",async url=>{
  const fetcher=vi.fn(); const response=await healthRequest(incoming(),url,fetcher);
  expect(await response.json()).toEqual({status:"configuration_required"}); expect(fetcher).not.toHaveBeenCalled();
});
it("rejects hostile hosts and sanitizes failures and redirects",async()=>{
  const fetcher=vi.fn(async()=>{throw new Error("private failure");});
  expect((await healthRequest(incoming("evil.test"),"http://api:8000",fetcher)).status).toBe(403); expect(fetcher).not.toHaveBeenCalled();
  expect(await (await healthRequest(incoming(),"http://api:8000",fetcher)).json()).toEqual({status:"unavailable"});
  expect(await (await healthRequest(incoming(),"http://api:8000",vi.fn(async()=>new Response(null,{status:302})))).json()).toEqual({status:"unavailable"});
});
it("allows only a read of storage usage and never an HTTP cleanup route",async()=>{
  const fetcher=vi.fn(async()=>Response.json({}));
  expect((await proxyRequest(incoming(),["v1","storage","usage"],"http://api:8000",fetcher)).status).toBe(200);
  expect((await proxyRequest(incoming(),["v1","storage","cleanup"],"http://api:8000",fetcher)).status).toBe(404);
  expect(fetcher).toHaveBeenCalledTimes(1);
});
