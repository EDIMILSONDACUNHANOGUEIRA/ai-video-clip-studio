import {fireEvent,render,screen,waitFor,within} from "@testing-library/react";
import {expect,it,vi} from "vitest";
import {BrandKitPanel,brandDefaults,validateBrandKit} from "../components/brand-kit-panel";
import {DeletionDialog} from "../components/deletion-dialog";
import {HardwarePanel} from "../components/hardware-panel";
import {StoragePanel} from "../components/storage-panel";
import {TemplateSummary} from "../components/template-summary";
import {AIEditingPanel} from "../components/ai-editing-panel";
import type {AssetLibrary,Clip,HardwareReport} from "../lib/types";
import {document} from "./fixtures";

const id="11111111-1111-4111-8111-111111111111", logo="44444444-4444-4444-8444-444444444444";
const library:AssetLibrary={version:"asset-library-v1",assets:[{id:logo,type:"logo",source:"project",content_url:`/v1/artifacts/${logo}/content`,origin:"arquivo próprio",license:"owned",author:"Equipe",tags:["marca"],width:512,height:512,orientation:"square",bytes:2048,authorization_declared:true},{id:"55555555-5555-4555-8555-555555555555",type:"image",source:"project",license:null,author:null,origin:null}],builtin:[{id:"lut:warm",type:"lut",source:"builtin",name:"warm",license:"owned"}],missing_license:["55555555-5555-4555-8555-555555555555"]};

it("saves a validated brand kit with an owned watermark and shows assets without license",async()=>{
  const fetcher=vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>{
    const path=String(input);
    if (path.endsWith("/asset-library")) return Response.json(library);
    if (init?.method==="PUT") return Response.json({brand_kit:JSON.parse(init.body as string)});
    return Response.json({brand_kit:null});
  });vi.stubGlobal("fetch",fetcher);
  render(<BrandKitPanel projectId={id} projectTitle="Projeto fictício" onClose={vi.fn()}/>);
  await screen.findByText(/1 recursos sem licença registrada/);
  expect(screen.getByRole("group",{name:/não configurado/})).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Nome da marca"),{target:{value:"Canal Fictício"}});
  fireEvent.change(screen.getByLabelText("Marca d’água"),{target:{value:logo}});
  fireEvent.change(screen.getByLabelText("Posição"),{target:{value:"bottom_left"}});
  fireEvent.click(screen.getByRole("checkbox",{name:"Lower third no início"}));
  fireEvent.click(screen.getByRole("button",{name:"Salvar Brand Kit"}));
  await screen.findByText(/Brand Kit salvo/);
  const body=JSON.parse(fetcher.mock.calls.find(([,init])=>init?.method==="PUT")![1]!.body as string);
  expect(body).toMatchObject({version:"brand-kit-v1",name:"Canal Fictício",watermark:{asset_id:logo,position:"bottom_left",opacity:0.7,scale:0.14},lower_third:{title:"Canal Fictício",subtitle:null,duration_s:4}});
  expect(screen.getByRole("button",{name:"Remover Brand Kit"})).toBeInTheDocument();
});

