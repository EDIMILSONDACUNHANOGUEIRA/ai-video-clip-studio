import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { UploadPanel } from "../components/upload-panel";
import { JobPanel } from "../components/job-panel";
import { DirectorRuntimePanel } from "../components/director-runtime";
import { isJobActive } from "../lib/jobs";
import type { AutoEditWorkflow, DirectorRuntime, Job, Project, Video } from "../lib/types";

const id="11111111-1111-4111-8111-111111111111";
const project:Project={id,title:"Projeto sintético",platform:"youtube_shorts",duration_preset:"15_30",style:"podcast",created_at:"2026-01-01T00:00:00Z"};
const video:Video={id,project_id:id,status:"READY",bytes:1234,duration_us:30_000_000,error_code:null};
const workflow:AutoEditWorkflow={version:"auto-edit-workflow-v1",status:"editing",total:2,completed:1,failed:0,active_job_id:id,items:[]};
const job:Job={id,project_id:id,video_id:id,status:"COMPLETED",stage:"COMPLETED",progress:100,scope:"clips",attempts:1,auto_edit:workflow};
const runtime:DirectorRuntime={version:"director-runtime-v1",editor_enabled:true,verification_scope:"configuration_and_completed_worker_evidence",director:{provider:"ollama",model:"synthetic-model",configuration_status:"configured",inference_enabled:true,service_status:"not_checked",service_check_scope:"worker",fallback_mode:"deterministic_rules"},last_observation_status:"none",last_completed_edit:null};

it("leaves the existing generation payload unchanged until automatic editing is selected",async()=>{
  const fetcher=vi.fn(async(_url:RequestInfo|URL,_init?:RequestInit)=>Response.json({...job,status:"PENDING",auto_edit:null}));vi.stubGlobal("fetch",fetcher);
  render(<UploadPanel project={project} videos={[video]} onUploaded={vi.fn()} onJob={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button",{name:"Gerar cortes"}));
  await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(1));
  const body=JSON.parse(fetcher.mock.calls[0][1]!.body as string);
  expect(body).not.toHaveProperty("auto_edit_options");
});

it("creates a professional auto workflow without enabling sounds or external resources",async()=>{
  const fetcher=vi.fn(async(_url:RequestInfo|URL,_init?:RequestInit)=>Response.json({...job,status:"PENDING"}));vi.stubGlobal("fetch",fetcher);
  render(<UploadPanel project={project} videos={[video]} onUploaded={vi.fn()} onJob={vi.fn()}/>);
  fireEvent.click(screen.getByRole("checkbox",{name:"Editar os cortes automaticamente após a geração."}));
  fireEvent.change(screen.getByLabelText("Modo da edição automática"),{target:{value:"natural"}});
  fireEvent.click(screen.getByRole("button",{name:"Gerar e editar automaticamente"}));
  await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(1));
  const body=JSON.parse(fetcher.mock.calls[0][1]!.body as string);
  expect(body.auto_edit_options).toMatchObject({intensity:"natural",sound_effects:false,remove_pauses:false,transitions:false});
  expect(body.max_clips).toBe(3);
});

it("keeps a completed generation blocked while child edits are active and releases it afterward",()=>{
  const props={project,videos:[video],onUploaded:vi.fn(),onJob:vi.fn()};
  const {rerender}=render(<UploadPanel {...props} jobs={[job]}/>);
  expect(screen.getByRole("button",{name:"Gerar cortes"})).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("Aguarde as revisões automáticas");
  expect(isJobActive(job)).toBe(true);
  rerender(<UploadPanel {...props} jobs={[{...job,auto_edit:{...workflow,status:"partial",failed:1}}]}/>);
  expect(screen.getByRole("button",{name:"Gerar cortes"})).toBeEnabled();
});

it("shows generation completion separately from edit progress and cancels only the auto workflow",async()=>{
  const cancelled={...workflow,status:"cancelled" as const,active_job_id:null};
  const onCancelled=vi.fn();const fetcher=vi.fn(async(_url:RequestInfo|URL,_init?:RequestInit)=>Response.json({auto_edit:cancelled,requested:true,requires_worker_ack:true}));vi.stubGlobal("fetch",fetcher);
  render(<JobPanel jobs={[job]} onAutoEditCancelled={onCancelled}/>);
  expect(screen.getAllByText("Concluído")).toHaveLength(2);
  expect(screen.getByRole("status")).toHaveTextContent("1/2 revisões concluídas");
  fireEvent.click(screen.getByRole("button",{name:"Cancelar edição automática"}));
  await waitFor(()=>expect(onCancelled).toHaveBeenCalledWith(id,cancelled));
  expect(String(fetcher.mock.calls[0][0])).toBe(`/api/backend/v1/jobs/${id}/auto-edit/cancel`);
  expect(fetcher.mock.calls[0][1]!.method).toBe("POST");
});

it("keeps a partial edit result visible with original versions preserved",()=>{
  render(<JobPanel jobs={[{...job,auto_edit:{...workflow,status:"partial",failed:1}}]}/>);
  expect(screen.getByRole("status")).toHaveTextContent("falhas em alguns cortes");
  expect(screen.getByText(/mantiveram a versão anterior/)).toBeInTheDocument();
  expect(screen.queryByRole("button",{name:"Cancelar edição automática"})).toBeNull();
});

it("does not describe a configured model as installed or responsive before worker evidence",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>Response.json(runtime)));
  render(<DirectorRuntimePanel evidenceKey="fixture"/>);
  await screen.findByText("Ollama configurado · confirmação ao editar");
  expect(screen.queryByText(/Ollama respondeu/)).toBeNull();
  expect(screen.getByText(/disponibilidade do modelo é confirmada pelo worker/)).toBeInTheDocument();
});

it.each(["applied","fallback"] as const)("presents the last completed worker evidence honestly: %s",async llm_status=>{
  vi.stubGlobal("fetch",vi.fn(async()=>Response.json({...runtime,last_observation_status:"available",last_completed_edit:{observed_at:"2026-01-01T00:00:00Z",source:"last_completed_edit",provider:"ollama",model:"synthetic-model",llm_status,visual_mode:"text_features",warnings:[]}})));
  render(<DirectorRuntimePanel evidenceKey="fixture"/>);
  const evidence=await screen.findByText(/Última edição registrada/);
  expect(evidence).toHaveTextContent(llm_status==="applied" ? "Ollama respondeu" : "foram usadas regras locais");
  expect(evidence).toHaveTextContent("características medidas");
});

it("handles runtime unavailability without preventing local editing",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>Response.json({error:{code:"API_UNAVAILABLE"}},{status:502})));
  render(<DirectorRuntimePanel evidenceKey="fixture"/>);
  await screen.findByText("Não foi possível consultar a configuração da IA.");
  expect(screen.getByRole("button",{name:"Atualizar IA"})).toBeEnabled();
});
