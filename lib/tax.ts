/**
 * Types and fetchers for Tax Prep.
 *
 * Mirrors `backend/src/amoeba_api/services/tax_prep.py`. Two things about the
 * shapes here are deliberate rather than incidental:
 *
 * * **Money is a string, always.** Every amount arrives as a decimal string
 *   and stays one. Parsing it into a `number` would round a figure that has to
 *   tie to a posted journal entry, so nothing in this file calls `Number()` on
 *   an amount — the screen formats the digits it was given.
 * * **Every total is keyed by currency.** Amoeba does not convert, so there is
 *   no single "net due"; there is one per currency, and `currencies` gives the
 *   order to render them in.
 *
 * `lib/accounting.ts` already owns the tax *periods* route (the period picker
 * reads from it). This module adds only what Tax Prep needs on top.
 */

import type { ApiResponse } from "@/lib/api";
import { ApiProblemError } from "@/lib/api";

/** The calls the Tax Prep screen makes. A structural subset of the app client. */
export type TaxPrepClient = {
  get<T>(path: string): Promise<ApiResponse<T>>;
  downloadBlob(path: string): Promise<{ blob: Blob; filename: string; contentType: string }>;
};

export type TaxDirection = "input" | "output" | "neutral";

export type TaxPrepPeriod = {
  id: string;
  period_code: string;
  tax_year: number;
  starts_on: string;
  ends_on: string;
  status: string;
  basis: string;
  jurisdiction: string | null;
  locked_at: string | null;
};

/** One option in the period picker, as `GET .../tax-periods` returns it. */
export type TaxPeriodOption = {
  id: string;
  period_code: string;
  tax_year: number;
  starts_on: string;
  ends_on: string;
  status: string;
  basis: string;
  jurisdiction?: string | null;
};

/** Which rule chose the period on screen. */
export type PeriodSelectedBy = "requested" | "latest_ended" | "latest" | "none";

/** Decimal strings keyed by ISO currency code. */
export type MoneyByCurrency = Record<string, string>;

export type TaxCodeRow = {
  tax_code_id: string | null;
  /** Null when the code was deleted and the row recorded no name. */
  tax_code: string | null;
  direction: TaxDirection | string;
  currency: string;
  /** The rate recorded on the rows themselves; null when it was never recorded. */
  rate: string | null;
  taxable: string;
  tax: string;
  recoverable: string;
  document_count: number;
};

/** Rows this period holds that no total could include, and why. */
export type ExcludedTransactions = {
  /** Their journal entry exists but is not posted. */
  unposted: number;
  /** They have no journal entry at all, so nothing traces them. */
  untraced: number;
};

export type TaxReadiness = {
  held_review_items: number;
  unposted_bills: number;
  unposted_invoices: number;
  unreconciled_bank_accounts: number;
  clear: boolean;
  /** False when the counts are a floor rather than the whole answer. */
  complete: boolean;
  held_by_reason: Record<string, number>;
  held_items: { id: string; source_type: string; reason_code: string; detail: string }[];
  bank_accounts: { bank_account_id: string; account_name: string; reconciled_through: string | null }[];
  draft_bills: { id: string; bill_number: string; vendor_name?: string | null; bill_date: string }[];
  draft_invoices: { id: string; invoice_number: string; customer_name?: string | null; issue_date: string }[];
  /** Accounts with no statement lines and no posted activity by period end: nothing to reconcile. */
  bank_accounts_without_data?: { bank_account_id: string; account_name: string }[];
  /** True when the period looks empty while the mailbox or an intake job is not running. */
  intake_not_running?: boolean;
  intake_health?: {
    posted_entries_in_period: number;
    period_looks_empty: boolean;
    problems: { key: string; title: string; detail: string; href?: string | null }[];
    holds_close: boolean;
    warning: string | null;
  };
};

export type TaxPrepSummary = {
  /** Null when the business has no tax periods yet. */
  period: TaxPrepPeriod | null;
  period_selected_by: PeriodSelectedBy;
  /** Present only when `period` is null. */
  message?: string;
  currencies?: string[];
  output_tax?: MoneyByCurrency;
  input_tax?: MoneyByCurrency;
  recoverable_input_tax?: MoneyByCurrency;
  net_due?: MoneyByCurrency;
  /** Tax on a code with no reporting direction: in neither total above. */
  neutral_tax?: MoneyByCurrency;
  taxable_amount?: MoneyByCurrency;
  transaction_count?: number;
  excluded_transactions?: ExcludedTransactions;
  by_tax_code?: TaxCodeRow[];
  readiness?: TaxReadiness;
};

export type TaxTransaction = {
  id: string;
  transaction_date: string;
  direction: TaxDirection | string;
  currency: string;
  taxable_amount: string;
  tax_amount: string;
  recoverable_amount: string;
  tax_code: string | null;
  tax_code_id: string | null;
  rate: string | null;
  source_type: string;
  source_id: string;
  /** The number on the document; null when the source row is gone. */
  source_number: string | null;
  journal_entry_id: string | null;
  journal_line_id: string | null;
  entry_number: string | null;
  entry_date: string | null;
};

export type TaxTransactionPage = {
  period: TaxPrepPeriod | null;
  period_selected_by?: PeriodSelectedBy;
  transactions: TaxTransaction[];
  /** Pass back as `before` for the next (older) page; null at the end. */
  next_cursor: string | null;
  limit: number;
  filters: Record<string, string>;
};

