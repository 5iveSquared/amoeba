import type { ReactNode } from "react";
import { Panel } from "@/components/ui/Panel";

/**
 * The month-end close agent's report, as a checklist a person can read.
 *
 * Every count and amount here was computed by the backend's checklist tool;
 * this component only lays them out. Money arrives as decimal strings and is
 * never turned into a float — it is only regrouped for reading.
 */

type Money = string;

export type CloseChecklist = {
  period: { month: string; start: string; end: string };
  clear: boolean;
  blocking: string[];
  already_locked?: boolean;
  unreconciled_bank_accounts: {
    count: number;
    accounts_checked?: number;
    accounts: Array<{
      bank_account_id: string;
      account_name: string;
      ledger_account_code?: string | null;
      reconciled_through: string | null;
      unmatched_lines_in_period: number;
      unmatched_lines_through_period_end: number;
    }>;
    /** Accounts with no statement lines and no posted activity: nothing to reconcile. */
    accounts_without_data_count?: number;
    accounts_without_data?: Array<{
      bank_account_id: string;
      account_name: string;
      ledger_account_code?: string | null;
    }>;
  };
  held_review_items: {
    count: number;
    by_reason: Record<string, number>;
  };
  draft_documents: {
    count: number;
    complete?: boolean;
    bills: { count: number; totals_by_currency: Record<string, Money> };
    invoices: { count: number; totals_by_currency: Record<string, Money> };
  };
  trial_balance: { balanced: boolean; difference: Money; currency: string };
  unusual_movements: {
    count: number;
    rule: string;
    compared_months?: string[];
    accounts: Array<{
      account_code: string;
      account_name: string;
      movement: Money;
      prior_average: Money;
      difference_from_average: Money;
      new_activity?: boolean;
    }>;
  };
  profit_and_loss: {
    currency: string;
    income_total: Money;
    expense_total: Money;
    net_profit: Money;
  };
  /** Absent on reports written before the section existed. */
  intake_health?: {
    posted_entries_in_period: number;
    bank_accounts_without_data: number;
    period_looks_empty: boolean;
    problems: Array<{ key: string; title: string; detail: string; href?: string | null }>;
    holds_close: boolean;
    warning: string | null;
  };
};

export type CloseReportData = {
  kind: "month_end_close";
  period: { month: string; start: string; end: string };
  clear: boolean;
  checklist: CloseChecklist;
  summary: string;
  lock_requested: boolean;
  lock_approval_request_ids?: string[];
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** The close report inside a run's output, or null when there is none to show. */
export function closeReportFrom(output: unknown): CloseReportData | null {
  if (!isRecord(output)) return null;
  const report = output.close_report;
  if (!isRecord(report) || report.kind !== "month_end_close") return null;
  const checklist = report.checklist;
  if (
    !isRecord(checklist) ||
    typeof checklist.clear !== "boolean" ||
    !isRecord(checklist.period) ||
    !isRecord(checklist.unreconciled_bank_accounts) ||
    !isRecord(checklist.held_review_items) ||
    !isRecord(checklist.draft_documents) ||
    !isRecord(checklist.trial_balance) ||
    !isRecord(checklist.unusual_movements) ||
    !isRecord(checklist.profit_and_loss)
  ) {
    return null;
  }
  return report as unknown as CloseReportData;
}

/**
 * A decimal string regrouped for reading: thousands separators, and trailing
 * zeros trimmed to two decimals ("120.100000" → "120.10"). Digits that carry
 * value are never dropped, so nothing is rounded.
 */
export function formatMoneyString(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!match) return value;
  const [, sign, whole, fraction = ""] = match;
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const trimmed = fraction.replace(/0+$/, "").padEnd(2, "0");
  return `${sign}${grouped}.${trimmed}`;
}

function monthLabel(month: string): string {
  const [year, number] = month.split("-").map(Number);
  if (!year || !number) return month;
  return new Date(Date.UTC(year, number - 1, 1)).toLocaleString("en-US", {
    month: "long",
    year: "numeric",
    timeZone: "UTC"
  });
}

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

