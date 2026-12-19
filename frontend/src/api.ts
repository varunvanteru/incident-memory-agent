import type { AlertPreset, HealthStatus, Incident, MemoryEvent, ReflectResult } from "./types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

export const api = {
  health: () => request<HealthStatus>("/api/health"),
  presets: () => request<{ presets: AlertPreset[] }>("/api/incidents/presets"),
  listIncidents: () => request<{ incidents: Incident[] }>("/api/incidents"),
  createIncident: (payload: {
    service: string;
    severity: string;
    title: string;
    error_log: string;
    deploy_sha?: string;
  }) => request<{ incident: Incident }>("/api/incidents", { method: "POST", body: JSON.stringify(payload) }),
  triageIncident: (incidentId: string, useMemory: boolean, model?: string) =>
    request<{ incident: Incident; model_used?: string; memory_error?: string | null }>(
      `/api/incidents/${incidentId}/triage`,
      {
        method: "POST",
        body: JSON.stringify({ use_memory: useMemory, model: model || null }),
      }
    ),
  chatIncident: (incidentId: string, message: string, useMemory: boolean, model?: string) =>
    request<{ incident: Incident; learned_preference: string; model_used: string }>(
      `/api/incidents/${incidentId}/chat`,
      {
        method: "POST",
        body: JSON.stringify({ message, use_memory: useMemory, model: model || null }),
      }
    ),
  resolveIncident: (
    incidentId: string,
    payload: {
      worked_fix: string;
      failed_attempts: string;
      postmortem_note: string;
      resolved_by: string;
    }
  ) =>
    request<{ incident: Incident; retained_in_hindsight: boolean; retain_error?: string | null }>(
      `/api/incidents/${incidentId}/resolve`,
      { method: "POST", body: JSON.stringify(payload) }
    ),
  memoryEvents: () => request<{ events: MemoryEvent[] }>("/api/memory/events"),
  reflect: (query: string) =>
    request<ReflectResult>("/api/memory/reflect", { method: "POST", body: JSON.stringify({ query }) }),
  savePreference: (service: string, preferenceText: string, author = "Engineering Lead") =>
    request<{ ok: boolean; error?: string | null }>("/api/memory/preference", {
      method: "POST",
      body: JSON.stringify({ service, preference_text: preferenceText, author }),
    }),
  seed: (forceHindsight = false) =>
    request<{
      total_templates: number;
      inserted_local: number;
      retained_hindsight: number;
      hindsight_configured: boolean;
      errors: string[];
    }>("/api/seed", { method: "POST", body: JSON.stringify({ force_hindsight: forceHindsight }) }),
};
