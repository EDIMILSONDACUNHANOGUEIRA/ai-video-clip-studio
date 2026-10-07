import { render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MusicPanel } from "../components/music-panel";
import { document } from "./fixtures";

afterEach(()=>vi.unstubAllGlobals());

it.each([true,false])("shows measured music hints without promising automatic sync: %s", async regular => {
  vi.stubGlobal("fetch",vi.fn(async()=>Response.json([{id:"music-id",project_id:"project-id",status:"READY",original_name:"Fictitious pulses.wav",duration_us:35_000_000,content_url:null,rhythm:{version:"energy-onsets-v1",status:regular?"regular_pulse":"unreliable",tempo_bpm:regular?120:null,regularity:regular?1:.5,sampled_duration_us:30_000_000,onsets_us:[],sync_applied:false}}])));
  render(<MusicPanel projectId="project-id" document={{...document,music_asset_id:"music-id"}} onChange={vi.fn()} disabled={false} onBusyChange={vi.fn()} onValidationChange={vi.fn()}/>);
  const hint = await screen.findByText(/não determina o beat musical/);
  expect(hint.textContent).toContain(regular?"120 por minuto":"Pulso regular indisponível");
  expect(hint.textContent).toContain("nem sincroniza cortes automaticamente");
});
