import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { JobPanel } from "../components/job-panel";
import { UploadPanel } from "../components/upload-panel";
import type { AutoEditWorkflow, Job, Project, Video } from "../lib/types";

const id = "11111111-1111-4111-8111-111111111111";
const project: Project = { id, title: "Projeto fictício", platform: "youtube_shorts", duration_preset: "15_30", style: "podcast", created_at: "2026-01-01T00:00:00Z" };
const video: Video = { id, project_id: id, status: "FAILED", bytes: 1234, duration_us: null, error_code: "MEDIA_TIMEOUT", upload_complete: true };
const workflow: AutoEditWorkflow = { version: "auto-edit-workflow-v1", status: "cancelled", total: 0, completed: 0, failed: 0, active_job_id: null, items: [] };
const job: Job = { id, project_id: id, video_id: id, status: "FAILED", stage: "MEDIA_PREPARATION", progress: 5, attempts: 3, scope: "clips", error: { code: "MEDIA_TIMEOUT", message: "Não foi possível concluir o processamento técnico da mídia." }, auto_edit: workflow };
const props = { project, onUploaded: vi.fn(), onJob: vi.fn() };

it("explains a persisted legacy media timeout and preserves its diagnostic code", () => {
  render(<JobPanel jobs={[job]}/>);
  expect(screen.getByRole("alert")).toHaveTextContent("excedeu o limite de tempo");
  expect(screen.getByRole("alert")).toHaveTextContent("vídeo original foi preservado");
  expect(screen.getByRole("alert")).toHaveTextContent("novo pedido");
  expect(screen.getByRole("alert")).toHaveTextContent("MEDIA_TIMEOUT");
});

it.each([0, 1])("does not claim a worker acknowledgement while a cancelled workflow has %s completed revisions", completed => {
  render(<JobPanel jobs={[{ ...job, auto_edit: { ...workflow, total: completed, completed } }]}/>);
  expect(screen.getByText("As etapas futuras foram interrompidas. As versões já concluídas permanecem disponíveis.")).toBeInTheDocument();
  expect(screen.queryByText(/aguarda confirmação do worker/)).not.toBeInTheDocument();
});

it.each(["MEDIA_TIMEOUT", "JOB_TIMEOUT", "MEDIA_BINARY_UNAVAILABLE"])("allows a new fully validated generation after the recoverable source failure %s", async error_code => {
  const created = { ...job, id: "22222222-2222-4222-8222-222222222222", status: "PENDING", error: null, auto_edit: null };
  const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => Response.json(created));
  vi.stubGlobal("fetch", fetcher);
  render(<UploadPanel {...props} videos={[{ ...video, error_code }]} jobs={[job]}/>);
  const option = screen.getByRole("option", { name: /validação pendente/ });
  expect(option).toBeEnabled();
  expect(option).not.toHaveTextContent("inválido");
  expect(option).toHaveTextContent(error_code === "MEDIA_BINARY_UNAVAILABLE" ? "ferramenta indisponível" : "tempo excedido");
  const generate = screen.getByRole("button", { name: "Gerar cortes" });
  expect(generate).toBeEnabled();
  fireEvent.click(generate);
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string)).toMatchObject({ video_id: id, pipeline: "clips" });
  expect(new Headers(fetcher.mock.calls[0][1]!.headers).get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/i);
});

it.each(["MEDIA_INVALID", "DOWNLOAD_FAILED", null])("keeps a failed source with non-recoverable code %s blocked", error_code => {
  const fetcher = vi.fn(); vi.stubGlobal("fetch", fetcher);
  render(<UploadPanel {...props} videos={[{ ...video, error_code }]}/>);
  expect(screen.getByRole("option", { name: /inválido/ })).toBeDisabled();
  const button = screen.getByRole("button", { name: "Gerar cortes" });
  expect(button).toBeDisabled();
  fireEvent.click(button);
  expect(fetcher).not.toHaveBeenCalled();
});

it("still blocks a recoverable source while its new generation is active", () => {
  render(<UploadPanel {...props} videos={[video]} jobs={[{ ...job, status: "PENDING", auto_edit: null }]}/>);
  expect(screen.getByRole("button", { name: "Gerar cortes" })).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("Aguarde a conclusão");
});

it("keeps a source with an incomplete download blocked even after a recoverable failure", () => {
  render(<UploadPanel {...props} videos={[{ ...video, upload_complete: false }]}/>);
  expect(screen.getByRole("button", { name: "Gerar cortes" })).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("Aguarde a importação");
});

it("uses a new idempotency key after a replacement generation fails instead of reopening the old job", async () => {
  const replacement = { ...job, id: "22222222-2222-4222-8222-222222222222", status: "PENDING", error: null, auto_edit: null };
  const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => Response.json(replacement));
  vi.stubGlobal("fetch", fetcher);
  const { rerender } = render(<UploadPanel {...props} videos={[video]} jobs={[job]}/>);
  const button = screen.getByRole("button", { name: "Gerar cortes" });
  fireEvent.click(button);
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  expect(button).toBeDisabled();
  rerender(<UploadPanel {...props} videos={[video]} jobs={[job, { ...replacement, status: "FAILED" }]}/>);
  await waitFor(() => expect(button).toBeEnabled());
  fireEvent.click(button);
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  const firstKey = new Headers(fetcher.mock.calls[0][1]!.headers).get("Idempotency-Key");
  const secondKey = new Headers(fetcher.mock.calls[1][1]!.headers).get("Idempotency-Key");
  expect(firstKey).not.toBeNull();
  expect(secondKey).not.toBe(firstKey);
});

it.each([
  ["SOURCE_VALIDATION", "Validando vídeo original"],
  ["AUDIO_EXTRACTION", "Extraindo áudio"],
  ["AUDIO_VALIDATION", "Validando áudio"],
  ["PROXY_ENCODING", "Preparando prévia do vídeo"],
  ["PROXY_VALIDATION", "Validando prévia do vídeo"],
])("shows the measured preparation stage %s", (stage, label) => {
  render(<JobPanel jobs={[{ ...job, status: "MEDIA_PROCESSING", error: null, auto_edit: null, stage }]}/>);
  expect(screen.getByText(label)).toBeInTheDocument();
});
