import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { CreativeEffectsPanel } from "../components/creative-effects-panel";

it("submits a manual normalized callout and explains the fixed position", () => {
  const changed = vi.fn();
  render(<CreativeEffectsPanel startUs={0} endUs={10_000_000} value={[]} onChange={changed} disabled={false}/>);
  fireEvent.change(screen.getByLabelText("Efeito"), {target:{value:"callout"}});
  expect(screen.getByText(/não acompanha pessoas ou objetos/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Posição horizontal (%)"), {target:{value:"15"}});
  fireEvent.click(screen.getByRole("button",{name:"Adicionar efeito ao plano"}));
  expect(changed).toHaveBeenCalledWith([expect.objectContaining({name:"callout",region:{x:.15,y:.2,width:.6,height:.3}})]);
});

it("blocks a callout in the caption area and omits its region for other effects", () => {
  const changed = vi.fn();
  render(<CreativeEffectsPanel startUs={0} endUs={10_000_000} value={[]} onChange={changed} disabled={false}/>);
  fireEvent.change(screen.getByLabelText("Efeito"), {target:{value:"callout"}});
  fireEvent.change(screen.getByLabelText("Posição vertical (%)"), {target:{value:"70"}});
  fireEvent.click(screen.getByRole("button",{name:"Adicionar efeito ao plano"}));
  expect(screen.getByRole("alert").textContent).toMatch(/reservados às legendas/);
  expect(changed).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Efeito"), {target:{value:"grain"}});
  fireEvent.click(screen.getByRole("button",{name:"Adicionar efeito ao plano"}));
  expect(changed.mock.calls[0][0][0]).not.toHaveProperty("region");
});