export type TaxTransactionFilters = {
  direction?: TaxDirection | "";
  tax_code_id?: string;
};

function base(businessId: string) {
  return `/v1/businesses/${encodeURIComponent(businessId)}/tax-prep`;
}

/** Only non-empty values are sent, so a cleared filter disappears entirely. */
export function taxQuery(values: Record<string, string | number | null | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value === undefined || value === null) continue;
    const text = String(value).trim();
    if (text) params.set(key, text);
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

/**
 * The business's tax periods, newest first — the period picker's options.
 *
 * `lib/accounting.ts` also reads this route, for the Tax Periods screen's own
 * lock controls. It is read through the narrow client here so the Tax Prep
 * screen needs nothing but `get` and `downloadBlob`.
 */
export function listTaxPeriodOptions(
  client: TaxPrepClient,
  businessId: string
): Promise<TaxPeriodOption[]> {
  return client
    .get<TaxPeriodOption[]>(`/v1/businesses/${encodeURIComponent(businessId)}/tax-periods`)
    .then((response) => response.data);
}

export function getTaxPrep(
  client: TaxPrepClient,
  businessId: string,
  periodId?: string | null
): Promise<TaxPrepSummary> {
  return client
    .get<TaxPrepSummary>(`${base(businessId)}${taxQuery({ period_id: periodId })}`)
    .then((response) => response.data);
}

export function listTaxTransactions(
  client: TaxPrepClient,
  businessId: string,
  periodId: string | null | undefined,
  filters: TaxTransactionFilters,
  options: { before?: string | null; limit?: number } = {}
): Promise<TaxTransactionPage> {
  return client
    .get<TaxTransactionPage>(
      `${base(businessId)}/transactions${taxQuery({
        period_id: periodId,
        direction: filters.direction,
        tax_code_id: filters.tax_code_id,
        before: options.before,
        limit: options.limit
      })}`
    )
    .then((response) => response.data);
}

export function taxPrepExportPath(businessId: string, periodId?: string | null): string {
  return `${base(businessId)}/export.csv${taxQuery({ period_id: periodId })}`;
}

/**
 * Download the period's CSV. `truncated` is read from the file's own trailing
 * note, which the server writes when it stops at its row cap — the same way
 * the audit export reports it.
 */
export async function exportTaxPrep(
  client: TaxPrepClient,
  businessId: string,
  periodId?: string | null
): Promise<{ blob: Blob; filename: string; truncated: boolean }> {
  const { blob, filename } = await client.downloadBlob(taxPrepExportPath(businessId, periodId));
  let truncated = false;
  try {
    const tail = await readText(blob.slice(Math.max(0, blob.size - 600)));
    truncated = tail.includes("# Truncated");
  } catch {
    truncated = false;
  }
  return { blob, filename, truncated };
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

/** The server's `detail` is written for a person to read; prefer it. */
export function messageFor(caught: unknown): string {
  if (caught instanceof ApiProblemError) return caught.detail || caught.title;
  if (caught instanceof Error && caught.message) return caught.message;
  return "Something went wrong.";
}

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------

/**
 * A decimal string as money, without ever becoming a float.
 *
 * The integer and fraction parts are handled as text: the fraction is padded
 * or cut to two places, and the integer part gets thousands separators by
 * grouping its digits. `Number(value).toFixed(2)` would be shorter and would
 * silently round `9007199254740993.01`.
 */
export function formatMoney(value: string | undefined | null, currency?: string): string {
  if (value === undefined || value === null || value === "") return "—";
  const match = /^(-?)(\d+)(?:\.(\d*))?$/.exec(value.trim());
  if (!match) return currency ? `${value} ${currency}` : value;
  const [, sign, whole, fraction = ""] = match;
  const cents = `${fraction}00`.slice(0, 2);
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const amount = `${sign}${grouped}.${cents}`;
  return currency ? `${amount} ${currency}` : amount;
}

/**
 * Whether a decimal string is zero, without parsing it into a float.
 *
 * `"0"`, `"0.000000"` and `"-0.00"` are all zero; anything unparseable is
 * treated as non-zero, so a figure is shown rather than hidden.
 */
export function isZero(value: string | null | undefined): boolean {
  if (value === undefined || value === null || value === "") return true;
  return /^-?0*(?:\.0*)?$/.test(value.trim());
}

/** A recorded rate (`0.20`) as a percentage, or "—" when none was recorded. */
export function formatRate(rate: string | null | undefined): string {
  if (!rate) return "—";
  const parsed = /^(-?\d+)(?:\.(\d*))?$/.exec(rate.trim());
  if (!parsed) return rate;
  // Shift the decimal point two places rather than multiplying by 100.
  const [, whole, fraction = ""] = parsed;
  const digits = `${whole}${`${fraction}00`.slice(0, 2)}`.replace(/^(-?)0+(?=\d)/, "$1");
  const rest = fraction.slice(2).replace(/0+$/, "");
  return `${digits}${rest ? `.${rest}` : ""}%`;
}

/** `YYYY-MM-DD` in UTC, so a period boundary never slides a day. */
const DAY = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  year: "numeric",
  timeZone: "UTC"
});

export function formatDay(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : DAY.format(date);
}

/** "Mar 1 – Mar 31, 2026". */
export function formatRange(period: TaxPrepPeriod): string {
  return `${formatDay(period.starts_on)} – ${formatDay(period.ends_on)}`;
}
