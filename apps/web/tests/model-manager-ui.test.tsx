import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ModelManagerPanel } from "../components/model-manager";
import type { ModelJob, ModelManagerStatus, ModelRow } from "../lib/types";

const allowed = {allowed: true, reason: null};
const row = (change: Partial<ModelRow>): ModelRow => ({
  id: "openclip-vit-b-32", title: "OpenCLIP ViT-B/32", family: "vision", purpose: "Busca visual semântica.", status: "installed",
  installed: true, size_bytes: 605_143_316, installed_bytes: 605_143_316, missing_bytes: 0, verified: true, damaged_files: [],
  location: "visual", runs_on: "cpu_gpu", vram_gb: 1, ram_gb: 2, fits_vram: true, last_used_at: "2026-10-07T10:00:00+00:00",
  license: "MIT", license_url: "https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K", commercial_use: "allowed", note: null,
  required: false, managed_by: "studio", in_use_by: [],
  actions: {install: {allowed: false, reason: "MODEL_ALREADY_INSTALLED"}, uninstall: allowed, verify: allowed}, ...change});
const wan = row({id: "wan22-ti2v-5b", title: "Wan 2.2 TI2V 5B (imagem → vídeo)", status: "not_installed", installed: false, size_bytes: 19_544_966_705,
  installed_bytes: 0, missing_bytes: 19_544_966_705, verified: false, location: null, runs_on: "comfy", vram_gb: 8, fits_vram: false, last_used_at: null,
  license: "Apache-2.0", license_url: "https://github.com/Wan-Video/Wan2.2",
  actions: {install: allowed, uninstall: {allowed: false, reason: "MODEL_NOT_INSTALLED"}, verify: {allowed: false, reason: "MODEL_NOT_INSTALLED"}}});
const whisper = row({id: "whisper-tiny", title: "Whisper tiny (faster-whisper)", required: true, in_use_by: ["Transcrição"],
  actions: {install: {allowed: false, reason: "MODEL_ALREADY_INSTALLED"}, uninstall: {allowed: false, reason: "MODEL_REQUIRED"}, verify: allowed}});
const status = (models: ModelRow[], change: Partial<ModelManagerStatus> = {}): ModelManagerStatus => ({
  version: "model-manager-v1", manager: {online: true, observed_at: "2026-10-07T10:00:00+00:00", free_bytes: 30 * 1024 ** 3, total_bytes: 200 * 1024 ** 3, writable: true},
  hardware: {vram_total_bytes: 6 * 1024 ** 3}, models,
  cache: [{id: "gpu", title: "Kernels CUDA/Triton do worker GPU", note: "Recriados no próximo uso da GPU.", bytes: 4096, files: 3},
    {id: "staging", title: "Downloads interrompidos", note: "Sobras.", bytes: 0, files: 0}], job: null, ...change});
const job = (change: Partial<ModelJob>): ModelJob => ({id: "44444444-4444-4444-8444-444444444444", action: "install", model_id: "wan22-ti2v-5b",
  status: "QUEUED", bytes_done: 0, bytes_total: 0, error_code: null, result: null, created_at: "2026-10-07T10:00:00+00:00", ...change});
afterEach(() => {vi.unstubAllGlobals(); vi.useRealTimers();});

function routes(handlers: Record<string, (init?: RequestInit) => unknown>) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace("/api/backend", "");
    const handler = handlers[`${init?.method ?? "GET"} ${path}`];
    if (!handler) return Response.json({error: {code: "UNEXPECTED"}}, {status: 500});
    const value = handler(init);
    return value instanceof Response ? value : Response.json(value, {status: init?.method === "POST" ? 202 : 200});
  });
}

it("lists status, size, VRAM, installation and last use, and explains blocked actions", async () => {
  vi.stubGlobal("fetch", routes({"GET /v1/models": () => status([row({}), wan, whisper])}));
  render(<ModelManagerPanel onClose={vi.fn()}/>);
  const table = await screen.findByRole("table");
  expect(table).toHaveTextContent("OpenCLIP ViT-B/32");
  expect(table).toHaveTextContent("Instalado");
  expect(table).toHaveTextContent("8 GB · acima da sua GPU");
  expect(table).toHaveTextContent("Nunca");
  expect(table).toHaveTextContent("SHA-256 conferido");
  expect(screen.getByText("Necessário para a transcrição.")).toBeInTheDocument();
  expect(screen.queryByRole("button", {name: "Desinstalar Whisper tiny (faster-whisper)"})).toBeNull();
  expect(screen.getByRole("button", {name: "Instalar Wan 2.2 TI2V 5B (imagem → vídeo)"})).toBeEnabled();
});

