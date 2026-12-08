import type { ApiResponse } from "@/lib/api";

/**
 * Types and the fetcher for `GET /v1/businesses/{id}/automations`.
 *
 * The screen behind this exists because of a real incident: Gmail stopped
 * pulling bills forty days before anybody noticed, with 237 messages waiting,
 * and the cause was that no Cloud Scheduler job had ever existed. Amoeba looked
 * healthy and quietly did nothing.
 *
 * So the one rule these types enforce is that an absence stays an absence.
 * `last_run` is `null` when a job has never run and nothing here invents a
 * friendlier value for it; `state` is the server's own verdict rather than
 * something the component recomputes from a timestamp. Counts are whole numbers
 * the server counted.
 */

/** Structural client: `AmoebaApiClient` satisfies it; tests pass a mock. */
export type AutomationsClient = {
  get<T>(path: string): Promise<ApiResponse<T>>;
  /** Only the on/off switch and Run now write; a read-only screen never calls these. */
  patch?<T>(path: string, body: unknown): Promise<ApiResponse<T>>;
  post?<T>(path: string, body: unknown): Promise<ApiResponse<T>>;
};

/**
 * What the server concluded about a scheduled job.
 *
 * `never_run` is not a kind of `stale`, and the distinction is the point of the
 * screen: "has not run since Tuesday" means look at the scheduler, "has never
 * run in the life of this deployment" means there is no scheduler job to look
 * at.
 */
export type JobState = "healthy" | "running" | "paused" | "stale" | "failing" | "never_run" | (string & {});

/**
 * What drove a run, as the server read it off the row.
 *
 * `unknown` is a real answer: a run recorded without a request id. `none` only
 * appears on a job, never on a run, and means there has not been one.
 */
export type RunMechanism = "in_app" | "external" | "manual" | "unknown" | "none" | (string & {});

/** One recorded invocation. Counts only — never message content. */
export type ScheduledJobRun = {
  started_at: string | null;
  /** Null when the run never finished: the process died mid-run. */
  finished_at: string | null;
  /** Null for a run still in flight. */
  ok: boolean | null;
  summary: Record<string, number>;
  error: string | null;
  duration_seconds: number | null;
  /** Which mechanism this run came from. */
  mechanism?: RunMechanism;
};

export type ScheduledJob = {
  key: string;
  name: string;
  description: string;
  method: string;
  /** The path a Cloud Scheduler job would be pointed at. */
  path: string;
  cadence: string;
  /** Whether this deployment has a scheduler token at all. */
  configured: boolean;
  /**
   * What drove the last recorded run, or `none` when there has never been one.
   *
   * Never derived from `in_app_scheduler`: a switch being on says nothing
   * about whether anything ran, and conflating the two is how a deployment
   * reads as healthy while nothing happens.
   */
  mechanism?: RunMechanism;
  /** Whether this deployment is configured to run its own schedule. */
  in_app_scheduler?: boolean;
  /** The switch. Absent reads as on: a job nobody has switched is on its default. */
  enabled?: boolean;
  /** What a switch request must echo back as `expected_version`; 0 until first switched. */
  version?: number;
  changed_at?: string | null;
  /** The id of whoever last moved the switch. For the machine: never shown. */
  changed_by?: string | null;
  /** That person's name, for the screen. Null on the default or when not visible. */
  changed_by_name?: string | null;
  last_run: ScheduledJobRun | null;
  state: JobState;
  never_run: boolean;
  overdue: boolean;
  /** The lateness threshold in words, e.g. "1 hour". */
  overdue_after: string;
  runs_30d: number;
  failed_30d: number;
  recent_failures: ScheduledJobRun[];
  related_view: string | null;
};

export type EventTrigger = {
  key: string;
  name: string;
  description: string;
  agent_key: string;
  last_queued_at: string | null;
  queued_30d: number;
  queued_total: number;
  never_fired: boolean;
  related_view: string | null;
};

export type TaskFailure = {
  id: string;
  agent_key: string;
  /** Null when no agent with this key is registered yet. */
  agent_name: string | null;
  title: string;
  status: string;
  attempts: number;
  /** The server's words. A skipped task's reason lives here too. */
  reason: string | null;
  at: string | null;
};

export type TaskHealth = {
  counts: Record<string, number>;
  recent_failures: TaskFailure[];
};

export type PromotedRule = {
  id: string;
  pattern_key: string;
  reason_code: string;
  action: string;
  active: boolean;
  approvals_observed: number;
  applications_count: number;
  last_applied_at: string | null;
  promoted_at: string | null;
  promoted_by: string | null;
  revoked_at: string | null;
  revoked_by: string | null;
};

export type ConnectionState = "synced" | "stale" | "never_synced" | (string & {});

export type ConnectionHealth = {
  gmail_address: string;
  is_active: boolean;
  connected_at: string | null;
  /** The sync watermark. Null means no scan has ever completed. */
  inbox_synced_through: string | null;
  stale_seconds: number | null;
  state: ConnectionState;
  stale_after_hours: number;
  watch_expires_at: string | null;
  watch_expired: boolean;
  watch_registered: boolean;
  /**
   * Whether this deployment has a Gmail push topic at all.
   *
   * Optional, and read only when it is explicitly `false`: a server that did
   * not send it is one that does not know, and "unknown" must not render as
   * "your deployment has no push" on every screen it reaches.
   */
  push_configured?: boolean;
};

