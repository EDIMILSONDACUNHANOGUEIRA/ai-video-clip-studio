"use client";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { subscribeProject } from "@/lib/realtime";
import type { Job } from "@/lib/types";

/** One authenticated snapshot per SSE notification; fallback is shared with the studio. */
export function useAsyncJob(projectId: string, complete: (job: Job) => Promise<void>, onJob: (job: Job) => void) {
  const [id, setId] = useState<string | null>(null), [job, setJob] = useState<Job | null>(null), [error, setError] = useState("");
  const callbacks = useRef({complete, onJob}); callbacks.current = {complete, onJob};
  useEffect(() => {
    if (!id) return;
    const controller = new AbortController(); let checking = false, finished = false;
    async function snapshot() {
      if (checking || finished || controller.signal.aborted) return;
      checking = true;
      try {
        const value = await api<Job>(`/v1/jobs/${id}`, {signal: controller.signal});
        if (controller.signal.aborted) return;
        setJob(value); callbacks.current.onJob(value);
        if (value.status === "FAILED") {finished = true; setError(value.error?.message || "O processamento falhou."); setId(null);}
        else if (value.status === "COMPLETED") {
          finished = true; await callbacks.current.complete(value);
          if (!controller.signal.aborted) setId(null);
        }
      } catch (cause) {if (!controller.signal.aborted) {setError((cause as Error).message); if (finished) setId(null);}}
      finally {checking = false;}
    }
    void snapshot();
    const stop = subscribeProject(projectId, resources => {if (resources.includes("jobs")) void snapshot();});
    return () => {controller.abort(); stop();};
  }, [id, projectId]);
  return {job, error, busy: id !== null, start: (value: string) => {setError(""); setJob(null); setId(value);}};
}
