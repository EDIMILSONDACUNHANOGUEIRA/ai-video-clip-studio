import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { BillingPanel } from "../components/billing-panel";

afterEach(() => {vi.unstubAllGlobals(); window.history.replaceState(null, "", "/");});

function routes(billing: unknown, retention: unknown, write?: (path: string, body: unknown) => Response) {
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace("/api/backend", "");
    if (init?.method === "POST") return write?.(path, init.body ? JSON.parse(String(init.body)) : null)
      || Response.json({error: {message: "Ação não configurada"}}, {status: 409});
    if (path === "/v1/billing") return Response.json(billing);
    if (path === "/v1/retention") return Response.json(retention);
    return Response.json({error: {message: "Rota não configurada"}}, {status: 404});
  });
  vi.stubGlobal("fetch", fetcher);
  return fetcher;
}

const free = {enabled: true, test_mode: true, plan: "free", status: "free", has_subscription: false,
  cancel_at_period_end: false, period_end: null, plans: [{id: "pro", configured: true}, {id: "studio", configured: false}]};
const files = {enabled: false, source_hours: 48, edit_days: 7, objects: []};

it("keeps unconfigured prices and local retention disabled without inventing amounts", async () => {
  routes({...free, enabled: false}, files);
  render(<BillingPanel/>);
  expect(await screen.findByText(/Pagamentos ainda não ativados/)).toBeInTheDocument();
  expect(screen.getByText(/expiração automática está desativada/)).toBeInTheDocument();
  expect(screen.queryByRole("button", {name: /Escolher Pro/})).toBeNull();
  expect(screen.queryByText(/R\$/)).toBeNull();
});

it("shows failed requests and sends only configured plan and an opaque command id", async () => {
  const fetcher = routes(free, files, () => Response.json({error: {message: "Provedor indisponível"}}, {status: 503}));
  render(<BillingPanel/>);
  fireEvent.click(await screen.findByRole("button", {name: "Escolher Pro"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Provedor indisponível");
  const [, request] = fetcher.mock.calls.find(([, init]) => init?.method === "POST")!;
  expect(JSON.parse(String(request?.body))).toEqual({plan: "pro", command_id: expect.any(String)});
  expect(screen.getByRole("button", {name: /Escolher Studio/})).toBeDisabled();
});

it("rejects a hosted checkout redirect outside Stripe", async () => {
  routes(free, files, () => Response.json({url: "https://hostile.example.invalid/checkout"}));
  render(<BillingPanel/>);
  fireEvent.click(await screen.findByRole("button", {name: "Escolher Pro"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("não foi reconhecido");
});

it("reuses the same command when an action response fails and the owner retries", async () => {
  const fetcher = routes(free, files, () => Response.json({error: {message: "Resposta perdida"}}, {status: 503}));
  render(<BillingPanel/>);
  fireEvent.click(await screen.findByRole("button", {name: "Escolher Pro"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Resposta perdida");
  await waitFor(() => expect(screen.getByRole("button", {name: "Escolher Pro"})).toBeEnabled());
  fireEvent.click(screen.getByRole("button", {name: "Escolher Pro"}));
  await waitFor(() => expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(2));
  const commands = fetcher.mock.calls.filter(([, init]) => init?.method === "POST")
    .map(([, init]) => JSON.parse(String(init?.body)).command_id);
  expect(commands[0]).toBe(commands[1]);
});

it("rejects credential-bearing checkout redirects even on the expected host", async () => {
  routes(free, files, () => Response.json({url: "https://misleading@checkout.stripe.com/checkout"}));
  render(<BillingPanel/>);
  fireEvent.click(await screen.findByRole("button", {name: "Escolher Pro"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("não foi reconhecido");
});

it("keeps cancellation available for a past-due subscription despite free entitlement", async () => {
  const fetcher = routes({...free, status: "past_due", has_subscription: true}, files,
    () => Response.json({cancel_at_period_end: true}));
  render(<BillingPanel/>);
  const cancel = await screen.findByRole("button", {name: "Cancelar renovação"});
  expect(cancel).toBeEnabled();
  fireEvent.click(cancel);
  await waitFor(() => expect(fetcher.mock.calls.some(([url, init]) => String(url).endsWith("/v1/billing/cancel") && init?.method === "POST")).toBe(true));
});

it("renders deadlines and prepares a bounded native streaming download", async () => {
  const project = "88888888-8888-4888-8888-888888888888";
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  routes(free, {...files, enabled: true, objects: [{id: "a", project_id: project, resource_id: "v", kind: "source",
    expires_at: "2030-01-01T00:00:00Z", remaining_hours: 47, bytes: 10}]},
    () => Response.json({url: "/v1/retention/bundles/A_VALID_SIGNED_TOKEN", expires_at: 123}));
  render(<BillingPanel/>);
  fireEvent.click(await screen.findByRole("button", {name: "Baixar tudo · projeto 1"}));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  expect(screen.getByText(/expira em 2 dia/)).toBeInTheDocument();
  expect(await screen.findByRole("status")).toHaveTextContent("Download iniciado");
  click.mockRestore();
});

it("clears the promotion fragment and applies its opaque id only at hosted checkout", async () => {
  window.history.replaceState(null, "", "/planos#promotion=promo_FICTITIOUS");
  const fetcher = routes(free, files, () => Response.json({error: {message: "Fixture interrompe navegação"}}, {status: 409}));
  render(<BillingPanel/>);
  expect(await screen.findByText(/Cupom de retorno selecionado/)).toBeInTheDocument();
  expect(window.location.hash).toBe("");
  fireEvent.click(await screen.findByRole("button", {name: "Escolher Pro"}));
  await screen.findByRole("alert");
  const [, request] = fetcher.mock.calls.find(([, init]) => init?.method === "POST")!;
  expect(JSON.parse(String(request?.body))).toMatchObject({promotion_id: "promo_FICTITIOUS", plan: "pro"});
  fireEvent.click(screen.getByRole("button", {name: "Continuar sem cupom"}));
  expect(screen.queryByText(/Cupom de retorno selecionado/)).toBeNull();
});

it("refuses malformed promotion fragments before posting any billing action", async () => {
  window.history.replaceState(null, "", "/planos#promotion=%3Cscript%3E");
  const fetcher = routes(free, files);
  render(<BillingPanel/>);
  expect(await screen.findByRole("alert")).toHaveTextContent("cupom recebido não foi reconhecido");
  expect(window.location.hash).toBe("");
  expect(fetcher.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
});
