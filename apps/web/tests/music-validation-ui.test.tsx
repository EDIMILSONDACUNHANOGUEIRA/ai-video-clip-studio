import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MusicPanel } from "../components/music-panel";
import type { MusicAsset, Revision } from "../lib/types";
import { document } from "./fixtures";

// The worker validates uploaded music; the panel polls the library while the asset is pending.
const projectId = "11111111-1111-4111-8111-111111111111";
const musicId = "33333333-3333-4333-8333-333333333333";
const pending: MusicAsset = {id:musicId,project_id:projectId,original_name:"fictitious-pending.wav",bytes:1234,mime_type:"audio/wav",duration_us:0,status:"QUARANTINED",content_url:null};
function Harness() {
  const [value,setValue] = useState<Revision>(document);
  function change<Key extends keyof Revision>(key:Key,next:Revision[Key]) {setValue(previous => ({...previous,[key]:next}));}
  return <><MusicPanel projectId={projectId} document={value} onChange={change} disabled={false} onBusyChange={vi.fn()} onValidationChange={vi.fn()}/><pre data-testid="draft">{JSON.stringify(value)}</pre></>;
}
function send() {
  fireEvent.change(screen.getByLabelText("Adicionar WAV ou MP3 autorizado"),{target:{files:[new File(["fictitious-audio"],"fictitious-pending.wav",{type:"audio/wav"})]}});
  fireEvent.click(screen.getByRole("checkbox",{name:"Tenho autorização para usar esta música."}));
  fireEvent.click(screen.getByRole("button",{name:"Enviar música"}));
}
function server(after: MusicAsset) {
  let listed = 0;
  return vi.fn(async (_input:RequestInfo|URL,init?:RequestInit) => {
    if (init?.method === "POST") return Response.json(pending,{status:201});
    listed += 1;
    return Response.json(listed === 1 ? [] : [after]);
  });
}
afterEach(() => vi.unstubAllGlobals());

it("selects the music once the worker finishes validating it",async () => {
  const fetcher = server({...pending,status:"READY",duration_us:10_000_000});
  vi.stubGlobal("fetch",fetcher); render(<Harness/>); await screen.findByText(/0 faixas validadas/); send();
  expect(await screen.findByText("Música recebida. Validando o áudio no servidor…")).toBeInTheDocument();
  expect(await screen.findByText(/Música validada e selecionada/,undefined,{timeout:6000})).toBeInTheDocument();
  expect(JSON.parse(screen.getByTestId("draft").textContent!).music_asset_id).toBe(musicId);
  expect(fetcher.mock.calls.filter(([,init]) => init?.method === "POST")).toHaveLength(1);
});

it("shows the worker's rejection and selects nothing",async () => {
  vi.stubGlobal("fetch",server({...pending,status:"FAILED",error_code:"MUSIC_DURATION_LIMIT"}));
  render(<Harness/>); await screen.findByText(/0 faixas validadas/); send();
  expect(await screen.findByText("A música deve ter duração de até dez minutos.",undefined,{timeout:6000})).toBeInTheDocument();
  expect(JSON.parse(screen.getByTestId("draft").textContent!).music_asset_id).toBeNull();
});
