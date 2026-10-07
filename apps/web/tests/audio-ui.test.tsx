import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { MusicPanel } from "../components/music-panel";
import { PacingPanel } from "../components/pacing-panel";
import { RenderSummary } from "../components/render-summary";
import { ClipEditor } from "../components/editor";
import type { Clip, MusicAsset, Revision } from "../lib/types";
import { document } from "./fixtures";

const projectId="11111111-1111-4111-8111-111111111111";
const musicId="22222222-2222-4222-8222-222222222222";
const asset: MusicAsset={id:musicId,project_id:projectId,original_name:"Música fictícia.wav",bytes:1234,mime_type:"audio/wav",duration_us:10_000_000,status:"READY",content_url:`/v1/music-assets/${musicId}/content`};
function Harness({initial=document}: {initial?: Revision}) {
  const [value,setValue]=useState(initial); const [validation,setValidation]=useState<string|null>(null); const [busy,setBusy]=useState(false);
  function change<Key extends keyof Revision>(key:Key,next:Revision[Key]) {setValue(previous => ({...previous,[key]:next}));}
  return <><MusicPanel projectId={projectId} document={value} onChange={change} disabled={false} onBusyChange={setBusy} onValidationChange={setValidation}/><PacingPanel document={value} onChange={change} disabled={busy}/><pre data-testid="draft">{JSON.stringify(value)}</pre>{validation && <p role="alert">{validation}</p>}</>;
}
function draft(): Revision {return JSON.parse(screen.getByTestId("draft").textContent!);}
function mockLibrary(assets: MusicAsset[]=[]) {
  const fetcher=vi.fn(async (_input:RequestInfo|URL,_init?:RequestInit) => Response.json(assets)); vi.stubGlobal("fetch",fetcher); return fetcher;
}
const file=() => new File(["fictitious-audio-fixture"],"synthetic.wav",{type:"audio/wav"});

