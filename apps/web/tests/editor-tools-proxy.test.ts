// @vitest-environment node
import {describe, expect, it, vi} from "vitest";

import {proxyRequest} from "../lib/proxy";

const id="11111111-1111-4111-8111-111111111111";
const allowed=[
  {method:"POST",path:["v1","clips",id,"smart-cut"]},
  {method:"GET",path:["v1","clips",id,"history"]},
  {method:"POST",path:["v1","clips",id,"undo"]},
  {method:"POST",path:["v1","clips",id,"redo"]},
  {method:"GET",path:["v1","clips",id,"previews"]},
  {method:"POST",path:["v1","clips",id,"previews"]},
  {method:"POST",path:["v1","clips",id,"variants"]},
  {method:"POST",path:["v1","clips",id,"scene-edits"]},
  {method:"GET",path:["v1","editor","templates"]},
  {method:"GET",path:["v1","projects",id,"brand-kit"]},
  {method:"PUT",path:["v1","projects",id,"brand-kit"]},
  {method:"DELETE",path:["v1","projects",id,"brand-kit"]},
  {method:"POST",path:["v1","projects",id,"brand-assets"]},
  {method:"GET",path:["v1","projects",id,"asset-library"]},
  {method:"GET",path:["v1","system","hardware"]},
  {method:"POST",path:["v1","storage","cache-cleanup","preview"]},
  {method:"POST",path:["v1","storage","cache-cleanup"]},
  {method:"POST",path:["v1","deletions","batch-preview"]},
  {method:"POST",path:["v1","deletions","batch-execute"]},
];
function request(path:string[],method="GET",query="",headers:Record<string,string>={}) {
  return new Request(`http://127.0.0.1:3000/api/backend/${path.join("/")}${query}`,{
    method,headers:{host:"127.0.0.1:3000",origin:"http://127.0.0.1:3000",cookie:"other=omit; studio_session=fixture-signed-session",...headers},
    ...(["GET","HEAD"].includes(method)?{}:{body:JSON.stringify({expected_revision:1})}),
  });
}

describe("professional editor routes through the authenticated proxy",()=>{
  it.each(allowed)("forwards $method $path only to the local upstream",async({method,path})=>{
    const fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>Response.json({ok:true}));
    const incoming=request(path,method,"",{"content-type":"application/json","idempotency-key":"fixture-key",authorization:"Bearer never-forward"});
    const output=await proxyRequest(incoming,path,"http://api:8000",fetcher);
    expect(output.status).toBe(200);expect(fetcher).toHaveBeenCalledTimes(1);
    expect(String(fetcher.mock.calls[0][0])).toBe(`http://api:8000/${path.join("/")}`);
    const init=fetcher.mock.calls[0][1]!, forwarded=new Headers(init.headers);
    expect(init.method).toBe(method);expect(init.redirect).toBe("manual");
    expect(forwarded.get("cookie")).toBe("studio_session=fixture-signed-session");
    expect(forwarded.get("idempotency-key")).toBe("fixture-key");expect(forwarded.has("authorization")).toBe(false);
  });

  it.each(allowed.flatMap(route=>["GET","POST","PUT","PATCH","DELETE"].filter(method=>!allowed.some(item=>item.method===method && item.path.join("/")===route.path.join("/"))).map(method=>({method,path:route.path}))))("denies undeclared $method $path before network access",async({method,path})=>{
    const fetcher=vi.fn();expect((await proxyRequest(request(path,method),path,"http://api:8000",fetcher)).status).toBe(404);expect(fetcher).not.toHaveBeenCalled();
  });

  it.each([
    ["v1","clips","not-a-uuid","undo"], ["v1","clips",id,"history","export"], ["v1","clips",id,"previews",id],
    ["v1","projects",id,"brand-assets",id], ["v1","system","hardware","gpu"], ["v1","storage","cache-cleanup","execute"],
    ["v1","deletions","batch-cancel"], ["v1","editor","templates","podcast"], ["v1","projects",id,"fonts"],
  ])("denies nearby undeclared route %j",async(...path)=>{
    const fetcher=vi.fn();expect((await proxyRequest(request(path,"POST"),path,"http://api:8000",fetcher)).status).toBe(404);expect(fetcher).not.toHaveBeenCalled();
  });

  it("refuses query strings on the new routes and cross-origin writes",async()=>{
    const fetcher=vi.fn();const path=["v1","clips",id,"previews"];
    expect((await proxyRequest(request(path,"GET","?revision=2"),path,"http://api:8000",fetcher)).status).toBe(400);
    expect((await proxyRequest(request(path,"POST","",{origin:"http://evil.invalid"}),path,"http://api:8000",fetcher)).status).toBe(403);
    expect(fetcher).not.toHaveBeenCalled();
  });
});
