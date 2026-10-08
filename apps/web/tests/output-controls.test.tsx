import {fireEvent, render, screen, waitFor} from "@testing-library/react";
import {expect, it, vi} from "vitest";
import {OutputControls, outputFormats} from "../components/output-controls";
import {UploadPanel} from "../components/upload-panel";
import type {Project, Video} from "../lib/types";

const id="11111111-1111-4111-8111-111111111111";
const project:Project={id,title:"Projeto fictício",platform:"tiktok",duration_preset:"auto",style:"podcast",created_at:"2026-10-07T00:00:00Z"};
const video:Video={id,project_id:id,status:"READY",bytes:100,duration_us:60_000_000,error_code:null,upload_complete:true};

it.each(outputFormats)("sends the requested generation format and preserves the default payload: %s",async format=>{
  const fetcher=vi.fn(async()=>Response.json({id:"job",video_id:id,scope:"clips",status:"PENDING"},{status:202}));
  vi.stubGlobal("fetch",fetcher);
  render(<UploadPanel project={project} videos={[video]} onUploaded={vi.fn()} onJob={vi.fn()}/>);
  fireEvent.change(screen.getByLabelText("Formato de saída"),{target:{value:format}});
  fireEvent.change(screen.getByLabelText("Modo de enquadramento"),{target:{value:"fit_blur"}});
  fireEvent.click(screen.getByRole("button",{name:"Gerar cortes"}));
  await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(1));
  const body=JSON.parse((fetcher.mock.calls[0] as unknown as [string,RequestInit])[1].body as string);
  expect(body.output_format).toBe(format==="9:16" ? undefined : format);
  expect(body.crop_mode).toBe("fit_blur");
});

it("allows manual layout changes and describes the shared-source split",()=>{
  const changed=vi.fn();
  render(<OutputControls format="16:9" mode="split" onFormat={vi.fn()} onMode={changed}/>);
  expect(screen.getByText(/A webcam e a tela precisam estar no mesmo vídeo/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Modo de enquadramento"),{target:{value:"center"}});
  expect(changed).toHaveBeenCalledWith("center");
});