it("music upload requires explicit authorization and a new file resets that declaration", async () => {
  mockLibrary(); render(<Harness/>); await screen.findByText(/0 faixas validadas/);
  const send=screen.getByRole("button",{name:"Enviar música"});
  fireEvent.change(screen.getByLabelText("Adicionar WAV ou MP3 autorizado"),{target:{files:[file()]}});
  expect(send).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox",{name:"Tenho autorização para usar esta música."})); expect(send).toBeEnabled();
  fireEvent.change(screen.getByLabelText("Adicionar WAV ou MP3 autorizado"),{target:{files:[file()]}});
  expect(send).toBeDisabled(); expect(draft().music_asset_id).toBeNull();
});
it("validated upload selects the private asset and sends its authorization as multipart", async () => {
  const fetcher=vi.fn(async (_input:RequestInfo|URL,init?:RequestInit) => Response.json(init?.method === "POST" ? asset : [])); vi.stubGlobal("fetch",fetcher);
  render(<Harness/>); await screen.findByText(/0 faixas validadas/);
  fireEvent.change(screen.getByLabelText("Adicionar WAV ou MP3 autorizado"),{target:{files:[file()]}});
  fireEvent.click(screen.getByRole("checkbox",{name:"Tenho autorização para usar esta música."}));
  fireEvent.click(screen.getByRole("button",{name:"Enviar música"}));
  await screen.findByText(/Música validada e selecionada/);
  const body=fetcher.mock.calls.find(([,init]) => init?.method === "POST")![1]!.body as FormData;
  expect(body.get("authorized")).toBe("true"); expect(body.get("file")).toBeInstanceOf(File);
  expect(draft().music_asset_id).toBe(musicId); expect(draft().remove_silence).toBe(false);
  expect(screen.getByLabelText("Prévia da música selecionada")).toHaveAttribute("src",`/api/backend/v1/music-assets/${musicId}/content`);
  expect(screen.getByRole("checkbox",{name:"Tenho autorização para usar esta música."})).not.toBeChecked();
});
it.each(["unsupported.ogg","empty.wav"])("rejects local invalid music %s before POST", async name => {
  const fetcher=mockLibrary(); render(<Harness/>); await screen.findByText(/0 faixas validadas/);
  const invalid=new File(name === "empty.wav" ? [] : ["fixture"],name,{type:"audio/wav"});
  fireEvent.change(screen.getByLabelText("Adicionar WAV ou MP3 autorizado"),{target:{files:[invalid]}});
  fireEvent.click(screen.getByRole("checkbox",{name:"Tenho autorização para usar esta música."})); fireEvent.click(screen.getByRole("button",{name:"Enviar música"}));
  expect(screen.getByRole("alert")).toHaveTextContent("WAV ou MP3"); expect(fetcher).toHaveBeenCalledTimes(1);
});
it("rejects music above 100 MiB before POST", async () => {
  const fetcher=mockLibrary(); render(<Harness/>); await screen.findByText(/0 faixas validadas/);
  const oversized=file(); Object.defineProperty(oversized,"size",{value:100*1024*1024+1});
  fireEvent.change(screen.getByLabelText("Adicionar WAV ou MP3 autorizado"),{target:{files:[oversized]}});
  fireEvent.click(screen.getByRole("checkbox",{name:"Tenho autorização para usar esta música."})); fireEvent.click(screen.getByRole("button",{name:"Enviar música"}));
  expect(screen.getByRole("alert")).toHaveTextContent("100 MiB"); expect(fetcher).toHaveBeenCalledTimes(1);
});
it("failed audio validation never selects a track or enables a preview", async () => {
  vi.stubGlobal("fetch",vi.fn(async (_input:RequestInfo|URL,init?:RequestInit) => init?.method === "POST" ? Response.json({error:{code:"INVALID_MUSIC"}},{status:422}) : Response.json([])));
  render(<Harness/>); await screen.findByText(/0 faixas validadas/);
  fireEvent.change(screen.getByLabelText("Adicionar WAV ou MP3 autorizado"),{target:{files:[file()]}});
  fireEvent.click(screen.getByRole("checkbox",{name:"Tenho autorização para usar esta música."})); fireEvent.click(screen.getByRole("button",{name:"Enviar música"}));
  await screen.findByText(/não passou pela validação/);
  expect(draft().music_asset_id).toBeNull(); expect(screen.queryByLabelText("Prévia da música selecionada")).not.toBeInTheDocument();
});
it("library offers READY assets of this project and excludes failed or unrelated tracks", async () => {
  mockLibrary([asset,{...asset,id:projectId,status:"FAILED",original_name:"Inválida.mp3",content_url:null},{...asset,id:"33333333-3333-4333-8333-333333333333",project_id:musicId,original_name:"Outro projeto.wav"}]);
  render(<Harness/>); await screen.findByText(/1 faixa validada/);
  expect(screen.getByRole("option",{name:/Música fictícia/})).toBeInTheDocument();
  expect(screen.queryByRole("option",{name:/Inválida|Outro projeto/})).not.toBeInTheDocument();
});
it("offset equal to the track duration blocks saving while zero remains valid", async () => {
  mockLibrary([asset]); const clip:Clip={id:projectId,project_id:projectId,job_id:projectId,revision:1,revision_id:projectId,source_duration_us:30_000_000,score:70,coverage:.7,reasons:[],score_scope:"original_selection",document:{...document,music_asset_id:musicId},artifacts:[]};
  render(<ClipEditor initial={clip} onClose={vi.fn()} onSaved={vi.fn()} onJob={vi.fn()}/>); await screen.findByText(/1 faixa validada/);
  fireEvent.change(screen.getByLabelText("Início na música (s)"),{target:{value:"10"}});
  await waitFor(() => expect(screen.getByRole("button",{name:"Salvar nova revisão"})).toBeDisabled());
  expect(screen.getByRole("alert")).toHaveTextContent("menor que a duração");
  fireEvent.change(screen.getByLabelText("Início na música (s)"),{target:{value:"0.5"}});
  await waitFor(() => expect(screen.getByRole("button",{name:"Salvar nova revisão"})).toBeEnabled());
});
it("an unavailable saved track requires another selection or explicit no music", async () => {
  mockLibrary(); render(<Harness initial={{...document,music_asset_id:musicId}}/>);
  await screen.findByRole("alert"); expect(screen.getByRole("alert")).toHaveTextContent("não está disponível");
  fireEvent.change(screen.getByLabelText("Música selecionada"),{target:{value:""}});
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument()); expect(draft().music_asset_id).toBeNull();
});
it("pause removal is opt-in and converts explicitly chosen seconds to canonical microseconds", async () => {
  mockLibrary(); render(<Harness/>); await screen.findByText(/0 faixas validadas/);
  const toggle=screen.getByRole("checkbox",{name:"Remover pausas de baixa energia nesta revisão"});
  expect(toggle).not.toBeChecked(); expect(screen.getByLabelText("Pausa mínima (s)")).toBeDisabled();
  fireEvent.click(toggle); fireEvent.change(screen.getByLabelText("Pausa mínima (s)"),{target:{value:"0.8"}}); fireEvent.change(screen.getByLabelText("Margem em cada extremidade (s)"),{target:{value:"0.2"}});
  expect(draft()).toMatchObject({remove_silence:true,silence_min_us:800_000,silence_padding_us:200_000});
  fireEvent.click(toggle); expect(draft().remove_silence).toBe(false); expect(screen.getByLabelText("Margem em cada extremidade (s)")).toBeDisabled();
});
it("render summary uses exact EDL kept duration instead of rounded encoding duration", () => {
  render(<RenderSummary artifact={{id:projectId,content_url:"fixture",metadata:{duration_us:18_520_000,edit_decision_list:{source_start_us:5_000_000,source_end_us:25_000_000,output_duration_us:18_500_000},warnings:["low_energy_is_not_speech_detection"]}}}/>);
  expect(screen.getByText("18.52 s")).toBeInTheDocument(); expect(screen.getByText("1.50 s")).toBeInTheDocument();
  expect(screen.getByText(/registrou avisos/)).toBeInTheDocument();
});
it("absent or malformed render metadata never fabricates final duration or time removed", () => {
  const {rerender,container}=render(<RenderSummary artifact={undefined}/>); expect(container).toBeEmptyDOMElement();
  rerender(<RenderSummary artifact={{id:projectId,content_url:"fixture",metadata:{duration_us:NaN,edit_decision_list:{source_start_us:0,source_end_us:20_000_000,output_duration_us:21_000_000}}}}/>);
  expect(screen.queryByText(/Duração do MP4|Tempo removido/)).not.toBeInTheDocument();
});
