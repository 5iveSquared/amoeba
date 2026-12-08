import type { ApiResponse } from "@/lib/api";

/**
 * Types and fetchers for the agent runtime's HTTP API
 * (docs/features/agent-runtime.md, "HTTP API — owned by R").
 *
 * Money arrives as strings and timestamps as ISO-8601. Nothing here computes a
 * number the server did not send: an agent with no runs shows no runs.
 */

/** Structural client: `AmoebaApiClient` satisfies it; tests pass a mock. */
export type AgentsClient = {
  get<T>(path: string): Promise<ApiResponse<T>>;
  put<T>(path: string, body: unknown): Promise<ApiResponse<T>>;
  patch<T>(path: string, body: unknown): Promise<ApiResponse<T>>;
};

export type RiskLevel = "low" | "medium" | "high" | "prohibited";
export type AgentStatus = "active" | "paused" | (string & {});

/** One row of the roster — the summary shape the contract fixes. */
export type AgentSummary = {
  agent_key: string;
  name: string;
  description?: string | null;
  status: AgentStatus;
  risk_ceiling: string;
  model_name?: string | null;
  version_number?: number | null;
  runs_30d: number;
  failed_30d: number;
  /** Money as a string, e.g. "1.234500". */
  cost_30d: string;
  last_run_at?: string | null;
};

export type AgentVersion = {
  version_number: number;
  model_provider?: string | null;
  model_name: string;
  system_prompt: string;
  created_at?: string | null;
};

export type AgentGrant = {
  tool_key: string;
  name?: string | null;
  description?: string | null;
  /** The tool's own risk. */
  risk_level: RiskLevel | string;
  /** The highest risk this grant allows. */
  max_risk_level: RiskLevel | string;
  enabled: boolean;
};

export type ToolDefinition = {
  tool_key: string;
  name?: string | null;
  description?: string | null;
  risk_level: RiskLevel | string;
};

export type AgentDetail = AgentSummary & {
  active_version: AgentVersion | null;
  grants: AgentGrant[];
  /** Every registered tool, so grants can be added. Optional until R confirms. */
  available_tools?: ToolDefinition[];
  /**
   * Whether the caller holds `agents.configure`. When the server omits it the
   * controls are shown and a 403 turns the screen read-only.
   */
  can_configure?: boolean;
};

export type TokenUsage = {
  input_tokens?: number;
  output_tokens?: number;
  [key: string]: unknown;
};

export type AgentRunStatus =
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "awaiting_approval"
  | "budget_exceeded"
  | (string & {});

export type AgentRunSummary = {
  id: string;
  agent_key?: string | null;
  status: AgentRunStatus;
  trigger_type: string;
  started_at?: string | null;
  completed_at?: string | null;
  created_at?: string | null;
  cost_amount?: string | null;
  token_usage?: TokenUsage | null;
  error?: unknown;
};

export type AgentRunStep = {
  id: string;
  step_number: number;
  step_type: string;
  status: string;
  tool_key?: string | null;
  tool_name?: string | null;
  input?: unknown;
  output?: unknown;
  error?: unknown;
  started_at?: string | null;
  completed_at?: string | null;
  approval_request_id?: string | null;
};

export type AgentRunDetail = AgentRunSummary & {
  agent_name?: string | null;
  version_number?: number | null;
  input?: unknown;
  output?: unknown;
  steps: AgentRunStep[];
};

export type AgentRunPage = {
  items: AgentRunSummary[];
  /** Cursor for the next (older) page, or null when this is the last. */
  next_before: string | null;
};

export type AiBudget = {
  /** Monthly cap as a money string, e.g. "50.00". */
  monthly_cap: string;
  /** Spend in the current calendar month, money string. */
  spent_this_month: string;
  currency?: string | null;
};

// ── Formatting ────────────────────────────────────────────────────────────────

/**
 * Agent costs are fractions of a cent per call, so two decimals would round
 * most runs to $0.00. Show up to four, at least two.
 */
