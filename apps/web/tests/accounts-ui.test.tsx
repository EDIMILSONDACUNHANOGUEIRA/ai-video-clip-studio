import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ConfirmEmail, ConfirmNewEmail, ResetPassword } from "../components/account-links";
import { AccountDialog, VerifyEmailBanner } from "../components/account-dialog";
import { ClipCard } from "../components/clip-card";
import { Login } from "../components/login";
import { api, externalUrl, forgetSession } from "../lib/api";
import type { Clip } from "../lib/types";
import { document as revision } from "./fixtures";

const TOKEN = "A".repeat(20) + "b-_" + "9".repeat(20);
const CSRF = "c".repeat(43);

afterEach(() => {vi.unstubAllGlobals(); delete window.turnstile; window.history.replaceState(null, "", "/");});
beforeEach(() => forgetSession());

function routes(handlers: Record<string, (init?: RequestInit) => unknown>) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input).replace("/api/backend", "");
    const handler = handlers[`${init?.method ?? "GET"} ${path}`];
    if (!handler) return Response.json({error: {code: "UNEXPECTED"}}, {status: 500});
    const value = handler(init);
    return value instanceof Response ? value : Response.json(value);
  });
}
const sentHeader = (fetcher: ReturnType<typeof routes>, call: number) => new Headers(fetcher.mock.calls[call][1]?.headers).get("x-csrf-token");

it("sends the session's CSRF token on writes, refreshes it once when refused and forgets it on sign-out", async () => {
  let refusals = 1;
  const fetcher = routes({
    "POST /v1/auth/login": () => ({authenticated: true, csrf_token: CSRF}),
    "GET /v1/projects": () => [],
    "POST /v1/projects": () => refusals-- > 0 ? Response.json({error: {code: "CSRF_INVALID"}}, {status: 403}) : {id: "p"},
    "GET /v1/auth/csrf": () => ({csrf_token: "d".repeat(43)}),
    "DELETE /v1/auth/session": () => new Response(null, {status: 204}),
  });
  vi.stubGlobal("fetch", fetcher);
  await api("/v1/auth/login", {method: "POST", body: "{}"});
  await api("/v1/projects");
  expect(sentHeader(fetcher, 1)).toBeNull();  // reads never carry it
  await expect(api("/v1/projects", {method: "POST", body: "{}"})).resolves.toEqual({id: "p"});
  expect(sentHeader(fetcher, 2)).toBe(CSRF);
  expect(String(fetcher.mock.calls[3][0])).toContain("/v1/auth/csrf");
  expect(sentHeader(fetcher, 4)).toBe("d".repeat(43));
  await api("/v1/auth/session", {method: "DELETE"});
  refusals = 5;
  await expect(api("/v1/projects", {method: "POST", body: "{}"})).rejects.toMatchObject({code: "CSRF_INVALID"});
  expect(sentHeader(fetcher, 6)).toBeNull();  // the token left with the session
});

it("asks for a reset link with the same message for every email", async () => {
  const fetcher = routes({
    "GET /v1/auth/config": () => ({deployment_mode: "cloud", login: "password", registration: true, password_reset: true, captcha: null}),
    "POST /v1/auth/password/forgot": () => ({queued: true, message: "Se houver uma conta com este e-mail, enviamos um link."}),
  });
  vi.stubGlobal("fetch", fetcher);
  render(<Login onEntered={vi.fn()}/>);
  fireEvent.click(await screen.findByRole("button", {name: "Esqueci minha senha"}));
  expect(screen.getByRole("heading", {name: "Redefinir a senha"})).toBeInTheDocument();
  expect(screen.queryByLabelText("Senha")).toBeNull();
  fireEvent.change(screen.getByLabelText("E-mail"), {target: {value: "ana@exemplo.com"}});
  fireEvent.click(screen.getByRole("button", {name: "Enviar link"}));
  expect(await screen.findByRole("status")).toHaveTextContent("Se houver uma conta com este e-mail");
  const [, init] = fetcher.mock.calls.find(([url]) => String(url).endsWith("/v1/auth/password/forgot"))!;
  expect(JSON.parse(init!.body as string)).toEqual({email: "ana@exemplo.com"});
  fireEvent.click(screen.getByRole("button", {name: "Voltar para a entrada"}));
  expect(screen.getByRole("heading", {name: "Entre na sua conta"})).toBeInTheDocument();
});

