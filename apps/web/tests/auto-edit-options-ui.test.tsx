import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { UploadPanel } from "../components/upload-panel";
import type { AIOptions, AutoEditWorkflow, Job, Project, Video } from "../lib/types";

const id = "22222222-2222-4222-8222-222222222222";
const project: Project = {id, title: "Projeto fictício", platform: "youtube_shorts", duration_preset: "15_30", style: "podcast", created_at: "2026-01-01T00:00:00Z"};
const video: Video = {id, project_id: id, status: "READY", bytes: 1000, duration_us: 30_000_000, error_code: null};
const pending: Job = {id, project_id: id, video_id: id, status: "PENDING", stage: "INGEST", progress: 0, scope: "clips", attempts: 0};
const defaults: AIOptions = {category: null, intensity: "professional", captions: true, caption_emphasis: true, zoom: true, remove_pauses: false, transitions: false, sound_effects: false};
const optionalControls = [
  {label: "Presets criativos suaves", field: "creative_presets"},
  {label: "Imagens e B-roll próprios", field: "local_visual_assets"},
  {label: "Normalizar áudio com medição", field: "normalize_audio"},
  {label: "Reduzir ruído com amostra segura", field: "reduce_noise"},
  {label: "Música própria automática", field: "auto_music"},
];
const labels = ["Legendas na revisão automática", "Destaque de palavras", "Zoom discreto", "Remover pausas elegíveis", "Transições discretas", "Efeitos sonoros locais", ...optionalControls.map(control => control.label)];
const props = {project, videos: [video], onUploaded: vi.fn(), onJob: vi.fn()};
function enable() { fireEvent.click(screen.getByRole("checkbox", {name: "Editar os cortes automaticamente após a geração."})); }
function generate() { fireEvent.click(screen.getByRole("button", {name: "Gerar e editar automaticamente"})); }
function responseMock() {
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => Response.json(pending));
  vi.stubGlobal("fetch", fetcher); return fetcher;
}

it("keeps category and effect controls hidden until automatic editing is selected", async () => {
  const fetcher = responseMock(); render(<UploadPanel {...props}/>);
  expect(screen.queryByLabelText("Categoria da edição automática")).toBeNull();
  labels.forEach(label => expect(screen.queryByRole("checkbox", {name: label})).toBeNull());
  enable(); fireEvent.change(screen.getByLabelText("Categoria da edição automática"), {target: {value: "gameplay"}});
  fireEvent.click(screen.getByRole("checkbox", {name: "Efeitos sonoros locais"}));
  enable(); fireEvent.click(screen.getByRole("button", {name: "Gerar cortes"}));
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string)).not.toHaveProperty("auto_edit_options");
});

it("preserves the existing auto-edit defaults, with automatic category and sound opt-in", async () => {
  const fetcher = responseMock(); render(<UploadPanel {...props}/>); enable();
  expect(screen.getByLabelText("Categoria da edição automática")).toHaveValue("");
  expect(screen.getByLabelText("Modo da edição automática")).toHaveValue("professional");
  expect(screen.getByRole("checkbox", {name: "Efeitos sonoros locais"})).not.toBeChecked();
  optionalControls.forEach(({label}) => expect(screen.getByRole("checkbox", {name: label})).not.toBeChecked());
  generate(); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string).auto_edit_options).toEqual(defaults);
});

it("sends a manual category, intensity and chosen effects as options, without an asset upload", async () => {
  const fetcher = responseMock(); render(<UploadPanel {...props}/>); enable();
  fireEvent.change(screen.getByLabelText("Categoria da edição automática"), {target: {value: "gameplay"}});
  fireEvent.change(screen.getByLabelText("Modo da edição automática"), {target: {value: "high_energy"}});
  fireEvent.click(screen.getByRole("checkbox", {name: "Destaque de palavras"}));
  fireEvent.click(screen.getByRole("checkbox", {name: "Zoom discreto"}));
  fireEvent.click(screen.getByRole("checkbox", {name: "Remover pausas elegíveis"}));
  fireEvent.click(screen.getByRole("checkbox", {name: "Transições discretas"}));
  fireEvent.click(screen.getByRole("checkbox", {name: "Efeitos sonoros locais"}));
  generate(); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  expect(String(fetcher.mock.calls[0][0])).toBe(`/api/backend/v1/projects/${id}/processing-jobs`);
  const body = JSON.parse(fetcher.mock.calls[0][1]!.body as string);
  expect(body.auto_edit_options).toEqual({category: "gameplay", intensity: "high_energy", captions: true, caption_emphasis: false, zoom: false, remove_pauses: true, transitions: true, sound_effects: true});
  expect(body).not.toHaveProperty("sound_asset_ids");
  expect(body).not.toHaveProperty("visual_assets");
});