export type AutomationsOverview = {
  generated_at: string | null;
  scheduler_configured: boolean;
  /** Whether Amoeba is running the schedule itself, in-process. */
  in_app_scheduler: boolean;
  /** Whether the caller may switch jobs and run them. Absent means they may not. */
  can_control: boolean;
  scheduled_jobs: ScheduledJob[];
  event_triggers: EventTrigger[];
  task_health: TaskHealth;
  promoted_rules: PromotedRule[];
  /** Null when this business has no Gmail account connected. */
  connection: ConnectionHealth | null;
};

export function fetchAutomations(
  client: AutomationsClient,
  businessId: string
): Promise<AutomationsOverview> {
  return client
    .get<Partial<AutomationsOverview>>(
      `/v1/businesses/${encodeURIComponent(businessId)}/automations`
    )
    .then(({ data }) => ({
      generated_at: data.generated_at ?? null,
      scheduler_configured: data.scheduler_configured === true,
      // Absent means off, like every other boolean here: a server that did not
      // mention the in-app scheduler is one that does not have it.
      in_app_scheduler: data.in_app_scheduler === true,
      can_control: data.can_control === true,
      scheduled_jobs: data.scheduled_jobs ?? [],
      event_triggers: data.event_triggers ?? [],
      // A section the server did not send renders as empty, never as zeroes
      // dressed up as a measurement.
      task_health: data.task_health ?? { counts: {}, recent_failures: [] },
      promoted_rules: data.promoted_rules ?? [],
      connection: data.connection ?? null
    }));
}

/** One job's switch as `PATCH /v1/scheduled-jobs/{key}` answers. */
export type JobControl = {
  job_key: string;
  enabled: boolean;
  version: number;
  changed_at: string | null;
  changed_by: string | null;
};

/** A reminder Run now would send, shown before anything is. */
export type WouldSend = {
  /** Kind and document id: stable between the preview and its confirm. */
  item_id: string;
  business_id: string;
  business_name: string | null;
  kind: "ar" | "ap" | (string & {});
  /** Null for a bill email not yet drafted into a bill: none is invented. */
  document_number: string | null;
  recipient: string;
  /** The connected mailbox it goes out from. */
  sender: string;
  /** A bill reminder: sent by the business's own mailbox to itself. */
  to_own_mailbox: boolean;
  amount_due: string | null;
  currency: string;
  due_date: string | null;
};

/** `preview_token` must be quoted back to send: the server refuses if the list changed. */
export type RunPreview = { preview: true; would_send: WouldSend[]; preview_token: string };
export type RunResult = {
  ran: true;
  summary: Record<string, number>;
  result: unknown;
  sent?: unknown[];
};

export function setScheduledJobEnabled(
  client: AutomationsClient,
  jobKey: string,
  enabled: boolean,
  expectedVersion: number
): Promise<JobControl> {
  if (!client.patch) return Promise.reject(new Error("This client cannot change jobs."));
  return client
    .patch<JobControl>(`/v1/scheduled-jobs/${encodeURIComponent(jobKey)}`, {
      enabled,
      expected_version: expectedVersion
    })
    .then(({ data }) => data);
}

/**
 * Without `previewToken`, payment reminders answer with a preview and send
 * nothing (even while they are switched off). With the token that preview
 * returned, they send — only if what is due is still what was shown.
 */
export function runScheduledJob(
  client: AutomationsClient,
  jobKey: string,
  previewToken?: string
): Promise<RunPreview | RunResult> {
  if (!client.post) return Promise.reject(new Error("This client cannot run jobs."));
  return client
    .post<RunPreview | RunResult>(
      `/v1/scheduled-jobs/${encodeURIComponent(jobKey)}/run`,
      previewToken ? { confirm: true, preview_token: previewToken } : {}
    )
    .then(({ data }) => data);
}

/**
 * How long ago, in the coarsest unit that is still true.
 *
 * Returns null rather than a placeholder for a missing timestamp, so a caller
 * has to decide what "never" says on its own screen instead of inheriting a
 * dash that reads like a small number.
 */
export function relativeAge(value: string | null | undefined, now: Date = new Date()): string | null {
  if (!value) return null;
  const then = new Date(value);
  if (Number.isNaN(then.getTime())) return null;
  const seconds = Math.round((now.getTime() - then.getTime()) / 1000);
  if (seconds < 0) return "just now";
  if (seconds < 90) return `${seconds}s ago`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 90) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 36) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  return `${days}d ago`;
}

/** `{"scanned": 12, "found": 3}` → `"scanned 12 · found 3"`. Empty → null. */
export function summaryText(summary: Record<string, number> | null | undefined): string | null {
  if (!summary) return null;
  const parts = Object.entries(summary).map(([key, value]) => `${key.replaceAll("_", " ")} ${value}`);
  return parts.length > 0 ? parts.join(" · ") : null;
}
