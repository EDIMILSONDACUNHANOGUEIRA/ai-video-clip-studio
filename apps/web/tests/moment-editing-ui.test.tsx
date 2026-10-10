import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { MomentEditingControls } from "../components/moment-editing-controls";
import { MomentEditingSummary } from "../components/moment-editing-summary";
import { emptyMomentOptions, type MomentEditingOptions } from "../lib/moment-editing";

function Controls({ initial = null, disabled = false }: { initial?: MomentEditingOptions | null; disabled?: boolean }) {
  const [value, setValue] = useState(initial);
  return <><MomentEditingControls category="gameplay" value={value} onChange={setValue} disabled={disabled}/><output data-testid="options">{JSON.stringify(value)}</output></>;
}

it("keeps moments off until explicitly enabled, and activation keeps every effect off", () => {
  render(<Controls/>);
  const activation = screen.getByRole("checkbox", { name: "Ativar o catálogo de momentos nesta edição" });
  expect(activation).not.toBeChecked();
  expect(screen.queryByRole("button", { name: "Aplicar sugestões da categoria" })).not.toBeInTheDocument();
  fireEvent.click(activation);
  expect(JSON.parse(screen.getByTestId("options").textContent!)).toEqual(emptyMomentOptions);
  fireEvent.click(activation);
  expect(screen.getByTestId("options")).toHaveTextContent("null");
});

it("applies category suggestions only on click and preserves manual text and color", () => {
  render(<Controls initial={{ ...emptyMomentOptions, hook_text: "Minha escolha", cta_text: "Conheça o projeto", color: "vintage" }}/>);
  expect(screen.getByRole("checkbox", { name: "Tremida nos picos de gameplay" })).not.toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "Aplicar sugestões da categoria" }));
  expect(screen.getByRole("checkbox", { name: "Tremida nos picos de gameplay" })).toBeChecked();
  expect(screen.getByLabelText("Gancho opcional")).toHaveValue("Minha escolha");
  expect(screen.getByRole("textbox", {name:"Chamada final"})).toHaveValue("Conheça o projeto");
  expect(screen.getByLabelText("Cor")).toHaveValue("vintage");
});

it("clears dependent interpolation and stacked people when parent controls are disabled", () => {
  render(<Controls initial={{ ...emptyMomentOptions, slow_replay: true, interpolate_replay: true, category_layout: true, stacked_people: true }}/>);
  fireEvent.click(screen.getByRole("checkbox", { name: "Replay lento do pico de gameplay" }));
  expect(screen.getByRole("checkbox", { name: "Usar RIFE existente no replay quando compatível" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "Usar RIFE existente no replay quando compatível" })).not.toBeChecked();
  fireEvent.click(screen.getByRole("checkbox", { name: "Composição sugerida para a categoria" }));
  expect(screen.getByRole("checkbox", { name: "Empilhar duas pessoas quando detectadas" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "Empilhar duas pessoas quando detectadas" })).not.toBeChecked();
});

it("prevents editing moment controls while an edit is running", () => {
  render(<Controls initial={{ ...emptyMomentOptions }} disabled/>);
  for (const checkbox of screen.getAllByRole("checkbox")) expect(checkbox).toBeDisabled();
  expect(screen.getByRole("button", { name: "Aplicar sugestões da categoria" })).toBeDisabled();
});

it("distinguishes proposed, rendered, heuristic and actual local AI evidence", () => {
  const analysis = { scope: "whole_source" as const, coverage: { audio_bins: 30, transcript_segments: 1 }, warnings: [], items: [{ type: "punchline", start_us: 0, end_us: 1_000_000, intensity: .5, confidence: .65, provider: "ollama_local", evidence: ["subjective_local_ollama_rating"] }] };
  const { rerender } = render(<MomentEditingSummary report={{ moment_analysis: analysis, moment_timeline: { items: [{ name: "hook", start_us: 0, end_us: 1_000_000, evidence: ["transcript"] }], warnings: [] } }}/>);
  expect(screen.getByText(/1 efeitos propostos/)).toBeInTheDocument();
  expect(screen.getByText(/1 frases tiveram sua ênfase avaliada pelo Ollama local/)).toBeInTheDocument();
  expect(screen.queryByText(/efeitos aplicados no MP4/)).not.toBeInTheDocument();
  rerender(<MomentEditingSummary report={{ moment_analysis: analysis, moment_render: { applied: [{ operation: 0, name: "hook", provider: "fixed_local_filter" }], skipped: [], time_map: { base_duration_us: 3_000_000, output_duration_us: 3_600_000, spans: [] }, interpolation: { requested: true, applied: false, code: "EXISTING_RIFE_DISABLED" } }, moment_vision: { applied: false, code: "GPU_DISABLED" } }}/>);
  expect(screen.getByText(/1 efeitos aplicados no MP4/)).toBeInTheDocument();
  expect(screen.getByText(/RIFE não foi aplicado/)).toBeInTheDocument();
  expect(screen.getByText(/Nenhuma inferência visual confirmada/)).toBeInTheDocument();
});
