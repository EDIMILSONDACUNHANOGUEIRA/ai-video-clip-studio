import {fireEvent,render,screen,waitFor,within} from "@testing-library/react";
import {expect,it,vi} from "vitest";
import {useState} from "react";
import {EditorControlsPanel} from "../components/editor-controls-panel";
import {HistoryPanel} from "../components/history-panel";
import {PreviewPanel} from "../components/preview-panel";
import {SmartCut} from "../components/smart-cut";
import {advancedDefaults,editorDefaults,normalizeRevision,revisionPayload,smartCaptionDefaults,validateRevision} from "../lib/revisions";
import type {Clip,PreviewItem,Revision} from "../lib/types";
import {document} from "./fixtures";

const id="11111111-1111-4111-8111-111111111111", job="22222222-2222-4222-8222-222222222222";
const clip:Clip={id,project_id:id,job_id:id,revision:3,revision_id:id,source_duration_us:30_000_000,score:70,coverage:0.7,reasons:[],score_scope:"original_selection",document,artifacts:[]};
function Controlled({initial}:{initial?:Revision["editor"]}) {
  const [value,setValue]=useState<Revision["editor"]>(initial);
  return <><EditorControlsPanel document={{...document,editor:value}} onChange={setValue} disabled={false}/><output data-testid="editor">{JSON.stringify(value??null)}</output></>;
}
const selected=()=>JSON.parse(screen.getByTestId("editor").textContent!);

it("keeps legacy documents unchanged and omits the editor block when every control is off",()=>{
  render(<Controlled/>);
  expect(normalizeRevision({...document,editor:null})).not.toHaveProperty("editor");
  expect(revisionPayload(clip,document)).not.toHaveProperty("editor");
  fireEvent.click(screen.getByRole("button",{name:"Controles do editor"}));
  fireEvent.click(screen.getByRole("checkbox",{name:"Legendas inteligentes"}));
  expect(selected()).toEqual({...editorDefaults,smart_captions:smartCaptionDefaults});
  fireEvent.click(screen.getByRole("checkbox",{name:"Destacar palavras-chave"}));
  expect(selected().smart_captions.keyword_emphasis).toBe(true);
  fireEvent.click(screen.getByRole("checkbox",{name:"Legendas inteligentes"}));
  expect(screen.getByTestId("editor")).toHaveTextContent("null");
});

