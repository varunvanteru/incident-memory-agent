export interface ModelOption {
  id: string;
  label: string;
  tier: string;
}

export interface HealthStatus {
  status: string;
  hindsight_configured: boolean;
  hindsight_bank_id: string;
  groq_configured: boolean;
  groq_model: string;
  available_models: ModelOption[];
  incident_count: number;
  seeded_count: number;
  memory_events_count: number;
}

export interface AlertPreset {
  id: string;
  category?: string;
  label: string;
  service: string;
  severity: "SEV-1" | "SEV-2" | "SEV-3" | "SEV-4";
  title: string;
  deploy_sha: string;
  error_log: string;
}

export interface RecalledMemory {
  text: string;
  memory_type: string;
  context?: string | null;
  occurred_at?: string | null;
  tags: string[];
  score?: number | null;
}

export interface Diagnosis {
  root_cause: string;
  confidence: string;
  recommended_steps: string[];
  avoid_steps: string[];
  past_incident_refs: string[];
  memory_impact_note: string;
}

export interface IncidentMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  learned_preference: string;
  model_used: string;
  created_at: string;
}

export interface Incident {
  id: string;
  code: string;
  service: string;
  severity: string;
  title: string;
  error_log: string;
  deploy_sha: string;
  status: "open" | "resolved";
  origin: string;
  diagnosis: Diagnosis | null;
  recalled_memories: RecalledMemory[];
  reflection_text: string;
  used_memory: boolean;
  llm_recovery_used: boolean;
  resolution_worked: string;
  resolution_failed: string;
  postmortem_note: string;
  resolved_by: string;
  created_at: string;
  resolved_at: string | null;
  messages: IncidentMessage[];
}

export interface MemoryEvent {
  id: string;
  incident_code: string;
  event_type: "recalled" | "reflected" | "retained";
  summary: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface ReflectResult {
  ok: boolean;
  answer: string;
  facts: string[];
  error: string | null;
}