it("waits for the Turnstile answer before registering and sends it once", async () => {
  let solve: (token: string) => void = () => undefined;
  const render_ = vi.fn((_element: HTMLElement, options: {callback: (token: string) => void}) => {solve = options.callback; return "w1";});
  window.turnstile = {render: render_, remove: vi.fn()};
  const fetcher = routes({
    "GET /v1/auth/config": () => ({deployment_mode: "cloud", login: "password", registration: true, password_reset: true,
      captcha: {provider: "turnstile", site_key: "site-key"}}),
    "POST /v1/auth/register": () => ({authenticated: true, csrf_token: CSRF, email_verified: false}),
  });
  vi.stubGlobal("fetch", fetcher);
  const entered = vi.fn(async () => {});
  render(<Login onEntered={entered}/>);
  fireEvent.click(await screen.findByRole("button", {name: "Criar uma conta"}));
  await waitFor(() => expect(render_).toHaveBeenCalled());
  expect(render_.mock.calls[0][1]).toMatchObject({sitekey: "site-key", action: "register"});
  fireEvent.change(screen.getByLabelText("E-mail"), {target: {value: "novo@exemplo.com"}});
  fireEvent.change(screen.getByLabelText("Senha"), {target: {value: "uma senha longa e única"}});
  const submit = screen.getByRole("button", {name: "Criar conta"});
  expect(submit).toBeDisabled();
  act(() => solve("turnstile-answer"));
  expect(submit).toBeDisabled();  // the Terms and the Privacy Policy must be accepted too
  for (const link of screen.getAllByRole("link", {name: "Termos de Uso"})) expect(link).toHaveAttribute("href", "/termos");
  fireEvent.click(screen.getByRole("checkbox"));
  expect(submit).toBeEnabled();
  fireEvent.click(submit);
  await waitFor(() => expect(entered).toHaveBeenCalled());
  const [, init] = fetcher.mock.calls.find(([url]) => String(url).endsWith("/v1/auth/register"))!;
  expect(JSON.parse(init!.body as string)).toEqual({email: "novo@exemplo.com", password: "uma senha longa e única",
    accept_terms: true, captcha: "turnstile-answer"});
});

it("confirms the email from the link and removes the token from the address bar", async () => {
  window.history.replaceState(null, "", `/conta/confirmar#token=${TOKEN}`);
  const fetcher = routes({"POST /v1/auth/email/verify": () => ({verified: true})});
  vi.stubGlobal("fetch", fetcher);
  render(<ConfirmEmail/>);
  expect(await screen.findByText(/E-mail confirmado/)).toBeInTheDocument();
  expect(window.location.hash).toBe("");
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string)).toEqual({token: TOKEN});
});

it("explains an incomplete link without calling the API", async () => {
  window.history.replaceState(null, "", "/conta/confirmar#token=curto");
  const fetcher = routes({});
  vi.stubGlobal("fetch", fetcher);
  render(<ConfirmEmail/>);
  expect(await screen.findByRole("alert")).toHaveTextContent("Este link está incompleto");
  expect(fetcher).not.toHaveBeenCalled();
});

