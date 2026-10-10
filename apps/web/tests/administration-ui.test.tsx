import {fireEvent, render, screen, waitFor, within} from "@testing-library/react";
import {afterEach, expect, it, vi} from "vitest";
import {AdminPanel} from "../components/admin-panel";
import {administrativeDownload, centsLabel} from "../lib/administration";

afterEach(() => vi.unstubAllGlobals());
const owner = "11111111-1111-4111-8111-111111111111";
const project = "22222222-2222-4222-8222-222222222222";
const artifact = "33333333-3333-4333-8333-333333333333";
const user = {id: owner, email: "fixture@example.invalid", role: "user", disabled: false, email_verified: true,
  created_at: "2030-01-01T00:00:00Z", plan: "free", last_seen_at: null, unlimited: false};
const plans = [{id: "free", title: "Free", storage_bytes: 1000, cpu_render_seconds: 900, gpu_seconds: null, generative_jobs: 0, period_days: 90},
  {id: "pro", title: "Pro", storage_bytes: 2000, cpu_render_seconds: 1800, gpu_seconds: 60, generative_jobs: 10, period_days: 30}];
const dashboard = {period_start: "2030-01-01T00:00:00Z", users: 1, active_users: 1, active_subscribers: 0,
  mrr_cents_by_currency: {brl: "9007199254740993.25"}, mrr_unknown_subscriptions: 1, paid_cents_by_currency: {}, refunds_cents_by_currency: {},
  failed_payments: 0, cancellations: 0, churn_rate: null, churn_note: "Histórico insuficiente.", projects: 0, videos: 0, clips: 0, jobs_failed: 0,
  usage: {cpu_render: 200}, estimated_cost_cents: {cpu_render: null, gpu: null}, cost_note: "Estimativas configuradas; não são faturas.",
  consented_daily_visits: 0, funnel: {accounts: 1, project_owners: 0, video_owners: 0, subscribers: 0}, campaigns: {total: 0, queued: 0, opened: 0, clicked: 0, converted: 0}};
function setup(options: {enabled?: boolean; users?: unknown[]; campaigns?: unknown[]; write?: (path: string, body: Record<string, unknown>) => Response; signal?: (signal: AbortSignal | null | undefined) => void} = {}) {
  const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace("/api/backend", ""); options.signal?.(init?.signal);
    if (init?.method && init.method !== "GET") return options.write?.(path, JSON.parse(String(init.body))) || Response.json(user);
    if (path === "/v1/admin/config") return Response.json({enabled: options.enabled ?? true, marketing_enabled: false});
    if (path === "/v1/admin/dashboard") return Response.json(dashboard);
    if (path === "/v1/admin/plans") return Response.json(plans);
    if (path.startsWith("/v1/admin/users?")) return Response.json(path.endsWith("offset=50") ? [] : options.users || [user]);
    if (path.startsWith("/v1/admin/audit?")) return Response.json([]);
    if (path === "/v1/admin/campaigns") return Response.json(options.campaigns || []);
    return Response.json({error: {code: "NOT_FOUND", message: "Rota fictícia ausente"}}, {status: 404});
  });
  vi.stubGlobal("fetch", fetcher); return fetcher;
}

it("does not request privileged data when administration is disabled or unavailable to the account", async () => {
  const fetcher = setup({enabled: false}); render(<AdminPanel/>);
  expect(await screen.findByText(/administração está desativada/)).toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("Criar conta")).toBeNull();
});

it("preserves exact financial cents and explicitly reports unavailable metrics", async () => {
  setup(); render(<AdminPanel/>);
  expect(await screen.findByText("9007199254740993.25 centavos (BRL)")).toBeInTheDocument();
  expect(screen.getByText("Churn: Indisponível")).toBeInTheDocument();
  expect(screen.getByText(/CPU: Não configurado/)).toBeInTheDocument();
  expect(screen.getByText(/Enfileiramento não comprova entrega/)).toBeInTheDocument();
  expect(centsLabel("0.333333333333333333" , "usd")).toBe("0.333333333333333333 centavos (USD)");
});

