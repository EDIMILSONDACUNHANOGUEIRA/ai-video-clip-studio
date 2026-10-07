"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { formatBytes } from "@/lib/storage";
import type { AccountUsage } from "@/lib/types";

const minutes = (seconds: number) => `${Math.round(seconds / 60)} min`;
const rows: Array<[keyof AccountUsage["used"], string, (value: number) => string]> = [
  ["storage_bytes", "Armazenamento", formatBytes], ["cpu_render_seconds", "Renderização", minutes],
  ["gpu_seconds", "GPU", minutes], ["generative_jobs", "Gerações com IA", value => `${value}`],
];

/** The account's plan and what it used in the current period (docs/CLOUD_MODE.md). */
export function AccountUsageSummary() {
  const [usage, setUsage] = useState<AccountUsage | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<AccountUsage>("/v1/account/usage", {signal: controller.signal}).then(value => {if (!controller.signal.aborted && value?.plan) setUsage(value);}).catch(() => undefined);
    return () => controller.abort();
  }, []);
  if (!usage) return null;
  return <div className="account-usage" aria-label="Plano e uso">
    <p className="micro"><strong>Plano: {usage.plan.title}</strong>{usage.period.end ? ` · período até ${new Date(usage.period.end).toLocaleDateString("pt-BR")}` : ""}</p>
    <div className="storage-metrics">{rows.map(([key, label, format]) => {
      const limit = usage.limits[key], used = usage.used[key];
      return <div key={key}><span>{label}</span><strong>{format(used)}{limit === null ? "" : ` de ${format(limit)}`}</strong>
        {limit !== null && <progress max={limit} value={Math.min(used, limit)} aria-label={`${label}: uso do plano`}/>}</div>;
    })}</div>
    {!usage.enforced && <p className="muted micro">Instalação local: sem limites; o uso aparece só para acompanhamento.</p>}
  </div>;
}
