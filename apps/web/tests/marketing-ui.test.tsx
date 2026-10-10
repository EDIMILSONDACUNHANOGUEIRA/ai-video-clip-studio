import {StrictMode} from "react";
import {fireEvent, render, screen, waitFor} from "@testing-library/react";
import {afterEach, expect, it, vi} from "vitest";
import {MarketingPreferences} from "../components/marketing-preferences";
import {OfferPage, UnsubscribePage} from "../components/marketing-links";

afterEach(() => {vi.unstubAllGlobals(); window.history.replaceState(null, "", "/");});
const offer = "99999999-9999-4999-8999-999999999999", capability = "a".repeat(64), opened = "b".repeat(64);
it("keeps email and metrics independently off until explicitly changed", async () => {
  const fetcher = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => Response.json(init?.method === "PUT"
    ? JSON.parse(String(init.body)) : {email_consent: false, analytics_consent: false})); vi.stubGlobal("fetch", fetcher);
  render(<MarketingPreferences/>);
  const email = await screen.findByLabelText("Receber ofertas e lembretes por e-mail"); await waitFor(() => expect(email).toBeEnabled());
  expect(email).not.toBeChecked(); expect(screen.getByLabelText("Permitir métricas de visitas e interação com campanhas")).not.toBeChecked();
  fireEvent.click(email); fireEvent.click(screen.getByRole("button", {name: "Salvar preferências"}));
  expect(await screen.findByRole("status")).toHaveTextContent("Preferências salvas");
  const [, init] = fetcher.mock.calls.find(([, request]) => request?.method === "PUT")!;
  expect(JSON.parse(String(init?.body))).toEqual({email_consent: true, analytics_consent: false});
  expect(fetcher.mock.calls.some(([url]) => String(url).includes("visit"))).toBe(false);
});
it("shows consent save failures without claiming a choice was saved", async () => {
  vi.stubGlobal("fetch", vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => init?.method === "PUT"
    ? Response.json({error: {message: "Fixture indisponível"}}, {status: 503}) : Response.json({email_consent: false, analytics_consent: false})));
  render(<MarketingPreferences/>); const save = screen.getByRole("button", {name: "Salvar preferências"}); await waitFor(() => expect(save).toBeEnabled());
  fireEvent.click(save); expect(await screen.findByRole("alert")).toHaveTextContent("Fixture indisponível");
  expect(screen.queryByText("Preferências salvas.")).toBeNull();
});
it("clears offer secrets from the URL and retains them through StrictMode effect replay", async () => {
  window.history.replaceState(null, "", `/oferta#offer=${offer}&token=${capability}&open=${opened}`);
  const fetcher = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => Response.json(String(input).endsWith("/click") ? {promotion_id: "promo_FIXTURE", coupon: "TEST30", destination: "/planos"} : {recorded: false})); vi.stubGlobal("fetch", fetcher);
  render(<StrictMode><OfferPage/></StrictMode>); expect(window.location.hash).toBe("");
  fireEvent.click(await screen.findByRole("button", {name: "Consultar meu cupom"}));
  const link = await screen.findByRole("link", {name: "Ver planos com este cupom"}); expect(link).toHaveAttribute("href", "/planos#promotion=promo_FIXTURE");
  const [url, init] = fetcher.mock.calls.find(([path]) => String(path).endsWith("/click"))!;
  expect(String(url)).toBe(`/api/backend/v1/marketing/offers/${offer}/click`);
  expect(JSON.parse(String((init as RequestInit).body))).toEqual({token: capability});
  expect(fetcher.mock.calls.every(([url]) => !String(url).includes(capability) && !String(url).includes(opened))).toBe(true);
  expect(document.body.textContent).not.toContain(capability);
});
it("requires a button click to unsubscribe and uses a body capability even after StrictMode replay", async () => {
  window.history.replaceState(null, "", `/descadastrar#offer=${offer}&token=${capability}`);
  const fetcher = vi.fn(async () => Response.json({unsubscribed: true})); vi.stubGlobal("fetch", fetcher);
  render(<StrictMode><UnsubscribePage/></StrictMode>);
  expect(fetcher).not.toHaveBeenCalled(); expect(window.location.hash).toBe("");
  fireEvent.click(screen.getByRole("button", {name: "Parar de receber ofertas"}));
  expect(await screen.findByRole("status")).toHaveTextContent("Você não receberá mais ofertas");
  expect(fetcher).toHaveBeenCalledOnce();
  const [url, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toBe("/api/backend/v1/marketing/unsubscribe"); expect(init.method).toBe("POST");
  expect(JSON.parse(String(init.body))).toEqual({offer_id: offer, token: capability});
  expect(screen.queryByRole("button", {name: "Parar de receber ofertas"})).toBeNull();
});
it("rejects malformed fragments locally and never sends their values", async () => {
  window.history.replaceState(null, "", `/oferta#offer=${offer}&token=%3Cscript%3E`);
  const fetcher = vi.fn(); vi.stubGlobal("fetch", fetcher); render(<OfferPage/>);
  expect(await screen.findByRole("alert")).toHaveTextContent("link está incompleto ou inválido");
  expect(screen.getByRole("button", {name: "Consultar meu cupom"})).toBeDisabled(); expect(fetcher).not.toHaveBeenCalled();
  expect(window.location.hash).toBe("");
});
it("does not expose or navigate to a destination outside the closed checkout route", async () => {
  window.history.replaceState(null, "", `/oferta#offer=${offer}&token=${capability}`);
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({promotion_id: "promo_FIXTURE", coupon: "TEST30", destination: "https://hostile.example.invalid"})));
  render(<OfferPage/>); fireEvent.click(await screen.findByRole("button", {name: "Consultar meu cupom"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("oferta recebida não foi reconhecida");
  expect(screen.queryByRole("link", {name: "Ver planos com este cupom"})).toBeNull();
});
it("explains expiry and leaves regular plans available", async () => {
  window.history.replaceState(null, "", `/oferta#offer=${offer}&token=${capability}`);
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({error: {code: "OFFER_EXPIRED", message: "Expired"}}, {status: 410})));
  render(<OfferPage/>); fireEvent.click(await screen.findByRole("button", {name: "Consultar meu cupom"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Esta oferta expirou");
  expect(screen.getByRole("link", {name: "Ver planos sem cupom"})).toHaveAttribute("href", "/planos");
});