function totals(byCurrency: Record<string, Money>): string {
  const entries = Object.entries(byCurrency);
  return entries.length === 0 ? "" : entries.map(([currency, amount]) => `${formatMoneyString(amount)} ${currency}`).join(" · ");
}

function ChecklistItem({
  title,
  count,
  tone,
  children
}: {
  title: string;
  count: number | string;
  tone: "ok" | "block" | "review";
  children?: ReactNode;
}) {
  const toneClass = tone === "ok" ? "text-green" : tone === "block" ? "text-amber" : "text-[#9b7cff]";
  const mark = tone === "ok" ? "✓" : tone === "block" ? "!" : "?";
  return (
    <li className="rounded border border-teal/[0.14] bg-[#0d2029] p-3" aria-label={title}>
      <div className="flex items-start justify-between gap-3">
        <h3 className="m-0 flex items-center gap-2 text-sm">
          <span aria-hidden className={`inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-current text-[11px] font-bold ${toneClass}`}>
            {mark}
          </span>
          {title}
        </h3>
        <span className={`text-sm font-semibold tabular-nums ${toneClass}`} data-testid="checklist-count">
          {count}
        </span>
      </div>
      {children ? <div className="mt-2 pl-7 text-xs text-muted">{children}</div> : null}
    </li>
  );
}

