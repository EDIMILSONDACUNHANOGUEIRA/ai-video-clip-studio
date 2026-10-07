export type Resource = "jobs" | "videos" | "clips";
const all: Resource[] = ["jobs", "videos", "clips"];

/** Cookies authenticate EventSource. URLs never carry access tokens. */
export function subscribeProject(projectId: string, update: (resources: Resource[]) => void) {
  let timer: ReturnType<typeof setTimeout> | undefined;
  let stopped = false;
  const source = typeof EventSource === "undefined" ? null : new EventSource(`/api/backend/v1/projects/${projectId}/events/stream`);
  function fallback() {
    if (stopped) return;
    timer = setTimeout(() => {update(all); fallback();}, document.hidden ? 6000 : 2500);
  }
  fallback(); // Also covers connection setup failure and environments without SSE.
  if (source) {
    source.onopen = () => {clearTimeout(timer); update(all);};
    source.onerror = () => {clearTimeout(timer); fallback();};
    source.addEventListener("update", event => {
      try {
        const payload = JSON.parse((event as MessageEvent).data);
        const resources = Array.isArray(payload.resources) ? payload.resources.filter((r: unknown): r is Resource => all.includes(r as Resource)) : [];
        if (resources.length) update(resources);
      } catch { /* The next snapshot recovers a malformed notification. */ }
    });
  }
  return () => {stopped = true; clearTimeout(timer); source?.close();};
}
