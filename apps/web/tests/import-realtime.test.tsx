import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useStore } from "zustand";
import { UploadPanel } from "../components/upload-panel";
import { createPlayerStore } from "../lib/player-store";
import { subscribeProject } from "../lib/realtime";
import type { Job, Project, Video } from "../lib/types";

const id = "11111111-1111-4111-8111-111111111111";
const project: Project = {id, title: "Fictício", platform: "youtube_shorts", duration_preset: "15_30", style: "podcast", created_at: "2026-01-01"};
const video: Video = {id, project_id: id, status: "QUARANTINED", bytes: 0, duration_us: null, error_code: null, upload_complete: false};
const job: Job = {id, project_id: id, video_id: id, status: "DOWNLOADING", stage: "DOWNLOADING", progress: 5, scope: "download", attempts: 1};
afterEach(() => {vi.useRealTimers(); vi.unstubAllGlobals();});

it("imports an authorized URL and blocks generation until source publication", async () => {
  const fetcher = vi.fn(async () => Response.json({...job, task_id: id, video})); vi.stubGlobal("fetch", fetcher);
  const uploaded = vi.fn(), created = vi.fn();
  const {rerender} = render(<UploadPanel project={project} videos={[]} onUploaded={uploaded} onJob={created}/>);
  fireEvent.change(screen.getByLabelText("Importar por link"), {target: {value: "https://youtu.be/abcdefghijk"}});
  expect(screen.getByRole("button", {name: "Importar"})).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", {name: "Tenho autorização para baixar e processar este vídeo."}));
  fireEvent.click(screen.getByRole("button", {name: "Importar"}));
  await waitFor(() => expect(uploaded).toHaveBeenCalledWith(video));
  expect(created).toHaveBeenCalledWith(expect.objectContaining({task_id: id, scope: "download"}));
  const [url, request] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
  expect(url).toContain("/video-imports");
  expect(JSON.parse(request.body as string)).toEqual({url: "https://youtu.be/abcdefghijk", authorized: true});
  expect(new Headers(request.headers).get("Idempotency-Key")).toBeTruthy();
  rerender(<UploadPanel project={project} videos={[video]} jobs={[job]} onUploaded={uploaded} onJob={created}/>);
  expect(screen.getByRole("button", {name: "Gerar cortes"})).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("Baixando vídeo");
  rerender(<UploadPanel project={project} videos={[{...video, bytes: 1000, upload_complete: true}]} jobs={[{...job, status: "COMPLETED"}]} onUploaded={uploaded} onJob={created}/>);
  expect(screen.getByRole("button", {name: "Gerar cortes"})).toBeEnabled();
});

it("SSE stops repeated polling and falls back after a connection failure", () => {
  vi.useFakeTimers();
  let instance: FakeSource;
  class FakeSource {
    onopen: (() => void) | null = null; onerror: (() => void) | null = null;
    listeners = new Map<string, (event: MessageEvent) => void>(); close = vi.fn();
    constructor(public url: string) {instance = this;}
    addEventListener(name: string, handler: (event: MessageEvent) => void) {this.listeners.set(name, handler);}
  }
  vi.stubGlobal("EventSource", FakeSource);
  const update = vi.fn(); const stop = subscribeProject(id, update);
  expect(instance!.url).toBe(`/api/backend/v1/projects/${id}/events/stream`);
  instance!.onopen!(); update.mockClear();
  vi.advanceTimersByTime(30_000); expect(update).not.toHaveBeenCalled();
  instance!.listeners.get("update")!({data: JSON.stringify({resources: ["jobs", "secret"]})} as MessageEvent);
  expect(update).toHaveBeenCalledWith(["jobs"]);
  update.mockClear(); instance!.onerror!(); vi.advanceTimersByTime(2500);
  expect(update).toHaveBeenCalledTimes(1);
  stop(); expect(instance!.close).toHaveBeenCalled();
  update.mockClear(); vi.advanceTimersByTime(30_000); expect(update).not.toHaveBeenCalled();
});

it("volatile player positions update only subscribers and stores are isolated", () => {
  const first = createPlayerStore(), second = createPlayerStore();
  let parentRenders = 0, durationRenders = 0;
  function Position() {const position = useStore(first, state => state.position); return <output>{position}</output>;}
  function Duration() {durationRenders++; const duration = useStore(first, state => state.duration); return <span>Duração {duration}</span>;}
  function Parent() {parentRenders++; return <><Position/><Duration/></>;}
  render(<Parent/>);
  act(() => first.getState().observe(0, 30)); const afterDuration = durationRenders;
  for (let position = 1; position <= 10; position++) act(() => first.getState().observe(position, 30));
  expect(screen.getByRole("status")).toHaveTextContent("10");
  expect(parentRenders).toBe(1); expect(durationRenders).toBe(afterDuration);
  expect(second.getState().position).toBe(0);
  act(() => {first.getState().setDragging(true); first.getState().scrub(20); first.getState().observe(3, 30);});
  expect(first.getState().position).toBe(20);
});
