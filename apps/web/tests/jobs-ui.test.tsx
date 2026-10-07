import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { JobPanel } from "../components/job-panel";
import { UploadPanel } from "../components/upload-panel";
import { Studio } from "../components/studio";
import type { Job, Project, Video } from "../lib/types";

const id = "11111111-1111-4111-8111-111111111111";
const other = "22222222-2222-4222-8222-222222222222";
const project: Project = { id, title: "Projeto fictício", platform: "youtube_shorts", duration_preset: "15_30", style: "podcast", created_at: "2026-01-01T00:00:00Z" };
const video: Video = { id, project_id: id, status: "READY", bytes: 1234, duration_us: 30_000_000, error_code: null };
const job: Job = { id, project_id: id, video_id: id, status: "PENDING", stage: "MEDIA_PROCESSING", progress: 0, attempts: 0, scope: "clips" };
const props = { project, videos: [video], onUploaded: vi.fn(), onJob: vi.fn() };

it.each(["PENDING", "TRANSCRIBING", "RENDERING"])("blocks another generation for the selected video while %s", status => {
  const fetcher = vi.fn(); vi.stubGlobal("fetch", fetcher);
  render(<UploadPanel {...props} jobs={[{ ...job, status }]}/>);
  const button = screen.getByRole("button", { name: "Gerar cortes" });
  expect(button).toBeDisabled(); fireEvent.click(button);
  expect(fetcher).not.toHaveBeenCalled();
  expect(screen.getByRole("status")).toHaveTextContent("Aguarde a conclusão");
});

it.each(["COMPLETED", "FAILED"])("allows another generation after the previous job is %s", status => {
  render(<UploadPanel {...props} jobs={[{ ...job, status }]}/>);
  expect(screen.getByRole("button", { name: "Gerar cortes" })).toBeEnabled();
});

it.each([{ ...job, video_id: other }, { ...job, scope: "render" }])("does not block generation for an unrelated task %j", active => {
  render(<UploadPanel {...props} jobs={[active]}/>);
  expect(screen.getByRole("button", { name: "Gerar cortes" })).toBeEnabled();
});

it("keeps an accepted job blocked across a stale poll and releases it on completion", async () => {
  const fetcher = vi.fn(async () => Response.json(job)); vi.stubGlobal("fetch", fetcher);
  const onJob = vi.fn();
  const { rerender } = render(<UploadPanel {...props} jobs={[]} onJob={onJob}/>);
  fireEvent.click(screen.getByRole("button", { name: "Gerar cortes" }));
  await waitFor(() => expect(onJob).toHaveBeenCalledWith(job));
  rerender(<UploadPanel {...props} jobs={[]} onJob={onJob}/>);
  const button = screen.getByRole("button", { name: "Gerar cortes" });
  expect(button).toBeDisabled(); fireEvent.click(button); expect(fetcher).toHaveBeenCalledTimes(1);
  rerender(<UploadPanel {...props} jobs={[{ ...job, status: "COMPLETED" }]} onJob={onJob}/>);
  await waitFor(() => expect(button).toBeEnabled());
});

it("shows an interrupted queued job as an automatic retry rather than a terminal failure", () => {
  render(<JobPanel jobs={[{ ...job, stage: "RENDERING", progress: 69, attempts: 1, error: { code: "LEASE_EXPIRED", message: "Falha técnica fictícia." } }]}/>);
  expect(screen.getByText("Na fila para retomar")).toBeInTheDocument();
  expect(screen.getByText(/último progresso registrado/)).toBeInTheDocument();
  expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "69");
  expect(screen.getByRole("status")).toHaveTextContent("será tentado novamente");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.queryByText("LEASE_EXPIRED")).not.toBeInTheDocument();
});

it("preserves a terminal failure and its diagnostic code", () => {
  render(<JobPanel jobs={[{ ...job, status: "FAILED", error: { code: "ATTEMPTS_EXHAUSTED", message: "Falha técnica fictícia." } }]}/>);
  expect(screen.getByText("Falhou")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("ATTEMPTS_EXHAUSTED");
  expect(screen.queryByText(/será tentado novamente/)).not.toBeInTheDocument();
});

it("restores the generation guard from the workspace jobs after page load", async () => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.endsWith("/v1/projects")) return Response.json([project]);
    if (path.endsWith("/videos")) return Response.json([video]);
    if (path.endsWith("/jobs")) return Response.json([job]);
    return Response.json([]);
  }));
  render(<Studio/>);
  await screen.findByText("Este vídeo já tem uma geração de cortes na fila ou em andamento. Aguarde a conclusão para gerar novamente.");
  expect(screen.getByRole("button", { name: "Gerar cortes" })).toBeDisabled();
});
