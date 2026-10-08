import {fireEvent,render,screen,waitFor} from "@testing-library/react";
import {it,expect,vi} from "vitest";
import {CategoryPackagePicker} from "../components/category-package-picker";
import {UploadPanel} from "../components/upload-panel";
import {defaultAIOptions} from "../lib/ai-editing";

const pkg={category:"gameplay",label:"Gameplay",description:"Cena e tela do mesmo vídeo",options:{...defaultAIOptions,category:"gameplay",intensity:"dynamic",auto_music:true},settings:{caption_style:"Neon",font_family:"Poppins",output_format:"9:16",crop_mode:"split",duration_preset:"15_30",font_size:64,max_words:4}};
it("loads the package catalog only when opened",async()=>{
  const fetcher=vi.fn(async()=>Response.json({packages:[pkg]}));vi.stubGlobal("fetch",fetcher);
  const selected=vi.fn();const {container}=render(<CategoryPackagePicker value="" disabled={false} onSelect={selected}/>);
  expect(fetcher).not.toHaveBeenCalled();container.querySelector("details")!.open=true;fireEvent(container.querySelector("details")!,new Event("toggle"));
  await waitFor(()=>expect(screen.getByLabelText("Pacote opcional")).toBeEnabled());
  fireEvent.change(screen.getByLabelText("Pacote opcional"),{target:{value:"gameplay"}});expect(selected).toHaveBeenCalledWith(pkg);
});
it("sends manual changes after applying a package",async()=>{
  const id="11111111-1111-4111-8111-111111111111";const onJob=vi.fn();
  const fetcher=vi.fn(async(input:RequestInfo|URL,_init?:RequestInit)=>Response.json(String(input).endsWith("category-packages")?{packages:[pkg]}:{id,status:"QUEUED",scope:"clips",video_id:id}));vi.stubGlobal("fetch",fetcher);
  const {container}=render(<UploadPanel project={{id,title:"Fictício",platform:"youtube_shorts",style:"gameplay",duration_preset:"auto",created_at:"2026-01-01"}} videos={[{id,project_id:id,upload_complete:true,status:"READY",bytes:100,duration_us:30_000_000,error_code:null}]} onUploaded={vi.fn()} onJob={onJob}/>);
  container.querySelector("details")!.open=true;fireEvent(container.querySelector("details")!,new Event("toggle"));await waitFor(()=>expect(screen.getByLabelText("Pacote opcional")).toBeEnabled());
  fireEvent.change(screen.getByLabelText("Pacote opcional"),{target:{value:"gameplay"}});
  fireEvent.change(screen.getByLabelText("Fonte do pacote"),{target:{value:"Anton"}});
  fireEvent.change(screen.getByLabelText("Estilo das legendas"),{target:{value:"Caixa"}});
  fireEvent.click(screen.getByRole("button",{name:"Gerar e editar automaticamente"}));await waitFor(()=>expect(onJob).toHaveBeenCalled());
  const request=fetcher.mock.calls.find(([path])=>String(path).endsWith("processing-jobs"))!;
  expect(JSON.parse((request[1] as RequestInit).body as string).category_package).toMatchObject({category:"gameplay",overrides:{font_family:"Anton",caption_style:"Caixa",crop_mode:"split"}});
});
