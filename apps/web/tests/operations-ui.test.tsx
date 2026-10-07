import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { Studio } from "../components/studio";
import { ConnectionHelp } from "../components/connection-help";
import { StoragePanel } from "../components/storage-panel";
import { Login } from "../components/login";
import { api, ApiError } from "../lib/api";

afterEach(()=>vi.unstubAllGlobals());
it("rechecks an existing session after a login transport failure without resending a token",async()=>{
  const entered=vi.fn(async()=>{}), fetcher=vi.fn(); vi.stubGlobal("fetch",fetcher);
  render(<Login initialError="A API local está indisponível." onEntered={entered}/>);
  fireEvent.click(screen.getByRole("button",{name:"Tentar novamente"}));
  await waitFor(()=>expect(entered).toHaveBeenCalledTimes(1));
  // Only the read-only login configuration may be requested; no token is sent again.
  expect(fetcher.mock.calls.map(([url,init])=>[String(url),init?.method])).toEqual([["/api/backend/v1/auth/config",undefined]]);
  expect(screen.getByLabelText("Token local")).toHaveValue("");
});
it("shows a connection recovery screen instead of asking for another token when the API is down", async()=>{
  let unavailable=true;
  const fetcher=vi.fn(async()=>unavailable ? Response.json({error:{code:"API_UNAVAILABLE"}},{status:502}) : Response.json({error:{code:"AUTH_REQUIRED"}},{status:401}));
  vi.stubGlobal("fetch",fetcher); render(<Studio/>);
  await screen.findByRole("heading",{name:"Vamos reconectar seu Studio"});
  expect(screen.queryByLabelText("Token local")).toBeNull();
  unavailable=false; fireEvent.click(screen.getByRole("button",{name:"Tentar novamente"}));
  await screen.findByLabelText("Token local");
});
it("keeps an authenticated workspace on a temporary API error and reloads it without another login", async()=>{
  const id="11111111-1111-4111-8111-111111111111";
  let unavailable=true;
  vi.stubGlobal("fetch",vi.fn(async(url:RequestInfo|URL)=>{
    if (String(url).endsWith("/v1/projects")) return Response.json([{id,title:"Projeto fictício preservado",platform:"youtube_shorts",duration_preset:"auto",style:"podcast"}]);
    if (unavailable) return Response.json({error:{code:"DATABASE_UNAVAILABLE"}},{status:503});
    return Response.json([]);
  }));
  render(<Studio/>); await screen.findByText(/O banco local está indisponível/);
  expect(screen.queryByLabelText("Token local")).toBeNull();
  unavailable=false; fireEvent.click(screen.getByRole("button",{name:"Tentar novamente"}));
  await waitFor(()=>expect(screen.queryByRole("alert")).toBeNull());
  expect(screen.getByRole("heading",{name:"Projeto fictício preservado"})).toBeInTheDocument();
});
it("checks readiness explicitly without transmitting the login token or creating a session", async()=>{
  const fetcher=vi.fn(async(_url:RequestInfo|URL,_init?:RequestInit)=>Response.json({status:"ready"})); vi.stubGlobal("fetch",fetcher);
  render(<ConnectionHelp/>); expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button",{name:"Verificar serviços"}));
  await screen.findByText(/API, banco e fila estão disponíveis/);
  expect(fetcher.mock.calls[0][0]).toBe("/api/status");
  expect(fetcher.mock.calls[0][1]).not.toHaveProperty("body");
  fireEvent.click(screen.getByText("Como acessar pela primeira vez"));
  expect(screen.getByText("STUDIO_LOCAL_API_TOKEN")).toBeVisible();
});
it("reports partial storage measurements and offers an offline preview without deleting through HTTP", async()=>{
  const fetcher=vi.fn(async(_url:RequestInfo|URL,_init?:RequestInit)=>Response.json({registered_bytes:1024,has_active_jobs:true,projects:[],local:{bytes:2048,files:2,temporary_bytes:1024,temporary_files:1,complete:false,disk_free_bytes:5120,disk_total_bytes:10000},cleanup:{minimum_age_days:7,offline_confirmation_required:true}}));
  vi.stubGlobal("fetch",fetcher); render(<StoragePanel onClose={vi.fn()}/>);
  await screen.findByText(/Medição parcial/);
  fireEvent.click(screen.getByText("Limpeza controlada de temporários"));
  expect(screen.getByText(/Há processamento ativo/)).toBeVisible();
  expect(screen.getByText(/Limpar-Temporarios.ps1/)).toBeVisible();
  // Two reads (storage usage and the plan summary); nothing is deleted through HTTP.
  expect(fetcher.mock.calls.map(([url])=>String(url)).sort()).toEqual(["/api/backend/v1/account/usage","/api/backend/v1/storage/usage"]);
  expect(fetcher.mock.calls.every(([,init])=>init?.method===undefined)).toBe(true);
});
it("turns malformed successful responses into a safe actionable API error", async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>new Response("private upstream text",{status:200})));
  await expect(api("/v1/projects")).rejects.toMatchObject({code:"INVALID_RESPONSE",status:502});
  try {await api("/v1/projects");} catch (error) {expect((error as ApiError).message).not.toContain("private upstream text");}
});
