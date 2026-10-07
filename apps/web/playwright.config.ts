import { defineConfig } from "@playwright/test";
const baseURL = process.env.STUDIO_WEB_E2E_URL || "http://127.0.0.1:3000";
const parsed = new URL(baseURL);
if (parsed.protocol !== "http:" || !["127.0.0.1", "localhost"].includes(parsed.hostname) || parsed.port !== "3000" || parsed.username || parsed.password) {
  throw new Error("E2E aceita somente a stack local em localhost/127.0.0.1:3000.");
}
export default defineConfig({
  testDir: "./e2e", workers: 1, timeout: 360_000, retries: 0,
  outputDir: ".playwright-results", reporter: "line",
  use: { baseURL, browserName: "chromium", headless: true, trace: "off", screenshot: "off", video: "off", viewport: {width:1440,height:1050} },
});
