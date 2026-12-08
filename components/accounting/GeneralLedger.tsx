"use client";

import { BookOpen } from "lucide-react";

import type { GeneralLedgerReport } from "@/lib/journals";

export type LedgerAccountOption = {
  id: string;
  account_code: string;
  name: string;
};

export type GeneralLedgerProps = {
  accounts: LedgerAccountOption[];
  selectedAccountId: string | null;
  onSelectAccount: (accountId: string) => void;
  report: GeneralLedgerReport | null;
  range: { dateFrom?: string; dateTo?: string };
  onRangeChange: (range: { dateFrom?: string; dateTo?: string }) => void;
  loading?: boolean;
};

function money(value: string | undefined): string {
  if (value === undefined) return "—";
  const negative = value.trim().startsWith("-");
  const [whole, fraction = ""] = value.replace("-", "").split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const rendered = `${grouped}.${fraction.padEnd(2, "0").slice(0, 2)}`;
  // Parentheses rather than a minus sign: it is the convention an accountant
  // reads a negative balance in, and it survives being skimmed in a column.
  return negative ? `(${rendered})` : rendered;
}

function day(value: string): string {
  const parsed = new Date(`${value}T00:00:00Z`);
  return parsed.toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone: "UTC"
  });
}

export function GeneralLedger({
  accounts,
  selectedAccountId,
  onSelectAccount,
  report,
  range,
  onRangeChange,
  loading = false
}: GeneralLedgerProps) {
  return (
    <section className="grid gap-4">
      <div>
        <p className="m-0 text-teal text-[11px] font-bold tracking-[0.14em] uppercase">
          Accounting
        </p>
        <h2 className="m-0 mt-1 text-[26px]">General Ledger</h2>
        <p className="m-0 mt-1.5 text-muted text-sm">
          One account at a time, in date order, with the balance running as it
          goes. This is what a figure on the trial balance is made of.
        </p>
      </div>

      <div className="grid grid-cols-[minmax(220px,1fr)_auto_auto] gap-3 items-end max-[720px]:grid-cols-1">
        <label className="grid gap-1 text-xs text-muted">
          Account
          <select
            value={selectedAccountId ?? ""}
            onChange={(event) => onSelectAccount(event.target.value)}
            className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
          >
            <option value="">Choose an account…</option>
            {accounts.map((account) => (
              <option key={account.id} value={account.id}>
                {account.account_code} · {account.name}
              </option>
            ))}
          </select>
        </label>
        <label className="grid gap-1 text-xs text-muted">
          From
          <input
            type="date"
            value={range.dateFrom ?? ""}
            onChange={(event) => onRangeChange({ ...range, dateFrom: event.target.value })}
            className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
          />
        </label>
        <label className="grid gap-1 text-xs text-muted">
          To
          <input
            type="date"
            value={range.dateTo ?? ""}
            onChange={(event) => onRangeChange({ ...range, dateTo: event.target.value })}
            className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
          />
        </label>
      </div>

      {loading ? (
        <p className="m-0 text-muted text-sm" aria-live="polite">Loading the ledger…</p>
      ) : !report ? (
        <div className="grid place-items-center gap-2 p-8 rounded border border-dashed border-line text-center">
          <BookOpen size={22} className="text-muted" aria-hidden="true" />
          <h3 className="m-0">Pick an account</h3>
          <p className="m-0 text-muted text-sm max-w-md">
            Choose an account above to see every line that has hit it.
          </p>
        </div>
      ) : (
        <div className="grid gap-3">
          <div className="flex items-baseline gap-3 flex-wrap">
            <h3 className="m-0">
              <span className="font-mono text-sm text-muted">{report.account_code}</span>{" "}
              {report.account_name}
            </h3>
            <span className="text-muted text-xs">
              {report.normal_balance === "debit" ? "Debit-normal" : "Credit-normal"}
            </span>
          </div>

          <div className="overflow-x-auto rounded border border-line">
            <table className="w-full text-sm border-collapse">
              <thead>
                <tr className="text-muted text-xs">
                  <th scope="col" className="p-2 text-left font-normal">Date</th>
                  <th scope="col" className="p-2 text-left font-normal">Entry</th>
                  <th scope="col" className="p-2 text-left font-normal">Description</th>
                  <th scope="col" className="p-2 text-right font-normal">Debit</th>
                  <th scope="col" className="p-2 text-right font-normal">Credit</th>
                  <th scope="col" className="p-2 text-right font-normal">Balance</th>
                </tr>
              </thead>
              <tbody>
                {/* The opening balance is a row, not a footnote: a filtered
                    ledger that starts at zero misstates every balance under it. */}
                <tr className="border-t border-line text-muted">
                  <td className="p-2" colSpan={5}>
                    Opening balance{report.date_from ? ` at ${day(report.date_from)}` : ""}
                  </td>
                  <td className="p-2 text-right tabular-nums">{money(report.opening_balance)}</td>
                </tr>
                {report.lines.map((line) => (
                  <tr key={line.id} className="border-t border-line">
                    <td className="p-2 whitespace-nowrap">{day(line.entry_date)}</td>
                    <td className="p-2 font-mono text-xs whitespace-nowrap">{line.entry_number}</td>
                    <td className="p-2 text-muted">
                      {line.entry_description ?? line.description ?? "—"}
                      {line.party_name ? <span className="block text-xs">{line.party_name}</span> : null}
                    </td>
                    <td className="p-2 text-right tabular-nums">
                      {Number(line.debit) ? money(line.debit) : "—"}
                    </td>
                    <td className="p-2 text-right tabular-nums">
                      {Number(line.credit) ? money(line.credit) : "—"}
                    </td>
                    <td className="p-2 text-right tabular-nums">{money(line.running_balance)}</td>
                  </tr>
                ))}
                {report.lines.length === 0 ? (
                  <tr className="border-t border-line">
                    <td className="p-3 text-center text-muted" colSpan={6}>
                      No activity in this range.
                    </td>
                  </tr>
                ) : null}
              </tbody>
              <tfoot>
                <tr className="border-t border-line font-bold">
                  <td className="p-2" colSpan={3}>Closing balance</td>
                  <td className="p-2 text-right tabular-nums">{money(report.total_debit)}</td>
                  <td className="p-2 text-right tabular-nums">{money(report.total_credit)}</td>
                  <td className="p-2 text-right tabular-nums">{money(report.closing_balance)}</td>
                </tr>
              </tfoot>
            </table>
          </div>
        </div>
      )}
    </section>
  );
}

export default GeneralLedger;
