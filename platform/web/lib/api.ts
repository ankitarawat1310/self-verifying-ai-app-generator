// Client for the SVAGA platform API. Event fields follow contracts/schemas/event.v1.json.
// The session is an HttpOnly cookie set by the API at sign-in, so every call sends credentials.

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type RunStatus = "queued" | "running" | "succeeded" | "failed" | "blocked" | "cancelled" | "timed_out";
export const FINISHED = new Set<RunStatus>(["succeeded", "failed", "blocked", "cancelled", "timed_out"]);

export interface User {
  id: number;
  email: string;
  role: "user" | "admin";
}

export interface Run {
  id: string;
  request: string;
  status: RunStatus;
  contract_sha256: string | null;
  build_hash: string | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  attempts: number;
  repair_rounds: number | null;
  cancel_requested: boolean;
  has_bundle: boolean;
  generation_model: string | null;
  repair_model: string | null;
  fallback_model: string | null;
}

export interface Preview {
  status: "none" | "starting" | "running" | "failed" | "stopped";
  url: string | null;
  expires_in_seconds: number | null;
  error: string | null;
}

export interface TraceEvent {
  schema_version: "1";
  run_id: string;
  seq: number;
  stage: string;
  agent: string;
  status: "started" | "progress" | "succeeded" | "failed" | "blocked";
  ts: string;
  attempt: number;
  model: string | null;
  artifact_hash: string | null;
  tokens: number | null;
  message: string;
  rationale: string | null;
  detail: Record<string, unknown>;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    cache: "no-store",
  });
  if (!res.ok) {
    let detail = `${res.status}`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail)) detail = body.detail.map((d: { msg?: string }) => d.msg ?? "").join("; ");
    } catch {
      // keep the status code
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  signup: (email: string, password: string) =>
    call<{ user: User }>("/auth/signup", { method: "POST", body: JSON.stringify({ email, password }) }),
  login: (email: string, password: string) =>
    call<{ user: User }>("/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  logout: () => call<void>("/auth/logout", { method: "POST" }),
  me: () => call<User>("/auth/me"),
  listModels: () => call<{ models: string[]; default: string; labels?: Record<string, string>; generation_error?: string | null; repair_models: string[]; repair_default: string; repair_error: string | null }>("/runs/models"),
  createRun: (request: string, plantBug: boolean, critic: boolean, generationModel?: string, repairModel?: string, fallbackModel?: string) =>
    call<Run>("/runs", { method: "POST", body: JSON.stringify({ request, plant_bug: plantBug, critic, generation_model: generationModel || undefined, repair_model: repairModel || undefined, fallback_model: fallbackModel || undefined }) }),
  listRuns: (limit = 50) => call<Run[]>(`/runs?limit=${limit}`),
  getRun: (id: string) => call<Run>(`/runs/${id}`),
  cancelRun: (id: string) => call<Run>(`/runs/${id}/cancel`, { method: "POST" }),
  deleteRun: (id: string) => call<void>(`/runs/${id}`, { method: "DELETE" }),
  getPreview: (id: string) => call<Preview>(`/runs/${id}/preview`),
  startPreview: (id: string) => call<Preview>(`/runs/${id}/preview`, { method: "POST" }),
  stopPreview: (id: string) => call<Preview>(`/runs/${id}/preview`, { method: "DELETE" }),
  adminUsage: () => call<AdminUsage>("/admin/usage"),
  adminModels: () => call<AdminModels>("/admin/models"),
  eventsUrl: (id: string, after = -1) => `${API_URL}/runs/${id}/events?after=${after}`,
  bundleUrl: (id: string) => `${API_URL}/runs/${id}/bundle`,
};

export interface AdminUsage {
  totals: Record<string, number | null>;
  users: { id: number; email: string; role: string; created_at: string; runs: number; succeeded: number; last_run: string | null }[];
  daily: { day: string; runs: number; succeeded: number }[];
}

export interface AdminModels {
  agents: { agent: string; model: string; calls: number; failed: number; tokens: number }[];
  gate_checks: { check: string; runs: number; passed: number }[];
  triage: { class: string | null; n: number }[];
  repairs: { status: string; model: string; n: number }[];
}
