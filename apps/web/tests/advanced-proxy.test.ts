// @vitest-environment node
import {describe, expect, it, vi} from "vitest";

import {proxyRequest} from "../lib/proxy";

const id="11111111-1111-4111-8111-111111111111";
const allowed=[
  {method:"GET",path:["v1","advanced","runtime"]},
  {method:"GET",path:["v1","editor","color","runtime"]},
  {method:"GET",path:["v1","editor","timeline","runtime"]},
  {method:"POST",path:["v1","editor","color","preview"]},
  {method:"POST",path:["v1","editor","color","cube"]},
  {method:"GET",path:["v1","clips",id,"timeline.otio"]},
  {method:"POST",path:["v1","clips",id,"timeline","validate"]},
];
function request(path:string[],method="GET",query="",headers:Record<string,string>={}) {
  return new Request(`http://127.0.0.1:3000/api/backend/${path.join("/")}${query}`,{
    method,headers:{host:"127.0.0.1:3000",origin:"http://127.0.0.1:3000",cookie:"unrelated=omit; studio_session=fixture-signed-session",...headers},
    ...(method==="POST"?{body:JSON.stringify({otio_json:"fixture-only"})}:{})
  });
}

describe("explicit professional routes through the authenticated proxy",()=>{
  it.each(allowed)("forwards the declared $method $path only to the local upstream",async({method,path})=>{
    const fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>Response.json({available:true}));
    const incoming=request(path,method,"",{"content-type":"application/json",authorization:"Bearer never-forward", "x-forwarded-host":"external.invalid","idempotency-key":"fixture-action"});
    const output=await proxyRequest(incoming,path,"http://api:8000",fetcher);
    expect(output.status).toBe(200);expect(fetcher).toHaveBeenCalledTimes(1);
    expect(String(fetcher.mock.calls[0][0])).toBe(`http://api:8000/${path.join("/")}`);
    const init=fetcher.mock.calls[0][1]!;
    expect(init.method).toBe(method);expect(init.redirect).toBe("manual");expect(init.cache).toBe("no-store");
    const forwarded=new Headers(init.headers);
    expect(forwarded.get("cookie")).toBe("studio_session=fixture-signed-session");
    expect(forwarded.get("origin")).toBe("http://127.0.0.1:3000");
    expect(forwarded.get("idempotency-key")).toBe("fixture-action");
    expect(forwarded.has("authorization")).toBe(false);expect(forwarded.has("x-forwarded-host")).toBe(false);
    if(method==="POST")expect(init.body).toBe(incoming.body);else expect(init.body).toBeUndefined();
  });

  it.each(allowed.flatMap(route=>["GET","POST","HEAD","PUT","PATCH","DELETE","OPTIONS"].filter(method=>method!==route.method).map(method=>({path:route.path,method}))))("denies undeclared $method $path before network access",async({method,path})=>{
    const fetcher=vi.fn();expect((await proxyRequest(request(path,method),path,"http://api:8000",fetcher)).status).toBe(404);expect(fetcher).not.toHaveBeenCalled();
  });

  it.each([
    ["v1","advanced","models"], ["v1","editor","color","configuration"],
    ["v1","color","runtime"], ["v1","timeline","runtime"],
    ["v1","color","preview"], ["v1","color","cube"],
    ["v1","editor","timeline","import"], ["v1","clips",id,"timeline","execute"],
    ["v1","clips",id,"timeline","publish"], ["v1","clips",id,"other.otio"],
    ["v1","clips",id,"timeline.otio","extra"], ["v1","editor","timeline.otio"],
    ["v1","artifacts",id,"content.otio"], ["v1","clips","not-a-uuid","timeline.otio"],
    ["v1","clips",id,"timeline%2eotio"], ["v1","clips",id,"timeline..otio"],
    ["v1","clips",id,"timeline.otio%00"], ["v1","..","clips",id,"timeline.otio"],
    ["v1","clips",id,"timeline.otio/../content"], ["https:","external.invalid","timeline.otio"],
    ["v1","clips",id,"timeline\\otio"], ["v1","clips",id,"timeline.otio?next=https://external.invalid"],
  ].map(path=>({path})))("does not widen path or dot permissions for $path",async({path})=>{
    const fetcher=vi.fn();expect((await proxyRequest(request(path),path,"http://api:8000",fetcher)).status).toBeGreaterThanOrEqual(400);expect(fetcher).not.toHaveBeenCalled();
  });

  it.each(["1","2","1000000"])("allows one bounded GET OTIO revision %s",async revision=>{
    const path=["v1","clips",id,"timeline.otio"],fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>new Response("{}",{headers:{"Content-Type":"application/vnd.opentimelineio+json","Content-Disposition":'attachment; filename="fixture.otio"'}}));
    const output=await proxyRequest(request(path,"GET",`?revision=${revision}`),path,"http://api:8000",fetcher);
    expect(output.status).toBe(200);expect(String(fetcher.mock.calls[0][0])).toBe(`http://api:8000/v1/clips/${id}/timeline.otio?revision=${revision}`);
    expect(output.headers.get("content-disposition")).toContain("fixture.otio");expect(output.headers.get("content-type")).toBe("application/vnd.opentimelineio+json");expect(await output.text()).toBe("{}");
  });

  it.each(["?revision=0","?revision=-1","?revision=01","?revision=1.5","?revision=+1","?revision=1000001","?revision=999999999","?revision=1000000000","?revision=","?revision=1&revision=2","?revision=2&revision=2","?revision=1&next=http://external.invalid","?url=file:///private","?revision%5B%5D=1"])("rejects invalid or ambiguous OTIO query %s before fetch",async query=>{
    const path=["v1","clips",id,"timeline.otio"],fetcher=vi.fn();expect((await proxyRequest(request(path,"GET",query),path,"http://api:8000",fetcher)).status).toBe(400);expect(fetcher).not.toHaveBeenCalled();
  });

  it.each(allowed.filter(route=>route.path.at(-1)!=="timeline.otio"))("denies revision query on $method $path",async({method,path})=>{
    const fetcher=vi.fn();expect((await proxyRequest(request(path,method,"?revision=2"),path,"http://api:8000",fetcher)).status).toBe(400);expect(fetcher).not.toHaveBeenCalled();
  });

  it("retains existing render revision bounds while denying duplicate values",async()=>{
    const path=["v1","clips",id,"renders"],fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>new Response("{}"));
    expect((await proxyRequest(request(path,"POST","?revision=999999999"),path,"http://api:8000",fetcher)).status).toBe(200);
    expect((await proxyRequest(request(path,"POST","?revision=1&revision=2"),path,"http://api:8000",fetcher)).status).toBe(400);expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it.each(["http://external.invalid","http://api:8000/path","http://api:8000/?url=external","http://name:password@api:8000","file:///private","http://169.254.169.254"])("keeps fixed upstream restrictions for new routes with %s",async upstream=>{
    const path=["v1","clips",id,"timeline.otio"],fetcher=vi.fn();expect((await proxyRequest(request(path),path,upstream,fetcher)).status).toBe(503);expect(fetcher).not.toHaveBeenCalled();
  });

  it("requires the trusted origin for timeline validation and passes API auth failures unchanged",async()=>{
    const path=["v1","clips",id,"timeline","validate"],fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>Response.json({error:{code:"AUTH_REQUIRED"}},{status:401}));
    expect((await proxyRequest(request(path,"POST","",{origin:"https://external.invalid"}),path,"http://api:8000",fetcher)).status).toBe(403);expect(fetcher).not.toHaveBeenCalled();
    const noOrigin=new Request(`http://127.0.0.1:3000/api/backend/${path.join("/")}`,{method:"POST",headers:{host:"127.0.0.1:3000"},body:"{}"});
    expect((await proxyRequest(noOrigin,path,"http://api:8000",fetcher)).status).toBe(403);expect(fetcher).not.toHaveBeenCalled();
    const output=await proxyRequest(request(path,"POST"),path,"http://api:8000",fetcher);expect(output.status).toBe(401);expect(await output.json()).toEqual({error:{code:"AUTH_REQUIRED"}});
  });
});