it("sets a new password only when both fields match", async () => {
  window.history.replaceState(null, "", `/conta/redefinir#token=${TOKEN}`);
  const fetcher = routes({"POST /v1/auth/password/reset": () => ({reset: true})});
  vi.stubGlobal("fetch", fetcher);
  render(<ResetPassword/>);
  fireEvent.change(await screen.findByLabelText("Nova senha"), {target: {value: "outra senha bem comprida"}});
  fireEvent.change(screen.getByLabelText("Repita a nova senha"), {target: {value: "outra senha diferente!"}});
  fireEvent.click(screen.getByRole("button", {name: "Salvar nova senha"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("As duas senhas não são iguais.");
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("Nova senha"), {target: {value: "outra senha bem comprida"}});
  fireEvent.change(screen.getByLabelText("Repita a nova senha"), {target: {value: "outra senha bem comprida"}});
  fireEvent.click(screen.getByRole("button", {name: "Salvar nova senha"}));
  expect(await screen.findByRole("heading", {name: "Senha alterada"})).toBeInTheDocument();
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string)).toEqual({token: TOKEN, password: "outra senha bem comprida"});
});

it("changes the email only after the person presses the button on the link page", async () => {
  window.history.replaceState(null, "", `/conta/novo-email#token=${TOKEN}`);
  const fetcher = routes({"POST /v1/auth/email/confirm-change": () => ({changed: true})});
  vi.stubGlobal("fetch", fetcher);
  render(<ConfirmNewEmail/>);
  const button = await screen.findByRole("button", {name: "Confirmar novo e-mail"});
  expect(fetcher).not.toHaveBeenCalled();  // a link scanner opening the page changes nothing
  fireEvent.click(button);
  expect(await screen.findByRole("heading", {name: "E-mail alterado"})).toBeInTheDocument();
});

it("lets an unconfirmed account ask for a new link", async () => {
  const fetcher = routes({"POST /v1/auth/email/resend": () => ({verified: false, queued: true})});
  vi.stubGlobal("fetch", fetcher);
  render(<VerifyEmailBanner email="nina@exemplo.com"/>);
  expect(screen.getByRole("status")).toHaveTextContent("Confirme seu e-mail para começar");
  fireEvent.click(screen.getByRole("button", {name: "Reenviar e-mail"}));
  expect(await screen.findByText("Enviamos um novo link.")).toBeInTheDocument();
});