export function formatCost(value: string | null | undefined, currency = "USD"): string {
  if (value === null || value === undefined || value === "") return "—";
  const amount = Number(value);
  if (!Number.isFinite(amount)) return value;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency,
    minimumFractionDigits: 2,
    maximumFractionDigits: 4
  }).format(amount);
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit"
  }).format(date);
}

/** Wall time between two timestamps, or "—" when the run has not finished. */
export function formatDuration(start?: string | null, end?: string | null): string {
  if (!start || !end) return "—";
  const ms = new Date(end).getTime() - new Date(start).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return `${ms} ms`;
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${Math.round(seconds % 60)}s`;
}

export function totalTokens(usage?: TokenUsage | null): number | null {
  if (!usage) return null;
  const input = typeof usage.input_tokens === "number" ? usage.input_tokens : 0;
  const output = typeof usage.output_tokens === "number" ? usage.output_tokens : 0;
  if (typeof usage.input_tokens !== "number" && typeof usage.output_tokens !== "number") return null;
  return input + output;
}

const RISK_ORDER: Record<string, number> = { low: 0, medium: 1, high: 2, prohibited: 3 };

/** Whether `risk` sits above `ceiling` — mirrors the runtime's allow check. */
export function riskExceeds(risk: string, ceiling: string): boolean {
  return (RISK_ORDER[risk] ?? 0) > (RISK_ORDER[ceiling] ?? 0);
}

// ── Fetchers ──────────────────────────────────────────────────────────────────

function base(businessId: string) {
  return `/v1/businesses/${encodeURIComponent(businessId)}`;
}

export function listAgents(client: AgentsClient, businessId: string): Promise<AgentSummary[]> {
  return client.get<AgentSummary[]>(`${base(businessId)}/agents`).then((r) => r.data);
}

export function getAgent(
  client: AgentsClient,
  businessId: string,
  agentKey: string
): Promise<AgentDetail> {
  return client
    .get<AgentDetail>(`${base(businessId)}/agents/${encodeURIComponent(agentKey)}`)
    .then((r) => r.data);
}

/**
 * One page of an agent's runs, newest first.
 *
 * Accepts either a bare array (cursor = the oldest row's `started_at`, only when
 * the page came back full) or `{items, next_before}`.
 */
export async function listAgentRuns(
  client: AgentsClient,
  businessId: string,
  agentKey: string,
  options: { limit?: number; before?: string | null } = {}
): Promise<AgentRunPage> {
  const limit = options.limit ?? 20;
  const params = new URLSearchParams({ limit: String(limit) });
  if (options.before) params.set("before", options.before);
  const { data } = await client.get<AgentRunSummary[] | Partial<AgentRunPage>>(
    `${base(businessId)}/agents/${encodeURIComponent(agentKey)}/runs?${params.toString()}`
  );
  if (Array.isArray(data)) {
    const last = data[data.length - 1];
    const cursor = last ? last.started_at ?? last.created_at ?? null : null;
    return { items: data, next_before: data.length >= limit ? cursor : null };
  }
  return { items: data.items ?? [], next_before: data.next_before ?? null };
}

export function getAgentRun(
  client: AgentsClient,
  businessId: string,
  runId: string
): Promise<AgentRunDetail> {
  return client
    .get<AgentRunDetail>(`${base(businessId)}/agent-runs/${encodeURIComponent(runId)}`)
    .then((r) => ({
      ...r.data,
      steps: [...(r.data.steps ?? [])].sort((a, b) => a.step_number - b.step_number)
    }));
}

export function updateAgent(
  client: AgentsClient,
  businessId: string,
  agentKey: string,
  changes: { status?: "active" | "paused"; risk_ceiling?: string }
): Promise<AgentSummary> {
  return client
    .patch<AgentSummary>(`${base(businessId)}/agents/${encodeURIComponent(agentKey)}`, changes)
    .then((r) => r.data);
}

export type GrantInput = { tool_key: string; max_risk_level: string };

/**
 * Replace an agent's tool grants with exactly `grants`.
 *
 * Declarative, like role permissions: a tool absent from the list is revoked.
 * Send the whole set, never a delta.
 */
export function setAgentGrants(
  client: AgentsClient,
  businessId: string,
  agentKey: string,
  grants: GrantInput[]
): Promise<unknown> {
  return client
    .put<unknown>(`${base(businessId)}/agents/${encodeURIComponent(agentKey)}/grants`, { grants })
    .then((r) => r.data);
}

/**
 * The business's AI budget. Also accepts `cap` / `spent` — the names the
 * runtime's internal `budget_status` uses — until the HTTP shape is confirmed.
 */
export function getAiBudget(client: AgentsClient, businessId: string): Promise<AiBudget> {
  return client
    .get<Partial<AiBudget> & { cap?: string; spent?: string }>(`${base(businessId)}/ai-budget`)
    .then(({ data }) => ({
      monthly_cap: String(data.monthly_cap ?? data.cap ?? "0"),
      spent_this_month: String(data.spent_this_month ?? data.spent ?? "0"),
      currency: data.currency ?? "USD"
    }));
}

/** The server's own words where it gave some, else a generic line. */
export function messageFor(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
  }
  if (error instanceof Error && error.message) return error.message;
  return "Something went wrong.";
}

export function isForbidden(error: unknown): boolean {
  return Boolean(
    error && typeof error === "object" && "status" in error && (error as { status?: unknown }).status === 403
  );
}

// ── Agent tasks (workstream T) ────────────────────────────────────────────────

/** A client that can also POST — cancelling a task needs it. */
export type AgentTasksClient = AgentsClient & {
  post<T>(path: string, body: unknown): Promise<ApiResponse<T>>;
};

export type AgentTaskStatus =
  | "queued"
  | "running"
  | "waiting"
  | "completed"
  | "failed"
  | "skipped"
  | "cancelled"
  | (string & {});

/** One row of the agent task queue, as `GET …/agent-tasks` returns it. */
export type AgentTask = {
  id: string;
  agent_key: string;
  /** Null when no agent with this key is registered (yet). */
  agent_name?: string | null;
  title: string;
  status: AgentTaskStatus;
  priority?: number;
  input?: unknown;
  scheduled_at?: string | null;
  next_attempt_at?: string | null;
  attempts: number;
  max_attempts?: number;
  last_error?: string | null;
  agent_run_id?: string | null;
  approval_request_id?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  /** Queued or waiting — the only statuses a person may cancel from. */
  cancellable?: boolean;
};

export type AgentTaskPage = {
  items: AgentTask[];
  next_before: string | null;
  /** Whether the caller holds `agents.configure`. */
  can_cancel?: boolean;
};

export function listAgentTasks(
  client: AgentsClient,
  businessId: string,
  options: { status?: string | null; agentKey?: string | null; before?: string | null; limit?: number } = {}
): Promise<AgentTaskPage> {
  const params = new URLSearchParams({ limit: String(options.limit ?? 50) });
  if (options.status) params.set("status", options.status);
  if (options.agentKey) params.set("agent_key", options.agentKey);
  if (options.before) params.set("before", options.before);
  return client
    .get<Partial<AgentTaskPage>>(`${base(businessId)}/agent-tasks?${params.toString()}`)
    .then(({ data }) => ({
      items: data.items ?? [],
      next_before: data.next_before ?? null,
      can_cancel: data.can_cancel
    }));
}

export function cancelAgentTask(client: AgentTasksClient, businessId: string, taskId: string): Promise<AgentTask> {
  return client
    .post<AgentTask>(`${base(businessId)}/agent-tasks/${encodeURIComponent(taskId)}/cancel`, {})
    .then((r) => r.data);
}
