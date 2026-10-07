import {fireEvent,render,screen,waitFor} from "@testing-library/react";
import {expect,it,vi} from "vitest";
import {useState} from "react";
import {AdvancedEditorPanel} from "../components/advanced-editor-panel";
import {ClipEditor} from "../components/editor";
import {advancedDefaults,normalizeRevision,revisionPayload,validateRevision} from "../lib/revisions";
import type {Artifact,Clip,ProfessionalRuntime,Revision} from "../lib/types";
import {document} from "./fixtures";

const id="11111111-1111-4111-8111-111111111111";
const runtime:ProfessionalRuntime={version:"professional-runtime-v1",scope:"configuration_only",features:{voice_enhancement:{configured:true},speaker_analysis:{configured:false,reason:"local_weights_required"},color:{configured:true},quality_review:{configured:true},thumbnails:{configured:true},object_tracking:{configured:true},segmentation:{configured:true},upscale:{configured:true},interpolate:{configured:true}}};
const clip:Clip={id,project_id:id,job_id:id,revision:1,revision_id:id,source_duration_us:30_000_000,score:70,coverage:0.7,reasons:[],score_scope:"original_selection",document,artifacts:[{id,content_url:`/v1/artifacts/${id}/content`}]};
function mockRuntime(value:unknown=runtime){const fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>Response.json(value));vi.stubGlobal("fetch",fetcher);return fetcher;}
function Controlled({artifact,disabled=false,initial}: {artifact?:Artifact;disabled?:boolean;initial?:Revision["advanced"]}) {
  const [value,setValue]=useState<Revision["advanced"]>(initial);
  return <><AdvancedEditorPanel value={value} onChange={setValue} disabled={disabled} clipId={id} renderedRevision={2} artifact={artifact}/><output data-testid="selected-professional">{JSON.stringify(value??null)}</output></>;
}
async function openPanel(){fireEvent.click(screen.getByRole("button",{name:"Recursos profissionais"}));await waitFor(()=>expect(screen.getByRole("checkbox",{name:"Conferir qualidade técnica do export"})).toBeEnabled());}

it("leaves historical defaults and API requests unchanged until the professional panel is opened",()=>{
  const fetcher=mockRuntime();render(<Controlled/>);
  expect(fetcher).not.toHaveBeenCalled();expect(screen.queryByRole("checkbox",{name:/DeepFilterNet/})).not.toBeInTheDocument();
  expect(normalizeRevision(document)).toEqual(document);
  expect(revisionPayload(clip,document)).not.toHaveProperty("advanced");
  expect(normalizeRevision({...document,advanced:null})).not.toHaveProperty("advanced");
});

it("loads configuration lazily and keeps speaker analysis unavailable without authorized weights",async()=>{
  const fetcher=mockRuntime();render(<Controlled/>);await openPanel();
  expect(fetcher).toHaveBeenCalledTimes(1);expect(fetcher.mock.calls[0][0]).toBe("/api/backend/v1/advanced/runtime");
  expect(screen.getByRole("checkbox",{name:"Analisar turnos de falantes"})).toBeDisabled();
  expect(screen.getByText(/requer pesos locais autorizados/)).toBeInTheDocument();
  expect(screen.getByText(/informa a configuração local/)).toBeInTheDocument();
  expect(screen.getByRole("link",{name:"Baixar timeline OTIO v2"})).toHaveAttribute("href",`/api/backend/v1/clips/${id}/timeline.otio?revision=2`);
});

it("keeps optional requests distinct and omits advanced after all options are disabled",async()=>{
  mockRuntime();render(<Controlled/>);await openPanel();
  const quality=screen.getByRole("checkbox",{name:"Conferir qualidade técnica do export"});fireEvent.click(quality);
  expect(JSON.parse(screen.getByTestId("selected-professional").textContent!)).toEqual({...advancedDefaults,quality_review:true});
  fireEvent.click(quality);expect(screen.getByTestId("selected-professional")).toHaveTextContent("null");
  fireEvent.click(screen.getByRole("checkbox",{name:"Testar interpolação em prévia curta a 60 fps"}));
  expect(JSON.parse(screen.getByTestId("selected-professional").textContent!)).toMatchObject({interpolate:true,upscale:false});
  expect(screen.getByText(/MP4 principal mantém o formato de 30 fps/)).toBeInTheDocument();
  expect(screen.getByText(/RIFE gera uma prévia de até meio segundo, com até 256 pixels/)).toBeInTheDocument();
  expect(screen.getByRole("checkbox",{name:"Testar restauração de um frame com Real-ESRGAN"})).toBeEnabled();
});

it("saves explicit bounded Rec709 color profile controls for the next render",async()=>{
  mockRuntime();render(<Controlled/>);await openPanel();
  fireEvent.click(screen.getByRole("checkbox",{name:"Aplicar perfil de cor com OpenColorIO"}));
  fireEvent.change(screen.getByLabelText("Perfil de cor"),{target:{value:"warm"}});
  fireEvent.change(screen.getByLabelText("Exposição (stops)"),{target:{value:"0.5"}});
  fireEvent.change(screen.getByLabelText("Saturação"),{target:{value:"1.25"}});
  const options=JSON.parse(screen.getByTestId("selected-professional").textContent!);
  expect(options.color).toEqual({version:"studio-color-v1",input_space:"rec709_display",output_space:"rec709_display",preset:"warm",exposure_stops:0.5,saturation:1.25});
  expect(validateRevision({...document,advanced:options},30_000_000)).toBeNull();
  expect(screen.getByText(/alterações de cor aparecem após a renderização/)).toBeInTheDocument();
});