it("refuses markup in brand text and requires declared rights before uploading an image",async()=>{
  expect(validateBrandKit({...brandDefaults,name:"<script>"})).toMatch(/sem marcação/);
  expect(validateBrandKit({...brandDefaults,text_color:"red"})).toMatch(/#RRGGBB/);
  expect(validateBrandKit({...brandDefaults,intro_asset_id:logo,outro_asset_id:logo})).toMatch(/diferentes/);
  vi.stubGlobal("fetch",vi.fn(async(input:RequestInfo|URL,_init?:RequestInit)=>Response.json(String(input).endsWith("/asset-library")?library:{brand_kit:null})));
  render(<BrandKitPanel projectId={id} projectTitle="Projeto fictício" onClose={vi.fn()}/>);
  const send=await screen.findByRole("button",{name:"Enviar imagem"});expect(send).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Autor"),{target:{value:"Equipe"}});fireEvent.change(screen.getByLabelText("Origem"),{target:{value:"arquivo próprio"}});
  expect(send).toBeDisabled();fireEvent.click(screen.getByRole("checkbox",{name:"Tenho os direitos de uso desta imagem"}));expect(send).toBeEnabled();
});

const usage={registered_bytes:6144,has_active_jobs:false,projects:[
  {id:"66666666-6666-4666-8666-666666666666",title:"Antigo pequeno",bytes:1024,sources_bytes:1024,music_bytes:0,artifacts_bytes:0,objects:1,created_at:"2026-01-01T00:00:00",last_activity_at:"2026-01-02T00:00:00",categories:[{id:"videos",label:"Vídeos originais",bytes:1024}]},
  {id:"77777777-7777-4777-8777-777777777777",title:"Recente grande",bytes:5120,sources_bytes:4096,music_bytes:0,artifacts_bytes:1024,objects:3,created_at:"2026-09-01T00:00:00",last_activity_at:"2026-10-01T00:00:00",categories:[{id:"videos",label:"Vídeos originais",bytes:4096},{id:"previews",label:"Prévias",bytes:1024}]},
],local:{bytes:9000,files:5,temporary_bytes:100,temporary_files:1,complete:true,disk_free_bytes:1e9,disk_total_bytes:2e9},categories:[{id:"videos",label:"Vídeos originais",bytes:5120},{id:"previews",label:"Prévias",bytes:1024},{id:"caches",label:"Caches",bytes:300}],caches:{semantic_bytes:300},cleanup:{minimum_age_days:7,offline_confirmation_required:true}};
const titles=()=>within(screen.getAllByRole("list").find(list=>list.className==="storage-projects")!).getAllByRole("checkbox").map(box=>box.getAttribute("aria-label"));

it("shows storage per category and sorts projects by size and age",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>Response.json(usage)));render(<StoragePanel onClose={vi.fn()}/>);
  const categories=await screen.findByRole("list",{name:"Uso por tipo"});
  expect(within(categories).getByText("Caches")).toBeInTheDocument();expect(screen.getByText(/Prévias 1 KiB/)).toBeInTheDocument();
  expect(titles()).toEqual(["Selecionar Recente grande","Selecionar Antigo pequeno"]);
  fireEvent.change(screen.getByLabelText("Ordenar"),{target:{value:"smallest"}});expect(titles()).toEqual(["Selecionar Antigo pequeno","Selecionar Recente grande"]);
  fireEvent.change(screen.getByLabelText("Ordenar"),{target:{value:"oldest"}});expect(titles()[0]).toBe("Selecionar Antigo pequeno");
  fireEvent.change(screen.getByLabelText("Ordenar"),{target:{value:"recent"}});expect(titles()[0]).toBe("Selecionar Recente grande");
});

it("cleans only the previewed cache after explicit confirmation",async()=>{
  const fetcher=vi.fn(async(input:RequestInfo|URL,_init?:RequestInit)=>{
    const path=String(input);
    if (path.endsWith("/cache-cleanup/preview")) return Response.json({files:3,bytes:300,complete:true,token:"plan-token",category:"caches",notes:["O cache semântico é recriado automaticamente quando necessário."]});
    if (path.endsWith("/cache-cleanup")) return Response.json({removed_files:3,removed_bytes:300});
    return Response.json(usage);
  });vi.stubGlobal("fetch",fetcher);render(<StoragePanel onClose={vi.fn()}/>);
  await screen.findByRole("list",{name:"Uso por tipo"});fireEvent.click(screen.getByText("Limpar cache não usado"));
  fireEvent.click(screen.getByRole("button",{name:"Prévia da limpeza de cache"}));
  const clean=await screen.findByRole("button",{name:"Limpar cache"});expect(clean).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox",{name:"Confirmo a limpeza do cache listado."}));fireEvent.click(clean);
  await screen.findByText(/3 arquivos de cache removidos/);
  const post=fetcher.mock.calls.find(([url])=>String(url).endsWith("/storage/cache-cleanup"))!;
  expect(JSON.parse(post[1]!.body as string)).toEqual({confirmed:true,token:"plan-token"});
});