it("locks elements and scenes for the next AI edit and validates them like the API",()=>{
  render(<Controlled/>);fireEvent.click(screen.getByRole("button",{name:"Controles do editor"}));
  fireEvent.click(screen.getByRole("checkbox",{name:"Bloquear legendas"}));
  fireEvent.change(screen.getByLabelText("Cena: início (s)"),{target:{value:"2"}});
  fireEvent.change(screen.getByLabelText("Cena: fim (s)"),{target:{value:"5.5"}});
  fireEvent.click(screen.getByRole("button",{name:"Bloquear cena"}));
  expect(selected().locks).toEqual({scenes:[{start_us:2_000_000,end_us:5_500_000}],audio:false,captions:true,crop:false,broll:false});
  expect(validateRevision({...document,editor:selected()},30_000_000)).toBeNull();
  expect(within(screen.getByRole("list",{name:"Cenas bloqueadas"})).getByText(/2.00–5.50 s/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button",{name:"Desbloquear"}));fireEvent.click(screen.getByRole("checkbox",{name:"Bloquear legendas"}));
  expect(screen.getByTestId("editor")).toHaveTextContent("null");
});

it.each([
  [{...editorDefaults,locks:{scenes:[{start_us:5_000_000,end_us:6_000_000},{start_us:1_000_000,end_us:2_000_000}],audio:false,captions:false,crop:false,broll:false}},/em ordem/],
  [{...editorDefaults,locks:{scenes:[{start_us:19_000_000,end_us:21_000_000}],audio:false,captions:false,crop:false,broll:false}},/dentro do trecho/],
  [{...editorDefaults,smart_captions:{...smartCaptionDefaults,max_lines:3}},/legendas inteligentes/],
  [{...editorDefaults,command:"rm"},/controles do editor/],
])("rejects malformed editor controls before saving %#",(editor,message)=>{
  expect(validateRevision({...document,editor:editor as Revision["editor"]},30_000_000)).toMatch(message);
});

it("accepts the new color presets and platform thumbnails only with real thumbnails",()=>{
  const color={version:"studio-color-v1",input_space:"rec709_display",output_space:"rec709_display",preset:"cinematic_soft",exposure_stops:0,saturation:1} as const;
  expect(validateRevision({...document,advanced:{...advancedDefaults,color}},30_000_000)).toBeNull();
  expect(validateRevision({...document,advanced:{...advancedDefaults,thumbnail_presets:true}},30_000_000)).toMatch(/Ative as miniaturas/);
  expect(validateRevision({...document,advanced:{...advancedDefaults,thumbnails:true,thumbnail_presets:true,thumbnail_text:{title:"Como usar Python",cta:"Assista"}}},30_000_000)).toBeNull();
  expect(validateRevision({...document,advanced:{...advancedDefaults,thumbnails:true,thumbnail_text:{title:"<b>x</b>"}}},30_000_000)).toMatch(/texto da miniatura/);
  expect(validateRevision({...document,advanced:{...advancedDefaults,color:{...color,preset:"teal_orange" as never}}},30_000_000)).toMatch(/perfil de cor/);
});

it("undoes through a new revision with the optimistic precondition and keeps history visible",async()=>{
  const history={version:"edit-history-v1",current_revision:3,entries:[{revision:1,revision_id:"r1",action:"initial",agents:["ClipSelector"],created_at:null,reason:"Corte gerado pela seleção automática.",changes:[]},{revision:3,revision_id:"r3",action:"ai_edit",agents:["CaptionAgent"],created_at:null,reason:"Plano do Director: categoria podcast.",changes:[{field:"caption_style",before:"Bold",after:"Podcast",agent:"CaptionAgent"}]}],truncated:false,can_undo:true,can_redo:false,undo_restores:1,redo_restores:null,deletes_history:false};
  const fetcher=vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>String(input).endsWith("/undo")?Response.json({...clip,revision:4,history:{action:"undo",restores:1}}):Response.json(history));
  vi.stubGlobal("fetch",fetcher);const restored=vi.fn();
  render(<HistoryPanel clip={clip} latestRevision={3} blocked={null} onRestored={restored}/>);
  fireEvent.click(screen.getByRole("button",{name:"Histórico de edição"}));
  await screen.findByText(/caption_style \(CaptionAgent\)/);
  expect(screen.getByRole("button",{name:/Refazer/})).toBeDisabled();
  fireEvent.click(screen.getByRole("button",{name:"Desfazer · volta à v1"}));
  await waitFor(()=>expect(restored).toHaveBeenCalledWith(expect.objectContaining({revision:4})));
  const post=fetcher.mock.calls.find(([url])=>String(url).endsWith("/undo"))!;
  expect(post[1]!.method).toBe("POST");expect(JSON.parse(post[1]!.body as string)).toEqual({expected_revision:3});
});

it("does not undo while unsaved edits exist",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>Response.json({version:"edit-history-v1",current_revision:3,entries:[],truncated:false,can_undo:true,can_redo:true,undo_restores:2,redo_restores:4,deletes_history:false})));
  render(<HistoryPanel clip={clip} latestRevision={3} blocked="Salve as alterações antes de usar estas ferramentas." onRestored={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button",{name:"Histórico de edição"}));
  await waitFor(()=>expect(screen.getByRole("button",{name:/Desfazer/})).toBeDisabled());
  expect(screen.getByRole("button",{name:/Refazer/})).toBeDisabled();expect(screen.getByText(/Salve as alterações/)).toBeInTheDocument();
});

