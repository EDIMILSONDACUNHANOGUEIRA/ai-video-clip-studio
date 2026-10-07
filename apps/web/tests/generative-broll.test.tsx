import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { GenerativeBroll } from "../components/generative-broll";
import type { Clip, GenerativeProviderStatus, GenerativeStatus } from "../lib/types";

const clip = {id: "11111111-1111-4111-8111-111111111111", project_id: "22222222-2222-4222-8222-222222222222",
  document: {start_us: 0, end_us: 10_000_000}} as unknown as Clip;
const vace: GenerativeProviderStatus = {id: "wan21_vace_1_3b", title: "Wan 2.1 VACE 1.3B (referência → vídeo)", role: "GenerativeEditProvider",
  capability: "reference_to_video", available: true, reason: null, license: "Apache-2.0", license_url: "https://github.com/ali-vilab/VACE",
  commercial_use: "allowed", license_notes: "Wan 2.1 VACE é Apache-2.0.", min_vram_gb: 8, missing_models: []};
const status = (providers: GenerativeProviderStatus[], change: Partial<GenerativeStatus> = {}): GenerativeStatus =>
  ({version: "generative-system-v1", enabled: true, online: true, providers, fallback: "traditional_broll", ...change});
afterEach(() => vi.unstubAllGlobals());

it("explains why generation is unavailable and points to the stock B-roll", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json(status([{...vace, available: false, reason: "MODEL_NOT_INSTALLED"}]))));
  render(<GenerativeBroll clip={clip} locked={false} onStart={vi.fn()}/>);
  expect(await screen.findByText(/Os pesos do modelo não estão instalados.*busca de B-roll/)).toBeInTheDocument();
  expect(screen.queryByRole("button", {name: "Gerar B-roll"})).toBeNull();
});

it("sends a typed request only after the licence is acknowledged", async () => {
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
    String(input).endsWith("/v1/system/generative") ? Response.json(status([vace])) : Response.json({id: "33333333-3333-4333-8333-333333333333"}, {status: 202}));
  vi.stubGlobal("fetch", fetcher);
  const started = vi.fn();
  render(<GenerativeBroll clip={clip} locked={false} onStart={started}/>);
  fireEvent.click(await screen.findByText("Gerar B-roll com IA local"));
  fireEvent.change(screen.getByLabelText("Descrição da cena"), {target: {value: "cidade à noite"}});
  fireEvent.change(screen.getByLabelText("Quadro de partida (s)"), {target: {value: "2.5"}});
  const button = screen.getByRole("button", {name: "Gerar B-roll"});
  expect(button).toBeDisabled();
  expect(screen.getByRole("link", {name: "Apache-2.0"})).toHaveAttribute("href", vace.license_url);
  fireEvent.click(screen.getByRole("checkbox", {name: /Li a licença deste modelo/}));
  fireEvent.click(button);
  await waitFor(() => expect(started).toHaveBeenCalledWith("33333333-3333-4333-8333-333333333333"));
  const [, init] = fetcher.mock.calls.find(([url]) => String(url).endsWith("/generative-assets"))!;
  expect(JSON.parse(init!.body as string)).toEqual({provider: "wan21_vace_1_3b", prompt: "cidade à noite", duration_s: 3, frame_us: 2_500_000, license_acknowledged: true});
});

it("renders nothing when the status cannot be read", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({unexpected: true})));
  const {container} = render(<GenerativeBroll clip={clip} locked={false} onStart={vi.fn()}/>);
  await new Promise(resolve => setTimeout(resolve, 20));
  expect(container).toBeEmptyDOMElement();
});
