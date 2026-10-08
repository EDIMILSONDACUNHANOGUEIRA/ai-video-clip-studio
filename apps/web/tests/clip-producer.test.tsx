import {fireEvent, render, screen, waitFor} from "@testing-library/react";
import {expect, it, vi} from "vitest";
import {UploadPanel} from "../components/upload-panel";
import {JobPanel} from "../components/job-panel";
import type {Job, Project, Video} from "../lib/types";

const id = "11111111-1111-4111-8111-111111111111";
const project:Project = {id, title:"Projeto fictício", platform:"tiktok", duration_preset:"auto", style:"podcast", created_at:"2026-10-07T00:00:00Z"};
const video:Video = {id, project_id:id, status:"READY", bytes:100, duration_us:60_000_000, error_code:null, upload_complete:true};

it.each([false,true])("requests the clip producer only when selected: %s", async enabled => {
  const fetcher = vi.fn(async () => Response.json({id:"job", video_id:id, scope:"clips", status:"PENDING"}, {status:202}));
  vi.stubGlobal("fetch", fetcher);
  render(<UploadPanel project={project} videos={[video]} onUploaded={vi.fn()} onJob={vi.fn()}/>);
  if(enabled) fireEvent.click(screen.getByRole("checkbox",{name:"Selecionar cortes por tópicos com o Ollama local."}));
  fireEvent.click(screen.getByRole("button", {name:"Gerar cortes"}));
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  const body = JSON.parse((fetcher.mock.calls[0] as unknown as [string,RequestInit])[1].body as string);
  expect(body.clip_producer).toBe(enabled ? true : undefined);
  expect(body.pipeline).toBe("clips");
});

it("explains a fallback without presenting it as an AI selection", () => {
  const job:Job = {id, project_id:id, video_id:id, scope:"clips", status:"COMPLETED",
    stage:"COMPLETED", progress:100, attempts:1, producer:{status:"FALLBACK", code:"LLM_TIMEOUT"}};
  render(<JobPanel jobs={[job]}/>);
  expect(screen.getByText("Concluído com a seleção por regras · IA indisponível nesta tentativa")).toBeInTheDocument();
});
