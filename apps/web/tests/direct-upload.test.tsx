import {fireEvent, render, screen, waitFor} from "@testing-library/react";
import {expect, it, vi} from "vitest";
import {UploadPanel} from "../components/upload-panel";
import {signedTarget, uploadVideo, videoContentType} from "../lib/uploads";
import type {Project, Video} from "../lib/types";

const id = "11111111-1111-4111-8111-111111111111";
const project: Project = {id, title: "Projeto fictício", platform: "tiktok", duration_preset: "auto", style: "podcast", created_at: "2026-10-06T00:00:00Z"};
const reserved: Video = {id, project_id: id, status: "QUARANTINED", bytes: 0, duration_us: null, error_code: null, upload_complete: false};
const token = "T".repeat(80);

function storage(url: string) {
  return vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith("/v1/uploads/presign")) return Response.json({video: reserved, upload: {method: "PUT", url, headers: {"Content-Type": "video/mp4"}, expires_at: 1}}, {status: 201});
    if (path.endsWith("/complete")) return Response.json({...reserved, bytes: 9, upload_complete: true});
    return Response.json({size: 9});
  });
}

it("uploads through the local signed route with the session and then completes", async () => {
  const fetcher = storage(`/v1/storage/uploads/${token}`); vi.stubGlobal("fetch", fetcher);
  const file = new File(["synthetic"], "fixture.mp4", {type: "video/mp4"}); const onReserved = vi.fn();
  const video = await uploadVideo(id, file, onReserved);
  expect(video.upload_complete).toBe(true); expect(onReserved).toHaveBeenCalledWith(reserved);
  const [presign, put, complete] = fetcher.mock.calls;
  expect(JSON.parse(presign[1]!.body as string)).toEqual({project_id: id, filename: "fixture.mp4", content_type: "video/mp4", size: 9, authorized: true});
  expect(put[0]).toBe(`/api/backend/v1/storage/uploads/${token}`);
  expect(put[1]).toMatchObject({method: "PUT", body: file, credentials: "same-origin", headers: {"Content-Type": "video/mp4"}});
  expect(complete[0]).toBe(`/api/backend/v1/uploads/${id}/complete`);
});

it("sends the bytes straight to the bucket without the Studio cookie", async () => {
  const bucket = "https://bucket.example.com/tenant/sources/a.mp4?X-Amz-Signature=x";
  const fetcher = storage(bucket); vi.stubGlobal("fetch", fetcher);
  await uploadVideo(id, new File(["synthetic"], "clip.mov", {type: ""}));
  expect(JSON.parse(fetcher.mock.calls[0][1]!.body as string).content_type).toBe("video/quicktime");
  expect(fetcher.mock.calls[1][0]).toBe(bucket);
  expect(fetcher.mock.calls[1][1]).toMatchObject({credentials: "omit"});
});

it("does not complete when storage refuses the bytes", async () => {
  const fetcher = vi.fn(async (input: RequestInfo | URL) => String(input).endsWith("/presign")
    ? Response.json({video: reserved, upload: {method: "PUT", url: `/v1/storage/uploads/${token}`, headers: {}, expires_at: 1}}, {status: 201})
    : Response.json({error: {code: "SIGNED_URL_INVALID", message: "Link expirado ou inválido. Gere um novo."}}, {status: 403}));
  vi.stubGlobal("fetch", fetcher);
  await expect(uploadVideo(id, new File(["x"], "a.mp4", {type: "video/mp4"}))).rejects.toMatchObject({code: "SIGNED_URL_INVALID", status: 403});
  expect(fetcher.mock.calls.some(([url]) => String(url).endsWith("/complete"))).toBe(false);
});

it.each(["javascript:alert(1)", "http://bucket.example.com/a", "https://user:pass@bucket.example.com/a", "/v1/clips/x", "ftp://x/y"])("refuses unsafe signed targets: %s", url => {
  expect(() => signedTarget(url)).toThrow();
});

it("allows https buckets and a local MinIO only", () => {
  expect(signedTarget("http://127.0.0.1:9000/b/k").credentials).toBe("omit");
  expect(signedTarget("https://bucket.example.com/k").href).toBe("https://bucket.example.com/k");
  expect(videoContentType(new File(["x"], "a.webm", {type: ""}))).toBe("video/webm");
});

it("the upload panel uses presign, PUT and complete", async () => {
  const fetcher = storage(`/v1/storage/uploads/${token}`); vi.stubGlobal("fetch", fetcher); const uploaded = vi.fn();
  render(<UploadPanel project={project} videos={[]} onUploaded={uploaded} onJob={vi.fn()}/>);
  fireEvent.change(screen.getByLabelText(/Escolha um vídeo/), {target: {files: [new File(["synthetic"], "fixture.mp4", {type: "video/mp4"})]}});
  fireEvent.click(screen.getByRole("checkbox", {name: "Tenho autorização para processar este vídeo."}));
  fireEvent.click(screen.getByRole("button", {name: "Enviar vídeo"}));
  await waitFor(() => expect(uploaded).toHaveBeenLastCalledWith(expect.objectContaining({upload_complete: true})));
  expect(fetcher.mock.calls.map(([url]) => String(url))).toEqual([
    "/api/backend/v1/uploads/presign", `/api/backend/v1/storage/uploads/${token}`, `/api/backend/v1/uploads/${id}/complete`]);
  expect(fetcher.mock.calls.some(([url]) => String(url).endsWith(`/projects/${id}/videos`))).toBe(false);
});