export function CloseReport({ report }: { report: CloseReportData }) {
  const { checklist } = report;
  const bank = checklist.unreconciled_bank_accounts;
  const held = checklist.held_review_items;
  const drafts = checklist.draft_documents;
  const tb = checklist.trial_balance;
  const unusual = checklist.unusual_movements;
  const pnl = checklist.profit_and_loss;
  const intake = checklist.intake_health;
  const withoutData = bank.accounts_without_data ?? [];
  const month = monthLabel(checklist.period.month);

  return (
    <Panel aria-label="Close report">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="m-0">Close report · {month}</h2>
          <p className="m-0 mt-0.5 text-xs text-muted">
            {checklist.period.start} to {checklist.period.end}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {report.clear ? (
            <span className="rounded-full border border-green/40 bg-green/10 px-2.5 py-1 text-xs font-semibold text-green">
              Clear to close
            </span>
          ) : (
            <span className="rounded-full border border-amber/40 bg-amber/10 px-2.5 py-1 text-xs font-semibold text-amber">
              Not clear to close
            </span>
          )}
          {checklist.already_locked ? (
            <span className="rounded-full border border-teal/30 px-2.5 py-1 text-xs text-muted">Period already locked</span>
          ) : report.lock_requested ? (
            <span className="rounded-full border border-amber/30 px-2.5 py-1 text-xs text-amber">
              Lock requested — needs approval
            </span>
          ) : null}
        </div>
      </div>

      {report.summary ? (
        <p className="m-0 mt-3 whitespace-pre-wrap text-sm text-text">{report.summary}</p>
      ) : null}

      <div className="mt-3 grid grid-cols-3 gap-3.5 rounded border border-teal/[0.14] p-3 max-[700px]:grid-cols-1">
        {(
          [
            ["Income", pnl.income_total],
            ["Expenses", pnl.expense_total],
            ["Net profit", pnl.net_profit]
          ] as const
        ).map(([label, amount]) => (
          <div key={label} className="min-w-0">
            <div className="text-faint text-[10px] uppercase tracking-[0.06em]">{label}</div>
            <div className="mt-0.5 text-sm font-semibold tabular-nums text-text">
              {formatMoneyString(amount)} <span className="text-faint font-normal">{pnl.currency}</span>
            </div>
          </div>
        ))}
        <p className="m-0 col-span-full text-[11px] text-faint">Profit and loss for the period, posted entries only.</p>
      </div>

      <ul className="m-0 mt-3 grid list-none gap-2 p-0">
        <ChecklistItem
          title={`Bank accounts not reconciled through ${checklist.period.end}`}
          count={bank.count}
          tone={bank.count ? "block" : "ok"}
        >
          {bank.accounts.length ? (
            <ul className="m-0 grid list-none gap-1 p-0">
              {bank.accounts.map((account) => (
                <li key={account.bank_account_id}>
                  <span className="text-text">{account.account_name}</span>
                  {" — "}
                  {account.reconciled_through ? `reconciled through ${account.reconciled_through}` : "never reconciled"}
                  {", "}
                  {plural(account.unmatched_lines_in_period, "unmatched line")} this period
                </li>
              ))}
            </ul>
          ) : null}
          {withoutData.length ? (
            <p className="m-0 mt-1">
              {plural(bank.accounts_without_data_count ?? withoutData.length, "account")} with nothing to reconcile — no
              statement lines or posted activity: {withoutData.map((account) => account.account_name).join(", ")}
            </p>
          ) : null}
        </ChecklistItem>

        {intake ? (
          <ChecklistItem
            title="Intake — mailbox and scheduled jobs"
            count={intake.problems.length ? plural(intake.problems.length, "problem") : "Running"}
            tone={intake.holds_close ? "block" : intake.problems.length ? "review" : "ok"}
          >
            {intake.warning || intake.problems.length ? (
              <>
                {intake.warning ? <p className="m-0 text-amber">{intake.warning}</p> : null}
                {intake.problems.length ? (
                  <ul className="m-0 mt-1 grid list-none gap-1 p-0">
                    {intake.problems.map((problem, index) => (
                      <li key={`${problem.key}-${index}`}>
                        <span className="text-text">{problem.title}</span>
                        {" — "}
                        {problem.detail}
                      </li>
                    ))}
                  </ul>
                ) : null}
                {intake.holds_close ? null : (
                  <p className="m-0 mt-1.5 text-faint">
                    The period has posted entries, so these do not block the close.
                  </p>
                )}
              </>
            ) : null}
          </ChecklistItem>
        ) : null}

        <ChecklistItem title="Held review items" count={held.count} tone={held.count ? "block" : "ok"}>
          {held.count
            ? Object.entries(held.by_reason)
                .map(([reason, count]) => `${reason.replaceAll("_", " ")}: ${count}`)
                .join(" · ")
            : null}
        </ChecklistItem>

        <ChecklistItem
          title="Draft bills and invoices dated in the period"
          count={drafts.count}
          tone={drafts.count ? "block" : "ok"}
        >
          {drafts.count ? (
            <>
              {plural(drafts.bills.count, "bill")}
              {drafts.bills.count ? ` (${totals(drafts.bills.totals_by_currency)})` : ""}
              {" · "}
              {plural(drafts.invoices.count, "invoice")}
              {drafts.invoices.count ? ` (${totals(drafts.invoices.totals_by_currency)})` : ""}
              {drafts.complete === false ? " · not every bill could be read" : ""}
            </>
          ) : null}
        </ChecklistItem>

        <ChecklistItem
          title="Trial balance"
          count={tb.balanced ? "Balanced" : "Out of balance"}
          tone={tb.balanced ? "ok" : "block"}
        >
          {tb.balanced ? null : `Debits and credits differ by ${formatMoneyString(tb.difference)} ${tb.currency}.`}
        </ChecklistItem>

        <ChecklistItem title="Unusual movements to review" count={unusual.count} tone={unusual.count ? "review" : "ok"}>
          {unusual.count ? (
            <>
              <ul className="m-0 grid list-none gap-1 p-0">
                {unusual.accounts.map((account) => (
                  <li key={account.account_code}>
                    <span className="text-text">
                      {account.account_code} {account.account_name}
                    </span>
                    {": "}
                    {formatMoneyString(account.movement)} this period
                    {account.new_activity
                      ? " (no movement in the prior months)"
                      : ` vs ${formatMoneyString(account.prior_average)} average`}
                  </li>
                ))}
              </ul>
              <p className="m-0 mt-1.5 text-faint">{unusual.rule} These do not block the close.</p>
            </>
          ) : null}
        </ChecklistItem>
      </ul>
    </Panel>
  );
}
