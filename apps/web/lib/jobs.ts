import type { Job, Video } from "./types";

const recoverableSourceErrors = new Set(["MEDIA_TIMEOUT", "JOB_TIMEOUT", "MEDIA_BINARY_UNAVAILABLE"]);

export function isVideoProcessable(video: Video): boolean {
  return video.status !== "FAILED" || (video.error_code !== null && recoverableSourceErrors.has(video.error_code));
}

export function videoProcessingLabel(video: Video): string {
  const duration = video.duration_us ? `${(video.duration_us / 1_000_000).toFixed(1)} s` : "validação pendente";
  if (video.status !== "FAILED") return duration;
  if (!isVideoProcessable(video)) return `${duration} · inválido`;
  return `${duration} · ${video.error_code === "MEDIA_BINARY_UNAVAILABLE" ? "ferramenta indisponível" : "tempo excedido"}`;
}

export function isAutoEditing(job: Job): boolean {
  return !!job.auto_edit && ["waiting_generation", "queued", "editing"].includes(job.auto_edit.status);
}

export function isJobActive(job: Job): boolean {
  return !["COMPLETED", "FAILED", "CANCELLED"].includes(job.status) || isAutoEditing(job);
}