it("changes the password and asks the new email to be confirmed from the account dialog", async () => {
  const fetcher = routes({
    "GET /v1/account/usage": () => ({plan: {id: "free", title: "Gratuito"}, period: {start: null, end: null},
      limits: {storage_bytes: null, cpu_render_seconds: null, gpu_seconds: null, generative_jobs: null},
      used: {storage_bytes: 0, cpu_render_seconds: 0, gpu_seconds: 0, generative_jobs: 0}, enforced: true}),
    "POST /v1/account/password": () => ({changed: true, csrf_token: CSRF}),
    "POST /v1/account/email": () => ({queued: true, message: "Se o endereço puder ser usado, enviamos um link de confirmação para ele."}),
  });
  vi.stubGlobal("fetch", fetcher);
  render(<AccountDialog account={{id: "u", email: "ana@exemplo.com", role: "user", deployment_mode: "cloud", email_verified: true}} onClose={vi.fn()}/>);
  fireEvent.change(screen.getByLabelText("Senha atual", {selector: "#account-current"}), {target: {value: "uma senha longa e única"}});
  fireEvent.change(screen.getByLabelText("Nova senha"), {target: {value: "outra senha bem comprida"}});
  fireEvent.change(screen.getByLabelText("Repita a nova senha"), {target: {value: "outra senha bem comprida"}});
  fireEvent.click(screen.getByRole("button", {name: "Salvar nova senha"}));
  expect(await screen.findByText(/Senha alterada/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Novo e-mail"), {target: {value: "novo@exemplo.com"}});
  fireEvent.change(screen.getByLabelText("Senha atual", {selector: "#account-email-password"}), {target: {value: "uma senha longa e única"}});
  fireEvent.click(screen.getByRole("button", {name: "Enviar link de confirmação"}));
  expect(await screen.findByText(/Se o endereço puder ser usado/)).toBeInTheDocument();
  const [, init] = fetcher.mock.calls.find(([url]) => String(url).endsWith("/v1/account/email"))!;
  expect(JSON.parse(init!.body as string)).toEqual({current_password: "uma senha longa e única", new_email: "novo@exemplo.com"});
});

it("shows hostile titles as text and never follows script links", () => {
  // Titles, hooks and reasons can come from the local AI or from the transcript: untrusted text.
  const payload = "<img src=x onerror=alert(1)><script>alert(2)</script>";
  const id = "11111111-1111-4111-8111-111111111111";
  const clip: Clip = {id, project_id: id, job_id: id, revision: 1, revision_id: id, source_duration_us: 30_000_000, score: 70,
    coverage: .7, reasons: [payload], score_scope: "original_selection", document: revision, artifacts: [],
    producer: {version: "v1", topic: payload, title: payload, hook: payload, hashtags: ["#ok"], reason: payload,
      score_label: "Potencial editorial", deterministic_score: 60, rubric: {}}};
  const {container} = render(<ClipCard clip={clip} index={0} onEdit={vi.fn()}/>);
  expect(container.querySelector("img[src='x'], script")).toBeNull();
  expect(container).toHaveTextContent(payload);
  for (const value of ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,<script>", "vbscript:x", "https://user:pw@exemplo.com", 42, null]) {
    expect(externalUrl(value)).toBeUndefined();
  }
  expect(externalUrl("https://creativecommons.org/licenses/by/4.0/")).toBe("https://creativecommons.org/licenses/by/4.0/");
});

it("downloads the account data and deletes the account only after the password and the word", async () => {
  const usage = {plan: {id: "free", title: "Gratuito"}, period: {start: null, end: null},
    limits: {storage_bytes: null, cpu_render_seconds: null, gpu_seconds: null, generative_jobs: null},
    used: {storage_bytes: 0, cpu_render_seconds: 0, gpu_seconds: 0, generative_jobs: 0}, enforced: true};
  const fetcher = routes({
    "GET /v1/account/usage": () => usage,
    "GET /v1/account/export": () => ({format: "clipstudio-account-export-v1", projects: []}),
    "POST /v1/account/deletion": () => Response.json({scheduled: true, message: "Sua conta foi desativada."}, {status: 202}),
  });
  vi.stubGlobal("fetch", fetcher);
  const created = vi.fn(() => "blob:fixture"), revoked = vi.fn();
  vi.stubGlobal("URL", Object.assign(URL, {createObjectURL: created, revokeObjectURL: revoked}));
  const deleted = vi.fn();
  render(<AccountDialog account={{id: "u", email: "ana@exemplo.com", role: "user", deployment_mode: "cloud", email_verified: true}}
    onClose={vi.fn()} onDeleted={deleted}/>);
  fireEvent.click(screen.getByRole("button", {name: "Baixar meus dados"}));
  expect(await screen.findByText("Arquivo com os seus dados baixado.")).toBeInTheDocument();
  expect(created).toHaveBeenCalledTimes(1);
  const remove = screen.getByRole("button", {name: "Excluir minha conta"});
  fireEvent.change(screen.getByLabelText("Senha atual", {selector: "#account-delete-password"}), {target: {value: "uma senha longa e única"}});
  fireEvent.change(screen.getByLabelText("Digite EXCLUIR para confirmar"), {target: {value: "excluir"}});
  expect(remove).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Digite EXCLUIR para confirmar"), {target: {value: "EXCLUIR"}});
  fireEvent.click(remove);
  await waitFor(() => expect(deleted).toHaveBeenCalledWith("Sua conta foi desativada."));
  const [, init] = fetcher.mock.calls.find(([url]) => String(url).endsWith("/v1/account/deletion"))!;
  expect(JSON.parse(init!.body as string)).toEqual({current_password: "uma senha longa e única", confirmation: "EXCLUIR"});
});