it("requires an explicit normalized subject region and validates its image bounds",async()=>{
  mockRuntime();render(<Controlled/>);await openPanel();fireEvent.click(screen.getByRole("checkbox",{name:"Segmentar uma região selecionada"}));
  fireEvent.change(screen.getByLabelText("Região: posição horizontal"),{target:{value:"0.8"}});
  const options=JSON.parse(screen.getByTestId("selected-professional").textContent!);
  expect(options.subject_region).toEqual({x:0.8,y:0.1,width:0.6,height:0.8});
  expect(validateRevision({...document,advanced:options},30_000_000)).toMatch(/dentro da imagem/);
  fireEvent.click(screen.getByRole("checkbox",{name:"Segmentar uma região selecionada"}));
  expect(screen.getByTestId("selected-professional")).toHaveTextContent("null");
});

it("allows a previously enabled unavailable feature to be removed while preserving disabled editor state",async()=>{
  mockRuntime({...runtime,features:{...runtime.features,voice_enhancement:{configured:false}}});
  const {rerender}=render(<Controlled initial={{...advancedDefaults,voice_enhancement:true}}/>);await openPanel();
  const voice=screen.getByRole("checkbox",{name:"Melhorar voz com DeepFilterNet"});expect(voice).toBeEnabled();fireEvent.click(voice);expect(voice).toBeDisabled();
  rerender(<Controlled disabled/>);expect(screen.getByRole("checkbox",{name:"Conferir qualidade técnica do export"})).toBeDisabled();
});

it("shows runtime errors and does not silently activate any unavailable processing",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>Response.json({error:{code:"API_UNAVAILABLE"}},{status:503})));
  render(<Controlled/>);fireEvent.click(screen.getByRole("button",{name:"Recursos profissionais"}));
  await screen.findByRole("alert");expect(screen.getByRole("checkbox",{name:"Conferir qualidade técnica do export"})).toBeDisabled();
  expect(screen.getByTestId("selected-professional")).toHaveTextContent("null");
});

it("shows measured quality and only authenticated local real thumbnail/derived URLs",async()=>{
  mockRuntime();const artifact:Artifact={id,content_url:`/v1/artifacts/${id}/content`,metadata:{professional_quality:{version:"professional-quality-v1",status:"WARNING",decoded:true,checks:[{code:"NEAR_BLACK_SAMPLES",status:"WARNING",message:"Revise os frames escuros."}],measurements:{sampled_frames:8,near_black_samples:1,pcm_sample_count:16000,caption_cues:2,fast_caption_cues:0},recommendations:["Confira a prévia."],unavailable_checks:["human_aesthetic_judgement"],automatic_changes:false},voice_enhancement:{applied:true,provider:"deepfilter_rust",reason:"applied"},thumbnails:{candidates:[{id,content_url:`/v1/artifacts/${id}/content`,candidate_index:0,output_time_us:800000,score:0.5,selected:true},{id:"external",content_url:"https://external.invalid/photo",candidate_index:1,output_time_us:0,score:0.6,selected:false}]},advanced_video:{artifacts:[{id,content_url:`/v1/artifacts/${id}/content`,tool:"interpolate",frame_rate:60}]}}};
  render(<Controlled artifact={artifact}/>);await openPanel();
  expect(screen.getByText(/Export com avisos para revisar/)).toBeInTheDocument();expect(screen.getByText("Revise os frames escuros.")).toBeInTheDocument();
  expect(screen.getAllByRole("img")).toHaveLength(1);expect(screen.getByRole("img")).toHaveAttribute("src",`/api/backend/v1/artifacts/${id}/content`);
  expect(screen.getByRole("link",{name:/Baixar cópia: interpolate · 60 fps/})).toHaveAttribute("href",`/api/backend/v1/artifacts/${id}/content`);
  expect(screen.getByText(/não avalia a qualidade estética/)).toBeInTheDocument();
});

it("persists professional choices in a new manual revision while keeping the old export visible",async()=>{
  const saved=vi.fn();const fetcher=vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
    const path=String(input);
    if (path.endsWith("/advanced/runtime")) return Response.json(runtime);
    if (path.endsWith("/music-assets")) return Response.json([]);
    if (init?.method==="PATCH") return Response.json({...clip,revision:2,document:{...document,advanced:{...advancedDefaults,quality_review:true}},artifacts:[]});
    return Response.json(clip);
  });vi.stubGlobal("fetch",fetcher);render(<ClipEditor initial={clip} onClose={vi.fn()} onSaved={saved} onJob={vi.fn()}/>);await openPanel();
  fireEvent.click(screen.getByRole("checkbox",{name:"Conferir qualidade técnica do export"}));
  expect(screen.getByRole("button",{name:"Renderizar revisão"})).toBeDisabled();fireEvent.click(screen.getByRole("button",{name:"Salvar nova revisão"}));
  await waitFor(()=>expect(saved).toHaveBeenCalled());const post=fetcher.mock.calls.find(([,init])=>init?.method==="PATCH")!;
  expect(JSON.parse(post[1]!.body as string)).toMatchObject({expected_revision:1,advanced:{quality_review:true}});
  expect(screen.getByRole("link",{name:"Exportar MP4 v1"})).toHaveAttribute("href",`/api/backend/v1/artifacts/${id}/content`);
});

it.each([{color:{version:"studio-color-v1",input_space:"rec709_display",output_space:"rec709_display",preset:"neutral",exposure_stops:NaN,saturation:1}},{interpolate:"yes"},{segment_subject:true,subject_region:null},{subject_region:{x:0.1,y:0.1,width:0.5,height:0.5}},{command:"private shell"}])("rejects malformed professional request before saving %j",change=>{
  expect(validateRevision({...document,advanced:{...advancedDefaults,...change} as Revision["advanced"]},30_000_000)).not.toBeNull();
});
