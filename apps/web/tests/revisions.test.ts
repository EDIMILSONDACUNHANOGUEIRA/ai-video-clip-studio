import { expect, it } from "vitest";
import { audioDefaults, normalizeRevision, revisionPayload, trimCaptions, validateRevision } from "../lib/revisions";
import { contentUrl, musicContentUrl } from "../lib/api";
import type { Clip, Revision } from "../lib/types";
import { document } from "./fixtures";
it("validates canonical trim and finite values", () => {
  expect(validateRevision(document,30_000_000)).toBeNull();
  expect(validateRevision({...document, end_us:31_000_000},30_000_000)).not.toBeNull();
  expect(validateRevision({...document, start_us:20_000_000},30_000_000)).not.toBeNull();
  expect(validateRevision({...document, zoom:NaN},30_000_000)).not.toBeNull();
  expect(validateRevision({...document, caption_x:0},30_000_000)).not.toBeNull();
  expect(validateRevision({...document, caption_y:1},30_000_000)).not.toBeNull();
  expect(validateRevision({...document, captions:[{start_us:0,end_us:21_000_000,text:"outside"}]},30_000_000)).not.toBeNull();
});
it("rejects manually supplied captions out of canonical order", () => {
  expect(validateRevision({...document,captions:[{start_us:3_000_000,end_us:4_000_000,text:"second"},{start_us:0,end_us:1_000_000,text:"first"}]},30_000_000)).not.toBeNull();
});
it("trim never invents word boundaries or mutates caption source", () => {
  const captions=[{start_us:0,end_us:2_000_000,text:"partial"},{start_us:2_000_000,end_us:4_000_000,text:"whole"}];
  expect(trimCaptions(captions,1_000_000,5_000_000)).toEqual([captions[1]]);
  expect(captions).toHaveLength(2); expect(trimCaptions(null,0,1)).toBeNull();
});
it("historical restore creates a new revision against the known latest version", () => {
  expect(revisionPayload({revision:1} as Clip,document,4).expected_revision).toBe(4);
});
it("preview/export URLs cannot select external hosts", () => {
  expect(contentUrl("/v1/artifacts/11111111-1111-4111-8111-111111111111/content")).toContain("/api/backend/v1/artifacts/");
  expect(() => contentUrl("https://external.test/private")).toThrow();
});
it("normalizes old revisions with music absent and pause removal off without mutation", () => {
  const legacy = {...document} as Partial<Revision>;
  for (const key of Object.keys(audioDefaults)) delete legacy[key as keyof Revision];
  const normalized = normalizeRevision(legacy as Revision);
  expect(normalized).toEqual(document); expect(normalizeRevision(normalized)).toEqual(normalized);
  expect(normalized.remove_silence).toBe(false); expect(legacy).not.toHaveProperty("remove_silence");
});
it.each([
  {music_asset_id:"external"}, {music_volume:NaN}, {music_volume:1.01},
  {music_offset_us:600_000_000}, {music_offset_us:0.5}, {music_offset_us:-1},
  {silence_min_us:299_999}, {silence_min_us:5_000_001}, {silence_padding_us:49_999}, {silence_padding_us:500_001},
])("rejects invalid music and pacing configuration %j", change => {
  expect(validateRevision({...document,...change},30_000_000)).not.toBeNull();
});
it("accepts exact music and pacing bounds including a fully muted track", () => {
  expect(validateRevision({...document,music_asset_id:"11111111-1111-4111-8111-111111111111",music_volume:0,music_offset_us:599_999_999,silence_min_us:300_000,silence_padding_us:50_000},30_000_000)).toBeNull();
  expect(validateRevision({...document,music_volume:1,silence_min_us:5_000_000,silence_padding_us:500_000},30_000_000)).toBeNull();
});
it("music previews remain on the authenticated local proxy", () => {
  expect(musicContentUrl("/v1/music-assets/11111111-1111-4111-8111-111111111111/content")).toBe("/api/backend/v1/music-assets/11111111-1111-4111-8111-111111111111/content");
  expect(() => musicContentUrl("https://external.test/music.wav")).toThrow();
  expect(() => musicContentUrl("/v1/music-assets/11111111-1111-4111-8111-111111111111/content?url=external")).toThrow();
});