it("installs only after the licence is confirmed and follows the job to the end", async () => {
  let polls = 0;
  const fetcher = routes({
    "GET /v1/models": () => status([wan]),
    "POST /v1/models/wan22-ti2v-5b/install": () => job({}),
    "GET /v1/models/jobs/44444444-4444-4444-8444-444444444444": () => ++polls < 2
      ? job({status: "RUNNING", bytes_done: 50, bytes_total: 100}) : job({status: "COMPLETED", bytes_done: 100, bytes_total: 100}),
  });
  vi.stubGlobal("fetch", fetcher);
  render(<ModelManagerPanel onClose={vi.fn()}/>);
  fireEvent.click(await screen.findByRole("button", {name: "Instalar Wan 2.2 TI2V 5B (imagem → vídeo)"}));
  const confirm = screen.getByRole("button", {name: "Confirmar instalação"});
  expect(confirm).toBeDisabled();
  expect(screen.getByRole("link", {name: "Apache-2.0"})).toHaveAttribute("href", wan.license_url);
  fireEvent.click(screen.getByRole("checkbox", {name: /autorizo o download/}));
  fireEvent.click(confirm);
  await waitFor(() => expect(screen.getByRole("progressbar", {name: "Progresso da tarefa de modelos"})).toBeInTheDocument());
  const [, init] = fetcher.mock.calls.find(([url]) => String(url).endsWith("/install"))!;
  expect(JSON.parse(init!.body as string)).toEqual({license_acknowledged: true, confirmed: true});
  expect(await screen.findByText("Wan 2.2 TI2V 5B (imagem → vídeo) instalado e conferido.", {}, {timeout: 4000})).toBeInTheDocument();
});

it("uninstalls only with the previewed token and the typed model id", async () => {
  const fetcher = routes({
    "GET /v1/models": () => status([row({})]),
    "POST /v1/models/openclip-vit-b-32/uninstall-preview": () => Response.json({model_id: "openclip-vit-b-32", files: [{path: "visual/openclip.safetensors", bytes: 605_143_316}],
      file_count: 1, bytes: 605_143_316, freed_bytes: 0, kept: [], token: "a".repeat(64)}),
    "POST /v1/models/openclip-vit-b-32/uninstall": () => job({action: "uninstall", model_id: "openclip-vit-b-32"}),
  });
  vi.stubGlobal("fetch", fetcher);
  render(<ModelManagerPanel onClose={vi.fn()}/>);
  fireEvent.click(await screen.findByRole("button", {name: "Desinstalar OpenCLIP ViT-B/32"}));
  expect(await screen.findByText(/ligação física/)).toBeInTheDocument();
  const remove = screen.getByRole("button", {name: "Desinstalar"});
  expect(remove).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/para confirmar/), {target: {value: "openclip"}});
  expect(remove).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/para confirmar/), {target: {value: "openclip-vit-b-32"}});
  fireEvent.click(remove);
  await waitFor(() => expect(fetcher.mock.calls.some(([url]) => String(url).endsWith("/uninstall"))).toBe(true));
  const [, init] = fetcher.mock.calls.find(([url]) => String(url).endsWith("/uninstall"))!;
  expect(JSON.parse(init!.body as string)).toEqual({token: "a".repeat(64), confirm_model_id: "openclip-vit-b-32"});
});

it("cleans only the cache areas that were selected and confirmed", async () => {
  const fetcher = routes({"GET /v1/models": () => status([row({})]), "POST /v1/models/cache-cleanup": () => job({action: "clean_cache", model_id: null})});
  vi.stubGlobal("fetch", fetcher);
  render(<ModelManagerPanel onClose={vi.fn()}/>);
  fireEvent.click(await screen.findByText("Limpar cache de modelos"));
  expect(screen.getByRole("checkbox", {name: /Downloads interrompidos/})).toBeDisabled();
  const clean = screen.getByRole("button", {name: "Limpar cache"});
  fireEvent.click(screen.getByRole("checkbox", {name: /Kernels CUDA/}));
  expect(clean).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", {name: /Confirmo a limpeza/}));
  fireEvent.click(clean);
  await waitFor(() => expect(fetcher.mock.calls.some(([url]) => String(url).endsWith("/cache-cleanup"))).toBe(true));
  const [, init] = fetcher.mock.calls.find(([url]) => String(url).endsWith("/cache-cleanup"))!;
  expect(JSON.parse(init!.body as string)).toEqual({areas: ["gpu"], confirmed: true});
});

it("says when the manager is offline and offers no action", async () => {
  vi.stubGlobal("fetch", routes({"GET /v1/models": () => status([{...wan, status: "unknown",
    actions: {install: {allowed: false, reason: "MODEL_MANAGER_OFFLINE"}, uninstall: {allowed: false, reason: "MODEL_MANAGER_OFFLINE"}, verify: {allowed: false, reason: "MODEL_MANAGER_OFFLINE"}}}],
  {manager: {online: false, observed_at: null, free_bytes: null, total_bytes: null, writable: null}})}));
  render(<ModelManagerPanel onClose={vi.fn()}/>);
  expect(await screen.findByText(/gerenciador de modelos está desligado/)).toBeInTheDocument();
  expect(screen.queryByRole("button", {name: /^Instalar /})).toBeNull();
});
