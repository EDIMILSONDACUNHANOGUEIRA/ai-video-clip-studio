export type AdminUser = {id: string; email: string; role: "user" | "admin"; disabled: boolean; email_verified: boolean;
  created_at: string; plan: string | null; last_seen_at: string | null; unlimited: boolean};
export type AdminPlan = {id: string; title: string; storage_bytes: number | null; cpu_render_seconds: number | null;
  gpu_seconds: number | null; generative_jobs: number | null; period_days?: number};
export type Campaign = {id: string; title: string; subject: string; body: string; enabled: boolean; inactivity_days: number;
  discount_percent: number; validity_days: number};
export type AuditEvent = {id: string; actor_id: string; target_id: string | null; project_id: string | null; action: string;
  reason: string; occurred_at: string; details: Record<string, unknown>};
export type AdminDashboard = {period_start: string; users: number; active_users: number; active_subscribers: number;
  mrr_cents_by_currency: Record<string, string>; mrr_unknown_subscriptions: number; paid_cents_by_currency: Record<string, number>;
  refunds_cents_by_currency: Record<string, number>; failed_payments: number; cancellations: number; churn_rate: string | null;
  churn_note: string; projects: number; videos: number; clips: number; jobs_failed: number; usage: Record<string, number>;
  estimated_cost_cents: Record<string, string | null>; cost_note: string; consented_daily_visits: number;
  funnel: {accounts: number; project_owners: number; video_owners: number; subscribers: number};
  campaigns: {total: number; queued: number; opened: number; clicked: number; converted: number}};
export type MarketingPreference = {email_consent: boolean; analytics_consent: boolean; consented_at: string | null; unsubscribed_at: string | null};
export type AdminProject = {id: string; title: string; created_at: string};
export type AdminClip = {id: string; revision: number; document: unknown;
  artifacts?: {id: string; mime_type: string; kind?: string; filename?: string}[]};

/** Exact cents remain strings; displaying financial values never rounds through binary floats. */
export function centsLabel(value: string | number | null, currency?: string): string {
  if (value === null) return "Não configurado";
  return `${String(value)} centavos${currency ? ` (${currency.toUpperCase()})` : ""}`;
}

export function administrativeDownload(value: unknown): string | null {
  if (typeof value !== "string" || value.length > 8192) return null;
  if (/^\/v1\/storage\/downloads\/[A-Za-z0-9_-]{50,2048}$/.test(value)) return `/api/backend${value}`;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && !url.username && !url.password ? url.href : null;
  } catch {return null;}
}

export function dateLabel(value: string | null): string {
  if (!value) return "Não informado";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Não informado" : date.toLocaleString("pt-BR");
}
