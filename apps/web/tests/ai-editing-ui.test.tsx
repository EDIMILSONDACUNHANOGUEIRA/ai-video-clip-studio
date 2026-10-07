import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { AIEditingPanel } from "../components/ai-editing-panel";
import { AssetPanel } from "../components/asset-panel";
import { defaultAIOptions } from "../lib/ai-editing";
import type { AIReport, Clip, Job } from "../lib/types";
import { document } from "./fixtures";

const id = "11111111-1111-4111-8111-111111111111", planId = "22222222-2222-4222-8222-222222222222";
const clip: Clip = {id, project_id:id, job_id:id, revision:1, revision_id:id, source_duration_us:30_000_000,
  document, score:70, coverage:.7, reasons:[], score_scope:"original_selection", artifacts:[]};
const job: Job = {id, project_id:id, video_id:id, status:"COMPLETED", stage:"DONE", progress:100, scope:"render", attempts:1};
afterEach(() => vi.unstubAllGlobals());

it("submits an immutable AI edit and consumes the completed job without loading optional assets", async () => {
  const saved = vi.fn(), created = vi.fn();
  const fetcher = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    if (String(url).endsWith("/ai-edits") && init?.method === "POST") return Response.json({id,status:"PENDING"});
    if (String(url).includes("/jobs/")) return Response.json(job);
    return Response.json({...clip, revision:2});
  }); vi.stubGlobal("fetch", fetcher);
  render(<AIEditingPanel clip={clip} disabled={false} onSaved={saved} onJob={created} onBusy={vi.fn()}/>);
  fireEvent.click(screen.getByRole("checkbox", {name:"Remover pausas elegíveis"}));
  fireEvent.click(screen.getByRole("button", {name:"Editar com IA"}));
  await waitFor(() => expect(saved).toHaveBeenCalledWith(expect.objectContaining({revision:2})));
  const post = fetcher.mock.calls.find(([url, request]) => String(url).endsWith("/ai-edits") && request?.method === "POST")!;
  const body = JSON.parse(post[1]!.body as string);
  expect(body.expected_revision).toBe(1); expect(body.options.remove_pauses).toBe(true);
  expect(new Headers(post[1]?.headers).get("Idempotency-Key")).toBeTruthy();
  expect(created).toHaveBeenCalledWith(job);
  expect(fetcher.mock.calls.some(([url]) => String(url).includes("/assets") || String(url).includes("asset-providers"))).toBe(false);
});

it("disables review decisions using the saved plan ID and retains the original options", async () => {
  const report: AIReport = {options:defaultAIOptions, proposal:{category:{category:"educational",method:"heuristic"}, timeline:[
    {start_us:1_000_000,end_us:2_000_000,action:{type:"zoom",reason:"Aproximar durante trecho observado."}},
  ]}, compilation:{executed:true,applied_decisions:[0],skipped_decisions:[],output_duration_us:20_000_000,sounds:[]}};
  const current: Clip = {...clip, revision:5, ai_edit:{plan_artifact_id:planId,content_url:`/v1/artifacts/${planId}/content`,category:"educational",intensity:"dynamic"}};
  const fetcher = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    if (String(url).includes("/artifacts/")) return Response.json(report);
    if (init?.method === "POST") return Response.json({id,status:"PENDING"});
    if (String(url).includes("/jobs/")) return Response.json({...job,status:"FAILED",error:{code:"FIXTURE",message:"Falha fictícia."}});
    return Response.json(current);
 }); vi.stubGlobal("fetch", fetcher);
  render(<AIEditingPanel clip={current} disabled={false} onSaved={vi.fn()} onJob={vi.fn()} onBusy={vi.fn()}/>);
  await screen.findByText(/Aproximar durante trecho observado/);
  expect(screen.getByRole("checkbox", {name:/Zoom ·/})).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", {name:"Revisar este plano manualmente"}));
  fireEvent.click(screen.getByRole("checkbox", {name:/Zoom ·/}));
  fireEvent.click(screen.getByRole("button", {name:"Aplicar revisão do plano"}));
  await screen.findByText("Falha fictícia.");
  const post = fetcher.mock.calls.find(([, request]) => request?.method === "POST")!;
  const body = JSON.parse(post[1]!.body as string);
  expect(body.source_plan_id).toBe(planId); expect(body.disabled_decisions).toEqual([0]);
  expect(body.expected_revision).toBe(5); expect(body.options).toEqual(report.options);
  expect(body).not.toHaveProperty("proposal");
});

