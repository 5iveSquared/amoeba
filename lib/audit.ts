import type { ApiResponse } from "@/lib/api";

/** The two calls the audit screen makes. A subset of the app's API client. */
export type AuditClient = {
  get<T>(path: string): Promise<ApiResponse<T>>;
  downloadBlob(path: string): Promise<{ blob: Blob; filename: string; contentType: string }>;
};

export type AuditActorType = "user" | "agent" | "system";
export type AuditRisk = "low" | "medium" | "high" | "critical";

/** One row of `amoeba.audit_events`, as the browse endpoint shapes it. */
export type AuditEvent = {
  id: string;
  /** Per-business append order. Strictly increasing; the paging cursor. */
  sequence: number;
  occurred_at: string;
  actor_type: AuditActorType | string;
  /** The user profile or agent id, whichever acted. */
  actor_id: string | null;
  /** Profile name or agent name, resolved server-side. */
  actor_name: string;
  action_key: string;
  resource_type: string | null;
  resource_id: string | null;
  risk_level: AuditRisk | string;
  request_id: string | null;
  before_state: unknown;
  after_state: unknown;
  metadata: Record<string, unknown>;
};

export type AuditEventPage = {
  events: AuditEvent[];
  /** Pass back as `before` for the next (older) page; null at the end. */
  next_cursor: string | null;
  limit: number;
  filters: Record<string, string>;
  /** Whether the caller holds `audit.export`. */
  can_export: boolean;
};

export type AuditFilters = {
  actor?: string;
  actor_type?: AuditActorType | "";
  /** Action key prefix, case-insensitive. */
  action?: string;
  resource_type?: string;
  risk?: AuditRisk | "";
  /** ISO timestamp, inclusive. */
  from?: string;
  /** ISO timestamp, exclusive. */
  to?: string;
};

export function auditQuery(filters: AuditFilters, extra: Record<string, string | number | undefined> = {}): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries({ ...filters, ...extra })) {
    if (value === undefined || value === null) continue;
    const text = String(value).trim();
    if (text) params.set(key, text);
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

function base(businessId: string) {
  return `/v1/businesses/${encodeURIComponent(businessId)}/audit-events`;
}

export function listAuditEvents(
  client: AuditClient,
  businessId: string,
  filters: AuditFilters,
  options: { before?: string | null; limit?: number } = {}
): Promise<AuditEventPage> {
  return client
    .get<AuditEventPage>(
      `${base(businessId)}${auditQuery(filters, {
        before: options.before ?? undefined,
        limit: options.limit
      })}`
    )
    .then((response) => response.data);
}

export function auditExportPath(businessId: string, filters: AuditFilters): string {
  return `${base(businessId)}/export.csv${auditQuery(filters)}`;
}

function readText(blob: Blob): Promise<string> {
  if (typeof blob.text === "function") return blob.text();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result ?? ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
  });
}

/**
 * Fetch the filtered trail as CSV. `truncated` is read from the file's own
 * trailing note, which the server writes when it stops at its row cap.
 */
export async function exportAuditEvents(
  client: AuditClient,
  businessId: string,
  filters: AuditFilters
): Promise<{ blob: Blob; filename: string; truncated: boolean }> {
  const { blob, filename } = await client.downloadBlob(auditExportPath(businessId, filters));
  let truncated = false;
  try {
    const tail = await readText(blob.slice(Math.max(0, blob.size - 400)));
    truncated = tail.includes("# Truncated");
  } catch {
    truncated = false;
  }
  return { blob, filename, truncated };
}