it("requires an explicit audit reason and sends only the selected account mutation", async () => {
  const fetcher = setup(); render(<AdminPanel/>);
  fireEvent.click(await screen.findByRole("button", {name: `Selecionar ${user.email}`}));
  const selected = screen.getByRole("heading", {name: `Conta selecionada: ${user.email}`}).closest("section")!;
  const block = within(selected).getByRole("button", {name: "Bloquear conta"}); expect(block).toBeDisabled();
  fireEvent.change(within(selected).getByLabelText("Justificativa para auditoria"), {target: {value: "Suporte autorizado pelo titular"}});
  fireEvent.click(block); expect(await screen.findByText(/Ação concluída e registrada/)).toBeInTheDocument();
  const [url, init] = fetcher.mock.calls.find(([, request]) => request?.method === "PATCH")!;
  expect(String(url)).toBe(`/api/backend/v1/admin/users/${owner}`);
  expect(JSON.parse(String(init?.body))).toEqual({disabled: true, reason: "Suporte autorizado pelo titular"});
});

it("shows the server rejection instead of claiming success for a billing-managed grant", async () => {
  const fetcher = setup({write: () => Response.json({error: {code: "BILLING_MANAGED_PLAN", message: "Use o fluxo de cobrança."}}, {status: 409})});
  render(<AdminPanel/>); fireEvent.click(await screen.findByRole("button", {name: `Selecionar ${user.email}`}));
  const selected = screen.getByRole("heading", {name: `Conta selecionada: ${user.email}`}).closest("section")!;
  fireEvent.change(within(selected).getByLabelText("Justificativa para auditoria"), {target: {value: "Alteração solicitada pelo usuário"}});
  fireEvent.click(within(selected).getByRole("button", {name: "Conceder plano"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("Use o fluxo de cobrança.");
  expect(screen.queryByText(/Ação concluída e registrada/)).toBeNull();
  const [, init] = fetcher.mock.calls.find(([, request]) => request?.method === "POST")!;
  expect(JSON.parse(String(init?.body))).toEqual({plan: "free", reason: "Alteração solicitada pelo usuário"});
});

it("separates inheriting a plan quota from setting an explicit individual zero", async () => {
  const fetcher = setup(); render(<AdminPanel/>); fireEvent.click(await screen.findByRole("button", {name: `Selecionar ${user.email}`}));
  const selected = screen.getByRole("heading", {name: `Conta selecionada: ${user.email}`}).closest("section")!;
  fireEvent.change(within(selected).getByLabelText("Justificativa para auditoria"), {target: {value: "Limites individuais acordados"}});
  fireEvent.click(within(selected).getByLabelText("Substituir limites individuais da conta"));
  fireEvent.change(within(selected).getByLabelText("Gerações por período da conta"), {target: {value: "0"}});
  fireEvent.click(within(selected).getByRole("button", {name: "Conceder plano"}));
  await screen.findByText(/Ação concluída e registrada/);
  const [, init] = fetcher.mock.calls.find(([, request]) => request?.method === "POST")!;
  expect(JSON.parse(String(init?.body))).toMatchObject({storage_bytes: null, cpu_render_seconds: null, gpu_seconds: null, generative_jobs: 0});
});

it("paginates bounded administrative lists and clears the previously selected account", async () => {
  const fetcher = setup({users: Array.from({length: 50}, (_, i) => ({...user, id: `${owner}-${i}`, email: `fixture-${i}@example.invalid`}))});
  render(<AdminPanel/>); fireEvent.click(await screen.findByRole("button", {name: "Selecionar fixture-0@example.invalid"}));
  fireEvent.click(screen.getByRole("button", {name: "Próxima · contas"}));
  expect(await screen.findByText("Nenhuma conta nesta página.")).toBeInTheDocument();
  expect(screen.queryByRole("heading", {name: /Conta selecionada:/})).toBeNull();
  expect(fetcher.mock.calls.some(([url]) => String(url).endsWith("/v1/admin/users?limit=50&offset=50"))).toBe(true);
  expect(screen.getByRole("button", {name: "Próxima · contas"})).toBeDisabled();
});

it("retains a plan's actual quota period when changing its title", async () => {
  const fetcher = setup(); render(<AdminPanel/>); await screen.findByText("Visão geral");
  fireEvent.click(screen.getByText("Configurar limites dos planos"));
  fireEvent.change(screen.getByLabelText("Plano existente"), {target: {value: "free"}});
  expect(screen.getByLabelText("Período da quota (dias)")).toHaveValue(90);
  fireEvent.change(screen.getByLabelText("Nome do plano"), {target: {value: "Gratuito"}});
  const form = screen.getByLabelText("Nome do plano").closest("form")!;
  fireEvent.change(within(form).getByLabelText("Justificativa para auditoria"), {target: {value: "Renomear plano para compreensão"}});
  fireEvent.click(screen.getByRole("button", {name: "Salvar configuração do plano"})); await screen.findByText(/Ação concluída e registrada/);
  const [url, init] = fetcher.mock.calls.find(([, request]) => request?.method === "PUT")!;
  expect(String(url)).toBe("/api/backend/v1/admin/plans/free");
  expect(JSON.parse(String(init?.body))).toMatchObject({period_days: 90, storage_bytes: 1000, generative_jobs: 0, gpu_seconds: null});
});

it("creates an unverified account only on explicit submission and clears the password", async () => {
  const fetcher = setup(); render(<AdminPanel/>); await screen.findByText("Visão geral"); fireEvent.click(screen.getByText("Criar conta"));
  fireEvent.change(screen.getByLabelText("E-mail da nova conta"), {target: {value: "new-fixture@example.invalid"}});
  fireEvent.change(screen.getByLabelText("Senha inicial"), {target: {value: "Fictional-Password-123"}});
  const form = screen.getByLabelText("Senha inicial").closest("form")!;
  fireEvent.change(within(form).getByLabelText("Justificativa para auditoria"), {target: {value: "Convite autorizado para teste"}});
  fireEvent.click(screen.getByRole("button", {name: "Criar conta sem confirmação automática"})); await screen.findByText(/Ação concluída e registrada/);
  expect(screen.getByLabelText("Senha inicial")).toHaveValue("");
  const [, init] = fetcher.mock.calls.find(([, request]) => request?.method === "POST")!;
  expect(JSON.parse(String(init?.body))).toEqual({email: "new-fixture@example.invalid", password: "Fictional-Password-123", role: "user", plan: "free", reason: "Convite autorizado para teste"});
  expect(screen.queryByText("Fictional-Password-123")).toBeNull();
});

it("keeps a campaign inactive by default and saves the closed fields only after a reason", async () => {
  const fetcher = setup(); render(<AdminPanel/>); await screen.findByText("Visão geral"); fireEvent.click(screen.getByText("Campanhas de retorno"));
  expect(screen.getByLabelText("Habilitar esta campanha")).not.toBeChecked();
  expect(screen.getByRole("button", {name: "Salvar campanha"})).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Nome da campanha"), {target: {value: "Retorno fictício"}});
  const form = screen.getByLabelText("Nome da campanha").closest("form")!;
  fireEvent.change(within(form).getByLabelText("Justificativa para auditoria"), {target: {value: "Configurar campanha sem ativar envio"}});
  fireEvent.click(screen.getByRole("button", {name: "Salvar campanha"})); await screen.findByText(/Ação concluída e registrada/);
  const [url, init] = fetcher.mock.calls.find(([, request]) => request?.method === "POST")!;
  expect(String(url)).toBe("/api/backend/v1/admin/campaigns");
  expect(JSON.parse(String(init?.body))).toMatchObject({enabled: false, inactivity_days: 14, discount_percent: 30, validity_days: 7});
});

it("keeps project inspection in the administrative namespace with its reason and rejects unsafe signed URLs", async () => {
  const fetcher = setup({write: (path) => path.endsWith("/projects") ? Response.json([{id: project, title: "Projeto fictício", created_at: "2030-01-01T00:00:00Z"}])
    : path.endsWith("/clips") ? Response.json([{id: project, revision: 2, document: {text: "<script>fixture</script>"}, artifacts: [{id: artifact, mime_type: "video/mp4", kind: "render"}]}]) : Response.json({url: "javascript:alert(1)"})});
  render(<AdminPanel/>); fireEvent.click(await screen.findByRole("button", {name: `Selecionar ${user.email}`}));
  const selected = screen.getByRole("heading", {name: `Conta selecionada: ${user.email}`}).closest("section")!;
  fireEvent.change(within(selected).getByLabelText("Justificativa para auditoria"), {target: {value: "Suporte à exportação autorizado"}});
  fireEvent.click(within(selected).getByRole("button", {name: "Consultar projetos com justificativa"}));
  fireEvent.click(await screen.findByRole("button", {name: "Consultar cortes de Projeto fictício"}));
  fireEvent.click(await screen.findByText(/Corte 22222222/));
  expect(screen.getByText(/<script>fixture<\/script>/)).toBeInTheDocument();
  expect(document.querySelector("script")).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: "Preparar download de render"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("endereço de download não foi reconhecido");
  expect(fetcher.mock.calls.filter(([, init]) => init?.method === "POST").every(([, init]) => JSON.parse(String(init?.body)).reason === "Suporte à exportação autorizado")).toBe(true);
  expect(screen.queryByRole("link", {name: "Baixar arquivo autorizado"})).toBeNull();
  expect(administrativeDownload(`/v1/storage/downloads/${"a".repeat(60)}`)).toBe(`/api/backend/v1/storage/downloads/${"a".repeat(60)}`);
  expect(administrativeDownload("https://user:password@example.invalid/file")).toBeNull();
  expect(administrativeDownload("//hostile.example.invalid/file")).toBeNull();
});

it("does not post read-only server timestamps when updating an existing campaign", async () => {
  const fetcher = setup({campaigns: [{id: project, title: "Campanha existente", subject: "Assunto fictício", body: "Uma oferta de {discount}% para {code}.", enabled: false,
    inactivity_days: 20, discount_percent: 15, validity_days: 4, created_at: "2030-01-01", updated_at: "2030-01-01"}]});
  render(<AdminPanel/>); await screen.findByText("Visão geral"); fireEvent.click(screen.getByText("Campanhas de retorno"));
  fireEvent.change(screen.getByLabelText("Campanha"), {target: {value: project}});
  const form = screen.getByLabelText("Nome da campanha").closest("form")!;
  fireEvent.change(within(form).getByLabelText("Justificativa para auditoria"), {target: {value: "Ajustar campanha já existente"}});
  fireEvent.click(screen.getByRole("button", {name: "Salvar campanha"})); await screen.findByText(/Ação concluída e registrada/);
  const [, init] = fetcher.mock.calls.find(([, request]) => request?.method === "PUT")!;
  expect(JSON.parse(String(init?.body))).toEqual({title: "Campanha existente", subject: "Assunto fictício", body: "Uma oferta de {discount}% para {code}.", enabled: false,
    inactivity_days: 20, discount_percent: 15, validity_days: 4, reason: "Ajustar campanha já existente"});
});

it("aborts pending administrative reads when leaving the panel", async () => {
  let signal: AbortSignal | null | undefined;
  vi.stubGlobal("fetch", vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {signal = init?.signal; return new Promise<Response>(() => {});}));
  const view = render(<AdminPanel/>); expect(signal?.aborted).toBe(false); view.unmount(); expect(signal?.aborted).toBe(true);
});
