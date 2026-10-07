import {fireEvent,render,screen,waitFor} from "@testing-library/react";
import {expect,it,vi} from "vitest";
import {ClipEditor} from "../components/editor";
import {PreviewPanel} from "../components/preview-panel";
import type {Clip,PreviewItem} from "../lib/types";
import {document} from "./fixtures";

const id="11111111-1111-4111-8111-111111111111", job="22222222-2222-4222-8222-222222222222", artifact="33333333-3333-4333-8333-333333333333";
const clip:Clip={id,project_id:id,job_id:id,revision:3,revision_id:id,source_duration_us:30_000_000,score:70,coverage:0.7,reasons:[],score_scope:"original_selection",document,artifacts:[]};

/** Like a browser: responses arrive later and an aborted request rejects instead of resolving. */
function slowFetch(handler:(path:string,init?:RequestInit)=>unknown,delay=5){
  const fetcher=vi.fn((input:RequestInfo|URL,init?:RequestInit)=>new Promise<Response>((resolve,reject)=>{
    const timer=setTimeout(()=>resolve(Response.json(handler(String(input),init))),delay);
    init?.signal?.addEventListener("abort",()=>{clearTimeout(timer);reject(new DOMException("aborted","AbortError"));});
  }));
  vi.stubGlobal("fetch",fetcher);return fetcher;
}

it("reloads previews after a job finishes even though finishing ends the tracking effect",async()=>{
  let ready=false;
  const preview:PreviewItem={id:artifact,content_url:`/v1/artifacts/${artifact}/content`,created_at:null,base_revision:3,label:"Prévia da revisão",variant:null,preview:{width:360,height:640},summary:null,quality_gate:null,scene_edit:null,warnings:[],output_duration_us:1_000_000};
  slowFetch((path,init)=>{
    if (path.endsWith("/previews") && init?.method==="POST") return {id:job,status:"PENDING",scope:"preview"};
    if (path.endsWith(`/jobs/${job}`)) {ready=true;return {id:job,status:"COMPLETED",stage:"DONE",progress:100};}
    return {previews:ready?[preview]:[]};
  });
  render(<PreviewPanel clip={clip} latestRevision={3} document={document} blocked={null} onJob={vi.fn()} onRevision={vi.fn()} onBusy={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button",{name:/Prévias, variações/}));
  fireEvent.click(await screen.findByRole("button",{name:"Gerar prévia rápida da v3"}));
  await screen.findByText(/Prévia pronta/);
  expect(screen.getByRole("link",{name:"Baixar prévia"})).toHaveAttribute("href",`/api/backend/v1/artifacts/${artifact}/content`);
  expect(screen.queryByRole("progressbar")).toBeNull();
});

it("announces the finished render and refreshes the clip list with slow responses",async()=>{
  const saved=vi.fn();
  slowFetch(path=>{
    if (path.endsWith("/music-assets")) return [];
    if (path.includes("/renders")) return {id:job,status:"PENDING",scope:"render"};
    if (path.endsWith(`/jobs/${job}`)) return {id:job,project_id:id,status:"COMPLETED",stage:"DONE",progress:100,scope:"render"};
    return {...clip,artifacts:[{id:artifact,content_url:`/v1/artifacts/${artifact}/content`}]};
  },60);
  render(<ClipEditor initial={clip} onClose={vi.fn()} onSaved={saved} onJob={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button",{name:"Renderizar revisão"}));
  await screen.findByText("MP4 da revisão 3 pronto para exportar.");
  await waitFor(()=>expect(saved).toHaveBeenCalledWith(expect.objectContaining({id,revision:3})));
});
