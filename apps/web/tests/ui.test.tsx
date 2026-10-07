import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { Login } from "../components/login";
import { ProjectForm } from "../components/project-form";
import { UploadPanel } from "../components/upload-panel";
import { ClipEditor } from "../components/editor";
import { Studio } from "../components/studio";
import { document } from "./fixtures";
import type { Clip, Project } from "../lib/types";
const id="11111111-1111-4111-8111-111111111111";
const project: Project={id,title:"Projeto fictício",platform:"youtube_shorts",duration_preset:"15_30",style:"podcast",created_at:"2026-01-01T00:00:00Z"};
const clip: Clip={id,project_id:id,job_id:id,revision:1,revision_id:id,source_duration_us:30_000_000,score:70,coverage:.7,reasons:["Critério heurístico"],score_scope:"original_selection",document,artifacts:[{id,content_url:`/v1/artifacts/${id}/content`}]};
function mockApi(value: unknown) { const fn=vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => Response.json(String(input).endsWith("/music-assets") ? [] : value)); vi.stubGlobal("fetch",fn); return fn; }
it("discards login token and never saves it in browser storage", async () => {
  const storage=vi.spyOn(Storage.prototype,"setItem"); const entered=vi.fn(async () => {}); mockApi({authenticated:true});
  render(<Login onEntered={entered}/>); const input=screen.getByLabelText("Token local");
  fireEvent.change(input,{target:{value:"fictitious-unit-token-at-least-32-characters"}}); fireEvent.click(screen.getByRole("button",{name:"Entrar no Studio"}));
  await waitFor(() => expect(entered).toHaveBeenCalled()); expect(input).toHaveValue(""); expect(storage).not.toHaveBeenCalled();
});
it("renders a real empty workspace without fabricated projects or score cards", async () => {
  mockApi([]); render(<Studio/>); await screen.findByText("Um projeto. Muitas possibilidades.");
  expect(screen.queryByText("CLIP SCORE")).not.toBeInTheDocument(); expect(screen.queryByText("Vídeos enviados")).not.toBeInTheDocument();
});
it("creates project with platform/duration/style selected by the operator", async () => {
  const fetcher=mockApi(project); const created=vi.fn(); render(<ProjectForm onClose={vi.fn()} onCreated={created}/>);
  fireEvent.change(screen.getByLabelText("Nome do projeto"),{target:{value:"Projeto fictício"}});
  fireEvent.change(screen.getByLabelText("Plataforma"),{target:{value:"instagram_reels"}});
  fireEvent.change(screen.getByLabelText("Duração dos cortes"),{target:{value:"30_60"}});
  fireEvent.click(screen.getByRole("button",{name:"Criar projeto"})); await waitFor(() => expect(created).toHaveBeenCalledWith(project));
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string)).toMatchObject({platform:"instagram_reels",duration_preset:"30_60",style:"podcast"});
});
it("requires explicit authorization before uploading a local file", () => {
  render(<UploadPanel project={project} videos={[]} onUploaded={vi.fn()} onJob={vi.fn()}/>);
  const send=screen.getByRole("button",{name:"Enviar vídeo"}); expect(send).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/Escolha um vídeo/),{target:{files:[new File(["synthetic"],"fixture.mp4",{type:"video/mp4"})]}}); expect(send).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", {name: "Tenho autorização para processar este vídeo."})); expect(send).toBeEnabled();
  expect(screen.getByRole("button",{name:"Gerar cortes"})).toBeDisabled();
});
it("saves revision with optimistic version and keeps the old MP4 visible", async () => {
  const updated={...clip,revision:2,document:{...document,zoom:1.5},artifacts:[]}; const fetcher=mockApi(updated); const saved=vi.fn();
  render(<ClipEditor initial={clip} onClose={vi.fn()} onSaved={saved} onJob={vi.fn()}/>);
  fireEvent.change(screen.getByRole("slider", {name: /Zoom/}),{target:{value:"1.5"}}); fireEvent.click(screen.getByRole("button",{name:"Salvar nova revisão"}));
  await waitFor(() => expect(saved).toHaveBeenCalledWith(updated));
  expect(JSON.parse(fetcher.mock.calls.find(([,init]) => init?.method === "PATCH")![1]!.body as string)).toMatchObject({expected_revision:1,zoom:1.5});
  expect(screen.getByRole("link",{name:"Exportar MP4 v1"})).toHaveAttribute("href",`/api/backend/v1/artifacts/${id}/content`);
  expect(screen.getByRole("button",{name:"Renderizar revisão"})).toBeEnabled();
});
it("shows revision conflict without replacing unsaved values", async () => {
  vi.stubGlobal("fetch",vi.fn(async (input: RequestInfo | URL) => String(input).endsWith("/music-assets") ? Response.json([]) : Response.json({error:{code:"REVISION_CONFLICT"}},{status:409})));
  render(<ClipEditor initial={clip} onClose={vi.fn()} onSaved={vi.fn()} onJob={vi.fn()}/>);
  fireEvent.change(screen.getByRole("slider", {name: /Zoom/}),{target:{value:"1.5"}}); fireEvent.click(screen.getByRole("button",{name:"Salvar nova revisão"}));
  await screen.findByText(/outra sessão/); expect(screen.getByRole("slider", {name: /Zoom/})).toHaveValue("1.5");
});
it("enforces renderer safe margins for captions in the editor", () => {
  render(<ClipEditor initial={clip} onClose={vi.fn()} onSaved={vi.fn()} onJob={vi.fn()}/>);
  const horizontal = screen.getByLabelText("Posição horizontal (0.1–0.9)");
  expect(horizontal).toHaveAttribute("min","0.1"); expect(horizontal).toHaveAttribute("max","0.9");
  fireEvent.change(horizontal,{target:{value:"0"}});
  expect(screen.getByRole("button",{name:"Salvar nova revisão"})).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent("A posição deve estar dentro da imagem.");
});
it("counts ASR and analysis states as active jobs recovered from the backend", async () => {
  vi.stubGlobal("fetch",vi.fn(async (input: RequestInfo | URL) => {
    const path=String(input);
    if (path.endsWith("/v1/projects")) return Response.json([project]);
    if (path.endsWith("/jobs")) return Response.json([{id,project_id:id,video_id:id,status:"TRANSCRIBING",stage:"TRANSCRIBING",progress:22,attempts:1,scope:"clips"}]);
    return Response.json([]);
  }));
  render(<Studio/>); await screen.findByText("Transcrevendo");
  expect(screen.getByText("Jobs ativos").closest(".stat-card")).toHaveTextContent("1");
});
it("fetches durable job details after a minimal render acknowledgement", async () => {
  const job={id,project_id:id,video_id:id,status:"PENDING",stage:"PENDING",progress:0,attempts:0,scope:"render"};
  const fetcher=vi.fn(async (input: RequestInfo | URL) => Response.json(String(input).endsWith("/music-assets") ? [] : String(input).includes("/renders?") ? {id,status:"PENDING",scope:"render"} : job));
  vi.stubGlobal("fetch",fetcher); const received=vi.fn();
  render(<ClipEditor initial={clip} onClose={vi.fn()} onSaved={vi.fn()} onJob={received}/>);
  fireEvent.click(screen.getByRole("button",{name:"Renderizar revisão"}));
  await waitFor(() => expect(received).toHaveBeenCalledWith(job));
  expect(fetcher.mock.calls.some(([input]) => input === `/api/backend/v1/jobs/${id}`)).toBe(true);
});
