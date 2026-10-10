import {fireEvent, render, screen, waitFor} from "@testing-library/react";
import {afterEach, expect, it, vi} from "vitest";
import {CloudNavigation} from "../components/cloud-navigation";
import {AccountActivity} from "../components/account-activity";
import type {AccountInfo} from "../lib/types";

const id = "11111111-1111-4111-8111-111111111111";
const account: AccountInfo = {id, email: "fixture@example.invalid", role: "admin", deployment_mode: "cloud", email_verified: true};
afterEach(() => {vi.restoreAllMocks(); vi.unstubAllGlobals();});

it.each([{...account, deployment_mode: "local" as const}, {...account, email_verified: false}])(
  "keeps cloud navigation and activity absent for a local or unverified account", item => {
    const fetcher = vi.fn(); vi.stubGlobal("fetch", fetcher); render(<CloudNavigation account={item}/>);
    expect(screen.queryByRole("navigation")).toBeNull(); expect(fetcher).not.toHaveBeenCalled();
  });

it("shows plans to a confirmed cloud user without querying privileged configuration or analytics", async () => {
  const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => Response.json({recorded: true})); vi.stubGlobal("fetch", fetcher);
  render(<CloudNavigation account={{...account, role: "user"}}/>);
  expect(screen.getByRole("link", {name: "Planos e assinatura"})).toHaveAttribute("href", "/planos");
  expect(screen.queryByRole("link", {name: "Administração"})).toBeNull();
  await waitFor(() => expect(fetcher).toHaveBeenCalledOnce());
  expect(fetcher.mock.calls[0][0]).toBe("/api/backend/v1/account/activity");
});

it("does not carry a previous administrator's positive gate to a new account while its response is pending", async () => {
  let resolve: ((value: Response) => void) | undefined, gateReads = 0;
  vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL) => {
    if (String(input).endsWith("/config")) {gateReads += 1; return gateReads === 1 ? Promise.resolve(Response.json({enabled: true})) : new Promise<Response>(done => {resolve = done;});}
    return Promise.resolve(Response.json({recorded: true}));
  }));
  const view = render(<CloudNavigation account={account}/>); expect(await screen.findByRole("link", {name: "Administração"})).toBeInTheDocument();
  view.rerender(<CloudNavigation account={{...account, id: "22222222-2222-4222-8222-222222222222"}}/>);
  expect(screen.queryByRole("link", {name: "Administração"})).toBeNull(); resolve?.(Response.json({enabled: false}));
  await waitFor(() => expect(gateReads).toBe(2)); expect(screen.queryByRole("link", {name: "Administração"})).toBeNull();
});

it("records operational activity at most every five minutes on visible interactions", async () => {
  let clock = 10000; vi.spyOn(Date, "now").mockImplementation(() => clock);
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  const fetcher = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => Response.json({recorded: true})); vi.stubGlobal("fetch", fetcher);
  render(<AccountActivity accountId={id}/>); await waitFor(() => expect(fetcher).toHaveBeenCalledOnce());
  clock += 299999; fireEvent.pointerDown(document); fireEvent.keyDown(document, {key: "x"}); expect(fetcher).toHaveBeenCalledOnce();
  clock += 1; fireEvent.keyDown(document, {key: "x"}); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  clock += 300000; visibility.mockReturnValue("hidden"); fireEvent.pointerDown(document); expect(fetcher).toHaveBeenCalledTimes(2);
  visibility.mockReturnValue("visible"); fireEvent(document, new Event("visibilitychange")); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(3));
  expect(fetcher.mock.calls.every(([url, init]) => url === "/api/backend/v1/account/activity" && init?.method === "POST" && !init?.body)).toBe(true);
});

it("backs off after a failed activity request and removes listeners and aborts on unmount", async () => {
  let clock = 10000; vi.spyOn(Date, "now").mockImplementation(() => clock);
  let signal: AbortSignal | null | undefined;
  const fetcher = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {signal = init?.signal; return Response.json({error: {message: "Fixture failure"}}, {status: 503});}); vi.stubGlobal("fetch", fetcher);
  const view = render(<AccountActivity accountId={id}/>); await waitFor(() => expect(fetcher).toHaveBeenCalledOnce());
  clock += 1000; fireEvent.pointerDown(document); expect(fetcher).toHaveBeenCalledOnce();
  clock += 300000; fireEvent.keyDown(document, {key: "x"}); await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
  view.unmount(); expect(signal?.aborted).toBe(true); clock += 300000; fireEvent.pointerDown(document); expect(fetcher).toHaveBeenCalledTimes(2);
});
