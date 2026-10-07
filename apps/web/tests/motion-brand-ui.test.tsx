import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { BrandKitPanel, motionHint } from "../components/brand-kit-panel";
import type { AssetLibrary, MotionStatus } from "../lib/types";

const id = "11111111-1111-4111-8111-111111111111";
const library: AssetLibrary = {version: "asset-library-v1", assets: [], builtin: [], missing_license: []};
const status = (change: Partial<MotionStatus>): MotionStatus => ({version: "motion-status-v1", enabled: true, online: true, available: true, engine: "hyperframes", engine_version: "0.8.117", templates: ["lower-third-v1"], observed_at: "2026-10-07T00:00:00+00:00", reason: null, fallback: "ffmpeg", ...change});
function server(motion: MotionStatus) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith("/system/motion")) return Response.json(motion);
    if (path.endsWith("/asset-library")) return Response.json(library);
    if (init?.method === "PUT") return Response.json({brand_kit: JSON.parse(init.body as string)});
    return Response.json({brand_kit: null});
  });
}
afterEach(() => vi.unstubAllGlobals());

it("saves an animated lower third when the motion worker is available", async () => {
  const fetcher = server(status({}));
  vi.stubGlobal("fetch", fetcher);
  render(<BrandKitPanel projectId={id} projectTitle="Projeto fictício" onClose={vi.fn()}/>);
  fireEvent.click(await screen.findByRole("checkbox", {name: "Lower third no início"}));
  const select = await screen.findByLabelText("Animação do lower third");
  await waitFor(() => expect(screen.getByRole("option", {name: "Animado (HyperFrames)"})).toBeEnabled());
  fireEvent.change(select, {target: {value: "animated"}});
  expect(screen.getByText(/Animado pelo HyperFrames/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "Salvar Brand Kit"}));
  await screen.findByText(/Brand Kit salvo/);
  const body = JSON.parse(fetcher.mock.calls.find(([, init]) => init?.method === "PUT")![1]!.body as string);
  expect(body.lower_third).toMatchObject({style: "animated", duration_s: 4});
});

it("keeps only the static lower third when HyperFrames is disabled", async () => {
  vi.stubGlobal("fetch", server(status({enabled: false, online: false, available: false, templates: [], reason: "MOTION_DISABLED"})));
  render(<BrandKitPanel projectId={id} projectTitle="Projeto fictício" onClose={vi.fn()}/>);
  fireEvent.click(await screen.findByRole("checkbox", {name: "Lower third no início"}));
  expect(await screen.findByRole("option", {name: "Animado (HyperFrames)"})).toBeDisabled();
  expect(screen.getByLabelText("Animação do lower third")).toHaveValue("static");
});

it("explains every fallback state", () => {
  expect(motionHint(null, "animated")).toMatch(/desativada/);
  expect(motionHint(status({online: false, available: false}), "animated")).toMatch(/offline/);
  expect(motionHint(status({}), "static")).toMatch(/disponível/);
  expect(motionHint(status({}), "animated")).toMatch(/Se ele falhar/);
});