it("deletes selected projects independently, skipping projects with active jobs",async()=>{
  const deleted=vi.fn();
  const fetcher=vi.fn(async(input:RequestInfo|URL,_init?:RequestInit)=>{
    const path=String(input);
    if (path.endsWith("/batch-preview")) return Response.json({items:[{project_id:usage.projects[0].id,ok:true,result:{id:"op-1",bytes:1024,files:1,active_jobs:0,uploads_in_progress:0}},{project_id:usage.projects[1].id,ok:true,result:{id:"op-2",bytes:5120,files:3,active_jobs:1,uploads_in_progress:0}}],bytes:6144,files:4,blocked:1});
    if (path.endsWith("/batch-execute")) return Response.json({items:[{operation_id:"op-1",ok:true}],deleted:1});
    return Response.json(usage);
  });vi.stubGlobal("fetch",fetcher);render(<StoragePanel onClose={vi.fn()} onDeleted={deleted}/>);
  fireEvent.click(await screen.findByRole("checkbox",{name:"Selecionar Antigo pequeno"}));fireEvent.click(screen.getByRole("checkbox",{name:"Selecionar Recente grande"}));
  fireEvent.click(screen.getByRole("button",{name:"Prévia de exclusão dos 2 selecionados"}));
  await screen.findByText(/1 jobs ativos/);
  const remove=screen.getByRole("button",{name:"Excluir selecionados"});expect(remove).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox",{name:/confirmo a exclusão permanente de 1 projetos/}));fireEvent.click(remove);
  await waitFor(()=>expect(deleted).toHaveBeenCalledTimes(1));
  const post=fetcher.mock.calls.find(([url])=>String(url).endsWith("/batch-execute"))!;
  expect(JSON.parse(post[1]!.body as string)).toEqual({operation_ids:["op-1"],confirmed:true});
});

it("lists friendly deletion categories and the space to be freed",async()=>{
  vi.stubGlobal("fetch",vi.fn(async()=>Response.json({id:"op",status:"PREVIEW",files:3,bytes:3072,counts:{videos:1,clips:1},categories:{source:1024,clip_1:1024,preview_1:1024},friendly_categories:[{id:"videos",label:"Vídeos originais",bytes:1024},{id:"clips",label:"Cortes exportados",bytes:1024},{id:"previews",label:"Prévias",bytes:1024}],shared_files_preserved:1,active_jobs:0,uploads_in_progress:0,limitations:[]})));
  render(<DeletionDialog target={{id,scope:"projects",label:"Projeto fictício"}} onClose={vi.fn()} onDeleted={vi.fn()}/>);
  const list=await screen.findByRole("list",{name:"O que será removido"});
  expect(within(list).getByText("Prévias: 1 KiB")).toBeInTheDocument();expect(within(list).queryByText(/Recurso preview_1/)).toBeNull();
  expect(screen.getByText("Espaço liberado: 3 KiB.")).toBeInTheDocument();expect(screen.getByText(/compartilhados preservados: 1/)).toBeInTheDocument();
});

it("reports available, slow, GPU-only and unavailable features from the service view",async()=>{
  const report:HardwareReport={version:"hardware-capabilities-v1",scope:"worker_view",observed_at:"2026-10-06T12:00:00+00:00",hardware:{platform:"linux",cpu_count:8,cpu_quota:2,effective_cpus:2,ram_total_bytes:16*1024**3,ram_available_bytes:8*1024**3,memory_limit_bytes:3*1024**3,cuda:{available:false,device:null,vram_total_bytes:null,gpu_use_enabled:false,reason:"GPU_USE_DISABLED"}},features:[
    {id:"mediapipe",label:"Rosto e pose (MediaPipe)",flag:"STUDIO_MEDIAPIPE_ENABLED",enabled:true,status:"available",reason:null,gpu_recommended:false},
    {id:"upscale",label:"Melhoria de resolução (Real-ESRGAN)",flag:"STUDIO_REALESRGAN_ENABLED",enabled:true,status:"slow",reason:"CPU_ONLY",gpu_recommended:true},
    {id:"segmentation",label:"Recorte de objetos (SAM 2)",flag:"STUDIO_SAM2_ENABLED",enabled:true,status:"requires_gpu",reason:"CUDA_REQUIRED",gpu_recommended:true},
    {id:"speaker_analysis",label:"Separação de falantes (pyannote)",flag:"STUDIO_DIARIZATION_ENABLED",enabled:false,status:"unavailable",reason:"DISABLED_BY_FLAG",gpu_recommended:true}],
    recommendations:["Recursos pesados rodam na CPU e podem demorar; prefira prévias em baixa resolução."],notes:["Uma GPU do computador só aparece aqui se for repassada ao contêiner."]};
  const fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>Response.json(report));vi.stubGlobal("fetch",fetcher);render(<HardwarePanel onClose={vi.fn()}/>);
  const list=await screen.findByRole("list",{name:"Recursos de edição"});
  for (const label of ["Recurso disponível","Recurso lento","Recurso requer GPU","Recurso indisponível"]) expect(within(list).getByText(label)).toBeInTheDocument();
  expect(screen.getByText("2 de 8 núcleos")).toBeInTheDocument();expect(screen.getByText("3 GiB")).toBeInTheDocument();
  expect(screen.getByText(/STUDIO_DIARIZATION_ENABLED/)).toBeInTheDocument();expect(screen.getByText(/uso de GPU está desligado/)).toBeInTheDocument();
  expect(fetcher.mock.calls[0][0]).toBe("/api/backend/v1/system/hardware");
  expect(screen.getByText(/Visão do worker de processamento · medida em/)).toBeInTheDocument();
});