it("suggests word-safe boundaries without changing the revision until the user applies them",async()=>{
  const fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>Response.json({version:"smart-cut-v1",requested:{start_us:1_000_000,end_us:9_000_000},start_us:900_000,end_us:9_250_000,safe_margin_us:120_000,changed:true,word_alignment_complete:true,start_reasons:["sentence_end"],end_reasons:["pause_or_breath"],warnings:[],issues_before:["END_INSIDE_WORD"],issues_after:[],applied:false}));
  vi.stubGlobal("fetch",fetcher);const apply=vi.fn();
  render(<SmartCut clipId={id} startUs={1_000_000} endUs={9_000_000} disabled={false} onApply={apply}/>);
  fireEvent.click(screen.getByRole("button",{name:"Sugerir limites sem cortar palavras"}));
  await screen.findByText(/0.90–9.25 s/);expect(screen.getByText(/fim de frase/)).toBeInTheDocument();expect(screen.getByText(/dentro de uma palavra/)).toBeInTheDocument();
  expect(apply).not.toHaveBeenCalled();
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string)).toEqual({start_us:1_000_000,end_us:9_000_000});
  fireEvent.click(screen.getByRole("button",{name:"Usar sugestão"}));expect(apply).toHaveBeenCalledWith(900_000,9_250_000);
});

const preview=(label:string,variant:number|null,cuts:number):PreviewItem=>({id:`${variant ?? 9}3333333-3333-4333-8333-333333333333`.slice(0,36),content_url:`/v1/artifacts/${`${variant ?? 9}3333333-3333-4333-8333-333333333333`.slice(0,36)}/content`,created_at:null,base_revision:3,label,variant,preview:{width:540,height:960},summary:{output_duration_us:12_000_000,cuts,zooms:variant ?? 0,caption_emphasis:1,transitions:variant ?? 0,sound_effects:0,broll:1,creative_effects:0,captions:{cues:8,style:"Bold",smart:variant===1},music:{selected:false,offset_us:0},color:null},quality_gate:{version:"quality-gate-v1",status:variant===1?"WARNING":"PASS",blocks_export:false,checks:variant===1?[{code:"ZOOM_DENSITY",status:"WARNING",message:"Zoom frequente."}]:[],cosmetic_warnings_block:false},scene_edit:null,warnings:[],output_duration_us:12_000_000});

it("creates A/B low-resolution variants with explicit options and compares their summaries",async()=>{
  let previews:PreviewItem[]=[];
  const fetcher=vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
    const path=String(input);
    if (path.endsWith("/variants")) return Response.json({jobs:[{id:job,status:"PENDING",scope:"preview",label:"A · Profissional"}],source_video_duplicated:false},{status:202});
    if (path.endsWith(`/jobs/${job}`)) {previews=[preview("A · Profissional",0,2),preview("B · Dinâmica",1,4)];return Response.json({id:job,status:"COMPLETED",stage:"DONE",progress:100});}
    if (path.endsWith("/previews") && !init?.method) return Response.json({previews});
    return Response.json({});
  });
  vi.stubGlobal("fetch",fetcher);const onJob=vi.fn(),onRevision=vi.fn();
  render(<PreviewPanel clip={{...clip,ai_edit:{plan_artifact_id:id,content_url:`/v1/artifacts/${id}/content`,category:"podcast",intensity:"professional"}}} latestRevision={3} document={document} blocked={null} onJob={onJob} onRevision={onRevision} onBusy={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button",{name:/Prévias, variações/}));
  fireEvent.change(screen.getByLabelText("Resolução da prévia"),{target:{value:"360"}});
  fireEvent.click(screen.getByRole("button",{name:"Gerar variações A/B"}));
  await screen.findByRole("table",{name:"Comparação das prévias"});
  const post=fetcher.mock.calls.find(([url])=>String(url).endsWith("/variants"))!;
  expect(new Headers(post[1]!.headers).get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/);
  const body=JSON.parse(post[1]!.body as string);
  expect(body).toMatchObject({expected_revision:3,width:360});
  expect(body.variants.map((item:{label:string;options:{intensity:string;category:string|null}})=>[item.label,item.options.intensity,item.options.category])).toEqual([["A · Profissional","professional","podcast"],["B · Dinâmica","dynamic","podcast"]]);
  const table=screen.getByRole("table",{name:"Comparação das prévias"});
  expect(within(table).getByRole("row",{name:/Cortes 2 4/})).toBeInTheDocument();
  expect(within(table).getByRole("row",{name:/Revisão técnica aprovada com avisos/})).toBeInTheDocument();
  expect(onRevision).not.toHaveBeenCalled();expect(onJob).toHaveBeenCalled();
  expect(screen.getAllByRole("link",{name:"Baixar prévia"})[0]).toHaveAttribute("href",expect.stringMatching(/^\/api\/backend\/v1\/artifacts\/.+\/content$/));
});

