import { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { MusicPanel } from "../components/music-panel";
import type { MusicAsset, Revision } from "../lib/types";
import { document } from "./fixtures";

const projectId = "11111111-1111-4111-8111-111111111111";
const musicId = "22222222-2222-4222-8222-222222222222";
const asset: MusicAsset = {id:musicId,project_id:projectId,original_name:"energetic-cinematic-fictitious.wav",bytes:1234,mime_type:"audio/wav",duration_us:10_000_000,status:"READY",content_url:null};
const fixture = () => new File(["fictitious-audio"],"energetic-cinematic-fictitious.wav",{type:"audio/wav"});
function Harness({initial=document,disabled=false}:{initial?:Revision;disabled?:boolean}) {
  const [value,setValue] = useState(initial);
  function change<Key extends keyof Revision>(key:Key,next:Revision[Key]) {setValue(previous => ({...previous,[key]:next}));}
  return <><MusicPanel projectId={projectId} document={value} onChange={change} disabled={disabled} onBusyChange={vi.fn()} onValidationChange={vi.fn()}/><pre data-testid="draft">{JSON.stringify(value)}</pre></>;
}
function beginUpload() {
  fireEvent.change(screen.getByLabelText("Adicionar WAV ou MP3 autorizado"),{target:{files:[fixture()]}});
  fireEvent.click(screen.getByRole("checkbox",{name:"Tenho autorização para usar esta música."}));
}
function posted(fetcher:ReturnType<typeof vi.fn>):FormData {
  return fetcher.mock.calls.find(([,init]) => init?.method === "POST")![1].body as FormData;
}

it.each([{mood:"calm",genre:"ambient"},{mood:"energetic",genre:"electronic"}])("sends only human selected optional music tags: %j",async tags => {
  const fetcher = vi.fn(async (_input:RequestInfo|URL,init?:RequestInit) => Response.json(init?.method === "POST" ? {...asset,editorial_tags:tags} : []));
  vi.stubGlobal("fetch",fetcher); render(<Harness/>); await screen.findByText(/0 faixas validadas/);
  beginUpload(); fireEvent.change(screen.getByLabelText("Clima da música (opcional)"),{target:{value:tags.mood}});
  fireEvent.change(screen.getByLabelText("Gênero da música (opcional)"),{target:{value:tags.genre}});
  fireEvent.click(screen.getByRole("button",{name:"Enviar música"})); await screen.findByText(/Música validada e selecionada/);
  expect(posted(fetcher).get("mood")).toBe(tags.mood); expect(posted(fetcher).get("genre")).toBe(tags.genre);
  expect(posted(fetcher).get("authorized")).toBe("true"); expect(posted(fetcher).get("file")).toBeInstanceOf(File);
  expect(screen.getByText(/Tags informadas por você/)).toBeInTheDocument();
  expect(screen.getByLabelText("Clima da música (opcional)")).toHaveValue("");
  expect(screen.getByLabelText("Gênero da música (opcional)")).toHaveValue("");
});
it("omits unknown tags and never infers them from the filename",async () => {
  const fetcher = vi.fn(async (_input:RequestInfo|URL,init?:RequestInit) => Response.json(init?.method === "POST" ? asset : []));
  vi.stubGlobal("fetch",fetcher); render(<Harness/>); await screen.findByText(/0 faixas validadas/);
  beginUpload(); fireEvent.click(screen.getByRole("button",{name:"Enviar música"})); await screen.findByText(/Música validada e selecionada/);
  expect(posted(fetcher).has("mood")).toBe(false); expect(posted(fetcher).has("genre")).toBe(false);
  expect(screen.queryByText(/Tags informadas por você/)).not.toBeInTheDocument();
});
it("changing the file resets authorization and tags for the new track",async () => {
  vi.stubGlobal("fetch",vi.fn(async () => Response.json([]))); render(<Harness/>); await screen.findByText(/0 faixas validadas/);
  beginUpload(); fireEvent.change(screen.getByLabelText("Clima da música (opcional)"),{target:{value:"dramatic"}});
  fireEvent.change(screen.getByLabelText("Gênero da música (opcional)"),{target:{value:"cinematic"}});
  fireEvent.change(screen.getByLabelText("Adicionar WAV ou MP3 autorizado"),{target:{files:[fixture()]}});
  expect(screen.getByLabelText("Clima da música (opcional)")).toHaveValue("");
  expect(screen.getByLabelText("Gênero da música (opcional)")).toHaveValue("");
  expect(screen.getByRole("button",{name:"Enviar música"})).toBeDisabled();
});
it("keeps selected legacy music without inventing editorial tags",async () => {
  vi.stubGlobal("fetch",vi.fn(async () => Response.json([asset]))); render(<Harness initial={{...document,music_asset_id:musicId}}/>);
  await screen.findByText(/1 faixa validada/); expect(screen.getByLabelText("Música selecionada")).toHaveValue(musicId);
  expect(screen.queryByText(/Tags informadas por você/)).not.toBeInTheDocument();
});
it("server tag rejection preserves the draft and allows retry",async () => {
  const fetcher = vi.fn(async (_input:RequestInfo|URL,init?:RequestInit) => init?.method === "POST" ? Response.json({error:{code:"MUSIC_TAGS_INVALID",message:"Escolha tags musicais válidas."}},{status:422}) : Response.json([]));
  vi.stubGlobal("fetch",fetcher); render(<Harness/>); await screen.findByText(/0 faixas validadas/); beginUpload();
  fireEvent.change(screen.getByLabelText("Clima da música (opcional)"),{target:{value:"calm"}});
  fireEvent.click(screen.getByRole("button",{name:"Enviar música"})); await screen.findByRole("alert");
  expect(JSON.parse(screen.getByTestId("draft").textContent!).music_asset_id).toBeNull();
  await waitFor(() => expect(screen.getByRole("button",{name:"Enviar música"})).toBeEnabled());
  expect(screen.getByLabelText("Clima da música (opcional)")).toHaveValue("calm");
});
it("refuses an upload response belonging to a different project",async () => {
  vi.stubGlobal("fetch",vi.fn(async (_input:RequestInfo|URL,init?:RequestInit) => Response.json(init?.method === "POST" ? {...asset,project_id:"other-project"} : [])));
  render(<Harness/>); await screen.findByText(/0 faixas validadas/); beginUpload();
  fireEvent.click(screen.getByRole("button",{name:"Enviar música"})); await screen.findByRole("alert");
  expect(JSON.parse(screen.getByTestId("draft").textContent!).music_asset_id).toBeNull();
});
it("disables optional tag inputs while editor changes are disabled",async () => {
  vi.stubGlobal("fetch",vi.fn(async () => Response.json([]))); render(<Harness disabled/>); await screen.findByText(/0 faixas validadas/);
  expect(screen.getByLabelText("Clima da música (opcional)")).toBeDisabled();
  expect(screen.getByLabelText("Gênero da música (opcional)")).toBeDisabled();
});
