import type { ApiResponse } from "@/lib/api";

/**
 * Types and the fetcher for `GET /v1/workspace/briefing`.
 *
 * The home screen this feeds answers three questions in order — what needs
 * you, what happened since you last looked, where the money stands — and the
 * types exist to stop the screen softening any of the server's answers:
 *
 * * Money arrives as decimal strings ("500.000000") and stays that way.
 *   `Number()` on an amount would turn the books into floats, so nothing here
 *   parses one; `formatMoney` in `lib/money.ts` formats from the digits.
 * * `BriefingFigure.available` is not the same as an amount of zero. A
 *   business with no bank account mapped has no cash balance anyone computed,
 *   and the screen says so rather than printing $0.00.
 * * `first_visit` and `quiet` are the server's verdicts on the window, not
 *   something the component infers from an empty list. "You have never been
 *   here" and "nothing happened" read the same in an empty array and are
 *   different things to say to somebody.
 */

/** Structural client: `AmoebaApiClient` satisfies it; tests pass a mock. */
export type BriefingClient = {
  get<T>(path: string): Promise<ApiResponse<T>>;
};

/** How much consequence a line carries. `critical` stops work arriving. */
export type Severity = "critical" | "high" | "medium" | "low";

/** One currency's share of a figure. Never added to another currency's. */
export type BriefingAmount = {
  currency: string;
  /** A decimal string. Never a number — see the note above. */
  amount: string;
  /** How many documents make up this currency's amount. */
  count: number;
};

export type BriefingFigure = {
  amounts: BriefingAmount[];
  /** False when nothing computed this figure. Not the same as zero. */
  available: boolean;
  unavailable_reason: string | null;
};

export type AttentionItem = {
  key: string;
  business_id: string;
  business_name: string;
  title: string;
  detail: string;
  count: number | null;
  amounts: BriefingAmount[];
  oldest_at: string | null;
  oldest_on: string | null;
  severity: Severity;
  /** An app path, or null when no screen resolves this. */
  href: string | null;
  /** Whether this person holds the authority to act on it themselves. */
  actionable: boolean;
  blocked_reason: string | null;
};

export type BriefingApproval = {
  kind: string;
  id: string;
  business_id: string;
  business_name: string;
  title: string;
  summary: string;
  risk_level: string;
  created_at: string;
  expires_at: string | null;
  can_decide: boolean;
  blocked_reason: string | null;
  href: string;
};

export type NeedsYou = {
  items: AttentionItem[];
  total: number;
  actionable: number;
  approvals: BriefingApproval[];
};

export type BriefingEvent = {
  key: string;
  business_id: string;
  business_name: string;
  title: string;
  detail: string;
  count: number;
  amounts: BriefingAmount[];
  at: string | null;
  href: string | null;
};

export type SinceLastSeen = {
  /** True when this person has never read a briefing. There is no window.  */
  first_visit: boolean;
  window_start: string | null;
  window_end: string;
  /** True when the window is real and nothing happened in it. */
  quiet: boolean;
  events: BriefingEvent[];
};

export type CashAccount = {
  bank_account_id: string;
  account_name: string;
  bank_name: string | null;
  currency: string;
  /** Null when the briefing did not read this currency's ledger. */
  ledger_balance: string | null;
  ledger_account_code: string | null;
  has_statement_data: boolean;
  ties: boolean;
};

export type PeriodFigures = {
  date_from: string;
  date_to: string;
  income: string;
  expenses: string;
  net_profit: string;
  /** Zero means nothing was posted, not that the result came to zero. */
  posted_lines: number;
};

export type MonthComparison = {
  currency: string;
  this_month: PeriodFigures;
  last_month: PeriodFigures;
};

export type MoneyForBusiness = {
  business_id: string;
  business_name: string;
  base_currency: string;
  cash: BriefingFigure;
  cash_accounts: CashAccount[];
  receivable_outstanding: BriefingFigure;
  receivable_overdue: BriefingFigure;
  payable_outstanding: BriefingFigure;
  payable_overdue: BriefingFigure;
  months: MonthComparison[];
};

export type Briefing = {
  scope: { business_id: string; business_count: number };
  businesses: Array<{ id: string; display_name: string }>;
  generated_at: string;
  needs_you: NeedsYou;
  since_last_seen: SinceLastSeen;
  money: MoneyForBusiness[];
};

export function getBriefing(
  client: BriefingClient,
  businessId: string
): Promise<Briefing> {
  return client
    .get<Briefing>(
      `/v1/workspace/briefing?business_id=${encodeURIComponent(businessId)}`
    )
    .then((response) => response.data);
}

/** The server's problem detail, or something honest when there is none. */
export function messageFor(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
  }
  if (error instanceof Error && error.message) return error.message;
  return "Something went wrong.";
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric"
  }).format(date);
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit"
  }).format(date);
}

/**
 * How long the window was, in words — "since Tuesday", not a duration in
 * seconds. Null when there is no window to describe.
 */
export function describeWindow(since: SinceLastSeen): string | null {
  if (since.first_visit || !since.window_start) return null;
  const start = new Date(since.window_start);
  const end = new Date(since.window_end);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return null;
  const minutes = Math.round((end.getTime() - start.getTime()) / 60000);
  if (minutes < 2) return "the last minute";
  if (minutes < 120) return `the last ${minutes} minutes`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `the last ${hours} hours`;
  return `the last ${Math.round(hours / 24)} days`;
}