it("returns from a manual category to detection and keeps word emphasis unavailable without captions", async () => {
  const fetcher = responseMock(); render(<UploadPanel {...props}/>); enable();
  fireEvent.change(screen.getByLabelText("Categoria da edição automática"), {target: {value: "tutorial"}});
  fireEvent.change(screen.getByLabelText("Categoria da edição automática"), {target: {value: ""}});
  fireEvent.click(screen.getByRole("checkbox", {name: "Legendas na revisão automática"}));
  expect(screen.getByRole("checkbox", {name: "Destaque de palavras"})).toBeDisabled();
  generate(); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string).auto_edit_options).toMatchObject({category: null, captions: false});
});

it("freezes all automatic-edit controls while the generation request is being submitted", async () => {
  let finish!: (value: Response) => void;
  const fetcher = vi.fn((_url: RequestInfo | URL, _init?: RequestInit) => new Promise<Response>(resolve => {finish = resolve;}));
  vi.stubGlobal("fetch", fetcher); render(<UploadPanel {...props}/>); enable(); generate();
  expect(screen.getByLabelText("Categoria da edição automática")).toBeDisabled();
  expect(screen.getByLabelText("Modo da edição automática")).toBeDisabled();
  labels.forEach(label => expect(screen.getByRole("checkbox", {name: label})).toBeDisabled());
  finish(Response.json(pending));
  await waitFor(() => expect(props.onJob).toHaveBeenCalled());
});

it("keeps options frozen while child edits are active and releases them after cancellation", () => {
  const workflow: AutoEditWorkflow = {version: "auto-edit-workflow-v1", status: "editing", total: 1, completed: 0, failed: 0, active_job_id: id, items: []};
  const {rerender} = render(<UploadPanel {...props}/>); enable();
  rerender(<UploadPanel {...props} jobs={[{...pending, status: "COMPLETED", auto_edit: workflow}]}/>);
  expect(screen.getByLabelText("Categoria da edição automática")).toBeDisabled();
  labels.forEach(label => expect(screen.getByRole("checkbox", {name: label})).toBeDisabled());
  rerender(<UploadPanel {...props} jobs={[{...pending, status: "COMPLETED", auto_edit: {...workflow, status: "cancelled", active_job_id: null}}]}/>);
  expect(screen.getByLabelText("Categoria da edição automática")).toBeEnabled();
  labels.forEach(label => expect(screen.getByRole("checkbox", {name: label})).toBeEnabled());
});

it.each([
  {label: "Categoria da edição automática", field: "category", value: "educational"},
  {label: "Modo da edição automática", field: "intensity", value: "dynamic"},
  {label: "Legendas na revisão automática", field: "captions", value: false},
  {label: "Destaque de palavras", field: "caption_emphasis", value: false},
  {label: "Zoom discreto", field: "zoom", value: false},
  {label: "Remover pausas elegíveis", field: "remove_pauses", value: true},
  {label: "Transições discretas", field: "transitions", value: true},
  {label: "Efeitos sonoros locais", field: "sound_effects", value: true},
  ...optionalControls.map(control => ({...control, value: true})),
])("uses a new idempotency key when $label changes after a failed submission", async ({label, field, value}) => {
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => Response.json({error: {code: "API_UNAVAILABLE"}}, {status: 502}));
  vi.stubGlobal("fetch", fetcher); render(<UploadPanel {...props}/>); enable(); generate();
  await screen.findByRole("alert");
  const firstKey = new Headers(fetcher.mock.calls[0][1]?.headers).get("Idempotency-Key");
  const control = screen.getByLabelText(label);
  if (typeof value === "boolean") fireEvent.click(control); else fireEvent.change(control, {target: {value}});
  generate(); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  expect(new Headers(fetcher.mock.calls[1][1]?.headers).get("Idempotency-Key")).not.toBe(firstKey);
  expect(JSON.parse(fetcher.mock.calls[1][1]!.body as string).auto_edit_options[field]).toEqual(value);
});

it.each(optionalControls)("sends $label only when explicitly selected", async ({label, field}) => {
  const fetcher = responseMock(); render(<UploadPanel {...props}/>); enable();
  fireEvent.click(screen.getByRole("checkbox", {name: label})); generate();
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string).auto_edit_options).toEqual({...defaults, [field]: true});
});

it("reuses the same idempotency key when retrying the unchanged options", async () => {
  const fetcher = vi.fn(async (_url: RequestInfo | URL, _init?: RequestInit) => Response.json({error: {code: "API_UNAVAILABLE"}}, {status: 502}));
  vi.stubGlobal("fetch", fetcher); render(<UploadPanel {...props}/>); enable(); generate();
  await screen.findByRole("alert"); generate(); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  expect(new Headers(fetcher.mock.calls[1][1]?.headers).get("Idempotency-Key")).toBe(new Headers(fetcher.mock.calls[0][1]?.headers).get("Idempotency-Key"));
  expect(fetcher.mock.calls[1][1]!.body).toBe(fetcher.mock.calls[0][1]!.body);
});
