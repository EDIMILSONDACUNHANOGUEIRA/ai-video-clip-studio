import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useContext } from "react";
import { EditingModeContext, EditingModeSelector, useEditingModes } from "../components/editing-mode";
import { JobPanel } from "../components/job-panel";
import { Login } from "../components/login";
import { ServicesButton } from "../components/services-panel";
import type { Job, ServicesSummary } from "../lib/types";

afterEach(() => vi.unstubAllGlobals());
beforeEach(() => {try {window.localStorage.clear();} catch {/* storage may be unavailable */}});

function routes(handlers: Record<string, (init?: RequestInit) => unknown>) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace("/api/backend", "");
    const handler = handlers[`${init?.method ?? "GET"} ${path}`];
    if (!handler) return Response.json({error: {code: "UNEXPECTED"}}, {status: 500});
    const value = handler(init);
    return value instanceof Response ? value : Response.json(value);
  });
}

it("logs in with email and password in cloud mode and never shows the operator token", async () => {
  const fetcher = routes({
    "GET /v1/auth/config": () => ({deployment_mode: "cloud", login: "password", registration: true}),
    "POST /v1/auth/login": () => ({authenticated: true, expires_in: 3600}),
  });
  vi.stubGlobal("fetch", fetcher);
  const entered = vi.fn(async () => {});
  render(<Login onEntered={entered}/>);
  const email = await screen.findByLabelText("E-mail");
  expect(screen.queryByLabelText("Token local")).toBeNull();
  fireEvent.change(email, {target: {value: "ana@exemplo.com"}});
  fireEvent.change(screen.getByLabelText("Senha"), {target: {value: "uma senha longa e única"}});
  fireEvent.click(screen.getByRole("button", {name: "Entrar"}));
  await waitFor(() => expect(entered).toHaveBeenCalledTimes(1));
  const [, init] = fetcher.mock.calls.find(([url]) => String(url).endsWith("/v1/auth/login"))!;
  expect(JSON.parse(init!.body as string)).toEqual({email: "ana@exemplo.com", password: "uma senha longa e única"});
  expect(screen.getByLabelText("Senha")).toHaveValue("");
  fireEvent.click(screen.getByRole("button", {name: "Criar uma conta"}));
  expect(screen.getByRole("heading", {name: "Crie sua conta"})).toBeInTheDocument();
});

it("keeps the local token login when the configuration says local or cannot be read", async () => {
  vi.stubGlobal("fetch", routes({"GET /v1/auth/config": () => ({deployment_mode: "local", login: "token", registration: false})}));
  const {unmount} = render(<Login onEntered={vi.fn()}/>);
  expect(await screen.findByLabelText("Token local")).toBeInTheDocument();
  unmount();
  vi.stubGlobal("fetch", vi.fn(async () => {throw new TypeError("offline");}));
  render(<Login onEntered={vi.fn()}/>);
  expect(await screen.findByLabelText("Token local")).toBeInTheDocument();
});

const summary: ServicesSummary = {version: "services-v1", deployment_mode: "local", overall: "degraded", services: [
  {id: "api", label: "API", required: true, status: "ok", reason: null},
  {id: "gpu", label: "Worker GPU", required: false, status: "disabled", reason: "GPU_DISABLED"},
  {id: "comfy", label: "IA generativa (ComfyUI)", required: false, status: "down", reason: "COMFY_OFFLINE"},
]};

it("shows each service with its state and the fallback when one is off", async () => {
  vi.stubGlobal("fetch", routes({"GET /v1/system/services": () => summary}));
  render(<ServicesButton/>);
  const button = await screen.findByRole("button", {name: "Serviços: Algum serviço opcional está fora"});
  fireEvent.click(button);
  const list = await screen.findByRole("list", {name: "Serviços do Studio"});
  expect(list).toHaveTextContent("API");
  expect(list).toHaveTextContent("Desligado; tudo roda na CPU.");
  expect(list).toHaveTextContent("Fora do ar; use o B-roll tradicional.");
});

const running: Job = {id: "55555555-5555-4555-8555-555555555555", project_id: "p", video_id: "v", status: "TRANSCRIBING", stage: "TRANSCRIPTION",
  progress: 40, scope: "clips", attempts: 1};

it("cancels an active job and says the source is kept", async () => {
  const fetcher = routes({[`POST /v1/jobs/${running.id}/cancel`]: () => ({...running, cancel_requested: true})});
  vi.stubGlobal("fetch", fetcher);
  render(<JobPanel jobs={[running, {...running, id: "66666666-6666-4666-8666-666666666666", status: "COMPLETED", progress: 100}]}/>);
  const buttons = screen.getAllByRole("button", {name: "Cancelar processamento"});
  expect(buttons).toHaveLength(1);
  fireEvent.click(buttons[0]);
  expect(await screen.findByText(/Cancelamento solicitado/)).toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledWith(`/api/backend/v1/jobs/${running.id}/cancel`, expect.objectContaining({method: "POST"}));
});

function ModeHarness() {
  const modes = useEditingModes();
  return <EditingModeContext.Provider value={modes.mode}><EditingModeSelector options={modes.options} mode={modes.mode} onChange={modes.choose}/><Probe/></EditingModeContext.Provider>;
}
function Probe() {
  return <output aria-label="modo atual">{useContext(EditingModeContext)}</output>;
}

it("disables unavailable editing modes, explains why and picks the richest available", async () => {
  vi.stubGlobal("fetch", routes({
    "GET /v1/system/hardware": () => ({features: [{id: "segmentation", status: "available"}]}),
    "GET /v1/system/generative": () => ({version: "generative-system-v1", enabled: false, online: false, providers: [], fallback: "traditional_broll"}),
  }));
  render(<ModeHarness/>);
  await waitFor(() => expect(screen.getByRole("radio", {name: /Generativo/})).toBeDisabled());
  expect(screen.getByText("A geração com IA está desligada nesta instalação.")).toBeInTheDocument();
  expect(screen.getByLabelText("modo atual")).toHaveTextContent("pro");
  fireEvent.click(screen.getByRole("radio", {name: /Normal/}));
  expect(screen.getByLabelText("modo atual")).toHaveTextContent("normal");
});

it("never hides anything when availability cannot be read", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({error: {code: "API_UNAVAILABLE"}}, {status: 502})));
  render(<ModeHarness/>);
  await new Promise(resolve => setTimeout(resolve, 20));
  expect(screen.getByLabelText("modo atual")).toHaveTextContent("generative");
  expect(screen.getByRole("radio", {name: /Pro/})).toBeEnabled();
});