it("requires public-topic consent and never loads provider thumbnails in the browser", async () => {
  const candidate = {id:"17",kind:"image",provider:"pexels",topic:"technology",author:"Fictitious author",license:"Pexels",origin:"https://www.pexels.com/photo/example/",license_url:"https://www.pexels.com/license/",attribution:"Fictitious author · Pexels"};
  const fetcher = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    if (String(url).endsWith("asset-providers")) return Response.json({pexels:{enabled:true,license_confirmed:true}});
    if (String(url).endsWith("/assets")) return Response.json([]);
    if (init?.method === "POST") return Response.json({id,status:"PENDING"});
    if (String(url).includes("/jobs/")) return Response.json({...job,scope:"asset_search",artifacts:[{id:planId,kind:"ASSET_SEARCH",content_url:`/v1/artifacts/${planId}/content`}]});
    return Response.json({candidates:[candidate]});
  }); vi.stubGlobal("fetch", fetcher);
  render(<AssetPanel clip={clip} disabled={false} visuals={[]} sounds={[]} onVisuals={vi.fn()} onSounds={vi.fn()} onJob={vi.fn()} onBusy={vi.fn()}/>);
  expect(screen.getByRole("button", {name:"Buscar recursos"})).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", {name:"Autorizo enviar apenas este tema público ao provedor."}));
  await waitFor(() => expect(screen.getByRole("button", {name:"Buscar recursos"})).toBeEnabled());
  fireEvent.click(screen.getByRole("button", {name:"Buscar recursos"}));
  await screen.findByRole("button", {name:"Importar recurso 17"});
  const post = fetcher.mock.calls.find(([, request]) => request?.method === "POST")!;
  expect(JSON.parse(post[1]!.body as string)).toEqual({operation:"search",provider:"pexels",kind:"video",topic:"technology",public_query_authorized:true,paid_generation_authorized:false});
  expect(fetcher.mock.calls.every(([url]) => String(url).startsWith("/api/backend/v1/"))).toBe(true);
  expect(screen.queryByRole("img")).toBeNull();
});

it("blocks new AI edits while the parent has unsaved changes", () => {
  render(<AIEditingPanel clip={clip} disabled={true} onSaved={vi.fn()} onJob={vi.fn()} onBusy={vi.fn()}/>);
  expect(screen.getByRole("button", {name:"Editar com IA"})).toBeDisabled();
});

it.each(["approved", "legacy", "compilation_only"] as const)(
  "shows technical approval only after both reviews: %s", async state => {
    const technical = {version:"editor-review-v1" as const,stage:"compilation" as const,status:"approved" as const,checks:["source_identity"]};
    const report: AIReport = {options:defaultAIOptions, proposal:{category:{category:"educational",method:"heuristic"},timeline:[]},
      compilation:{executed:true,applied_decisions:[],skipped_decisions:[],output_duration_us:20_000_000,sounds:[]},
      ...(state === "legacy" ? {} : {workflow:{version:"director-tools-reviewer-v1" as const,director:"generated" as const,
        compilation_review:technical,...(state === "approved" ? {render_review:{...technical,stage:"render" as const}} : {})}})};
    const current: Clip = {...clip,ai_edit:{plan_artifact_id:planId,content_url:"/v1/artifacts/"+planId+"/content",category:"educational",intensity:"dynamic"}};
    vi.stubGlobal("fetch",vi.fn(async () => Response.json(report)));
    render(<AIEditingPanel clip={current} disabled={false} onSaved={vi.fn()} onJob={vi.fn()} onBusy={vi.fn()}/>);
    await screen.findByText("Decisões da revisão");
    expect(Boolean(screen.queryByText(/Revisão técnica aprovada/))).toBe(state === "approved");
  }
);

it("keeps the existing clip when technical review rejects an asynchronous render", async () => {
  const saved=vi.fn();
  vi.stubGlobal("fetch",vi.fn(async (url:RequestInfo|URL,init?:RequestInit) => {
    if (init?.method === "POST") return Response.json({id,status:"PENDING"});
    if (String(url).includes("/jobs/")) return Response.json({...job,status:"FAILED",error:{
      code:"AI_REVIEW_RENDER_REJECTED",message:"A revisão técnica encontrou uma inconsistência na edição. A versão anterior foi preservada."
    }});
    throw new Error("A rejected render must not fetch a new revision");
  }));
  render(<AIEditingPanel clip={clip} disabled={false} onSaved={saved} onJob={vi.fn()} onBusy={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button",{name:"Editar com IA"}));
  await screen.findByText(/A versão anterior foi preservada/);
  expect(saved).not.toHaveBeenCalled();
  expect(screen.getByRole("button",{name:"Editar com IA"})).toBeEnabled();
});