it("re-edits one scene as a preview by default and blocks plan-only intents without an AI plan",async()=>{
  const fetcher=vi.fn(async(input:RequestInfo|URL,_init?:RequestInit)=>String(input).endsWith("/scene-edits")?Response.json({id:job,status:"PENDING",scope:"preview",partial_render:false},{status:202}):String(input).endsWith(`/jobs/${job}`)?Response.json({id:job,status:"RUNNING",stage:"RENDERING",progress:40}):Response.json({previews:[]}));
  vi.stubGlobal("fetch",fetcher);
  render(<PreviewPanel clip={clip} latestRevision={3} document={document} blocked={null} onJob={vi.fn()} onRevision={vi.fn()} onBusy={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button",{name:/Prévias, variações/}));
  expect(screen.getByRole("option",{name:"Mais limpa"})).toBeDisabled();expect(screen.getByRole("option",{name:"Mais dinâmica"})).toBeEnabled();
  fireEvent.change(screen.getByLabelText("Cena: início (s)"),{target:{value:"4"}});fireEvent.change(screen.getByLabelText("Cena: fim (s)"),{target:{value:"8"}});
  fireEvent.change(screen.getByLabelText("O que mudar"),{target:{value:"better_captions"}});
  fireEvent.click(screen.getByRole("button",{name:"Reeditar cena"}));
  await screen.findByText(/Cena 4–8 s: Renderizando/);
  const body=JSON.parse(fetcher.mock.calls.find(([url])=>String(url).endsWith("/scene-edits"))![1]!.body as string);
  expect(body).toEqual({expected_revision:3,start_us:4_000_000,end_us:8_000_000,intent:"better_captions",preview:true,width:540});
});

it("refuses a scene outside the clip without calling the API",()=>{
  const fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>Response.json({previews:[]}));vi.stubGlobal("fetch",fetcher);
  render(<PreviewPanel clip={clip} latestRevision={3} document={document} blocked={null} onJob={vi.fn()} onRevision={vi.fn()} onBusy={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button",{name:/Prévias, variações/}));
  fireEvent.change(screen.getByLabelText("Cena: fim (s)"),{target:{value:"25"}});
  fireEvent.click(screen.getByRole("button",{name:"Reeditar cena"}));
  expect(screen.getByRole("alert")).toHaveTextContent(/dentro do corte/);
  expect(fetcher.mock.calls.some(([url])=>String(url).endsWith("/scene-edits"))).toBe(false);
});

it("disables every preview action while the editor has unsaved changes",()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>Response.json({previews:[]})));
  render(<PreviewPanel clip={clip} latestRevision={3} document={document} blocked="Salve as alterações antes de usar estas ferramentas." onJob={vi.fn()} onRevision={vi.fn()} onBusy={vi.fn()}/>);
  fireEvent.click(screen.getByRole("button",{name:/Prévias, variações/}));
  for (const name of [/Gerar prévia rápida/,"Gerar variações A/B","Reeditar cena"]) expect(screen.getByRole("button",{name})).toBeDisabled();
});