it("loads the category template only on demand",async()=>{
  const fetcher=vi.fn(async(_input:RequestInfo|URL,_init?:RequestInit)=>Response.json({version:"editing-templates-v1",intensity:"professional",templates:[{category:"podcast",label:"Podcast",pacing:"moderate",preserve_pauses:false,zoom:{min_interval_s:12,max_scale:1.12},captions:{style:"Podcast",font_size:72,max_words:5,keyword_emphasis:false},transitions:"discreet",music:{volume:0.04,ducking:true,beat_sync_eligible:false},sfx:"rare",broll:"occasional",color:"podcast"}]}));
  vi.stubGlobal("fetch",fetcher);render(<TemplateSummary category="podcast"/>);expect(fetcher).not.toHaveBeenCalled();
  const summary=screen.getByText("Template da categoria");(summary.parentElement as HTMLDetailsElement).open=true;fireEvent(summary.parentElement!,new Event("toggle"));
  await screen.findByText(/sem sincronia com a batida/);expect(screen.getByText(/Cor: Podcast/)).toBeInTheDocument();expect(fetcher.mock.calls[0][0]).toBe("/api/backend/v1/editor/templates");
});

it("sends the new smart options with an AI edit and summarizes what was applied",async()=>{
  const clip:Clip={id,project_id:id,job_id:id,revision:2,revision_id:id,source_duration_us:30_000_000,score:70,coverage:0.7,reasons:[],score_scope:"original_selection",document,artifacts:[],ai_edit:{plan_artifact_id:id,content_url:`/v1/artifacts/${id}/content`,category:"vlog",intensity:"dynamic"}};
  const report={options:{category:"vlog",intensity:"dynamic",captions:true,caption_emphasis:true,zoom:true,remove_pauses:false,transitions:false,sound_effects:false,smart_cut:true,beat_sync:true},proposal:{category:{category:"vlog",method:"manual"},timeline:[]},compilation:{executed:true,applied_decisions:[],skipped_decisions:[],output_duration_us:10_000_000,sounds:[]},
    specialized_agents:{editor_controls:{smart_cut:{changed:true,start_shift_us:-150_000,end_shift_us:200_000,warnings:[]},beat_sync:{applied:true,code:"MUSIC_ALIGNED_TO_EDIT_EVENTS",tempo_bpm:120},template_color:{applied:false,preset:null,code:"MANUAL_COLOR_PRESERVED"},locks:{disabled_decisions:[1],restored_fields:["captions"]}}}};
  const fetcher=vi.fn(async(input:RequestInfo|URL,init?:RequestInit)=>init?.method==="POST"?Response.json({id}):Response.json(report));vi.stubGlobal("fetch",fetcher);
  render(<AIEditingPanel clip={clip} disabled={false} onSaved={vi.fn()} onJob={vi.fn()} onBusy={vi.fn()}/>);
  await screen.findByText(/Corte inteligente: início -0.15 s, fim \+0.20 s/);
  expect(screen.getByText(/Música alinhada à batida \(120 BPM\)/)).toBeInTheDocument();expect(screen.getByText(/1 decisões omitidas, campos preservados: captions/)).toBeInTheDocument();
  expect(screen.getByRole("checkbox",{name:"Corte inteligente sem cortar palavras"})).toBeChecked();
  fireEvent.click(screen.getByRole("checkbox",{name:"Zoom contextual suave"}));
  fireEvent.click(screen.getByRole("button",{name:"Editar com IA"}));
  await waitFor(()=>expect(fetcher.mock.calls.some(([,init])=>init?.method==="POST")).toBe(true));
  const body=JSON.parse(fetcher.mock.calls.find(([,init])=>init?.method==="POST")![1]!.body as string);
  expect(body.options).toMatchObject({smart_cut:true,smart_zoom:true,beat_sync:true});
});
