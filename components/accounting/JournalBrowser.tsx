"use client";

import { useState } from "react";
import { ChevronDown, ChevronRight, ScrollText } from "lucide-react";

import type { JournalEntryDetail, JournalEntrySummary } from "@/lib/journals";

export type JournalBrowserProps = {
  entries: JournalEntrySummary[];
  /** Detail for entries the user has opened, keyed by entry id. */
  openEntries: Record<string, JournalEntryDetail | undefined>;
  onToggleEntry: (entryId: string) => void;
  onFilterChange: (filters: { dateFrom?: string; dateTo?: string; sourceType?: string }) => void;
  filters: { dateFrom?: string; dateTo?: string; sourceType?: string };
  loadingEntryId?: string | null;
};

/** Money arrives as a decimal string and is shown as one. */
function money(value: string | undefined): string {
  if (value === undefined) return "—";
  const [whole, fraction = ""] = value.split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${grouped}.${fraction.padEnd(2, "0").slice(0, 2)}`;
}

function day(value: string): string {
  // Bare YYYY-MM-DD parses as UTC midnight; formatting it locally would show a
  // January entry as December for anyone west of Greenwich.
  const parsed = new Date(`${value}T00:00:00Z`);
  return parsed.toLocaleDateString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone: "UTC"
  });
}

const SOURCE_LABELS: Record<string, string> = {
  invoice: "Invoice",
  invoice_void: "Invoice void",
  vendor_bill: "Vendor bill",
  vendor_bill_void: "Vendor bill void",
  vendor_bill_reset: "Vendor bill reset",
  vendor_bill_payment: "Bill payment",
  payment: "Payment"
};

function sourceLabel(value: string | undefined): string {
  if (!value) return "Manual";
  return SOURCE_LABELS[value] ?? value.replace(/_/g, " ");
}

export function JournalBrowser({
  entries,
  openEntries,
  onToggleEntry,
  onFilterChange,
  filters,
  loadingEntryId = null
}: JournalBrowserProps) {
  const [showFilters, setShowFilters] = useState(false);

  return (
    <section className="grid gap-4">
      <div>
        <p className="m-0 text-teal text-[11px] font-bold tracking-[0.14em] uppercase">
          Accounting
        </p>
        <h2 className="m-0 mt-1 text-[26px]">Journal</h2>
        <p className="m-0 mt-1.5 text-muted text-sm">
          Every entry Amoeba has posted, newest first. Open one to see the lines
          it wrote and the accounts they hit.
        </p>
      </div>

      <div className="flex items-center justify-between gap-3 flex-wrap">
        <button
          type="button"
          onClick={() => setShowFilters((current) => !current)}
          className="inline-flex items-center gap-2 h-9 px-3 rounded border border-line text-sm text-[#bfd0d1] hover:border-teal/30 hover:bg-white/[0.03] hover:text-text"
          aria-expanded={showFilters}
        >
          {showFilters ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronRight size={15} aria-hidden="true" />}
          Filters
        </button>
        <p className="m-0 text-muted text-xs">
          {entries.length} {entries.length === 1 ? "entry" : "entries"}
        </p>
      </div>

      {showFilters ? (
        <div className="grid grid-cols-3 gap-3 p-3 rounded border border-line bg-[rgba(12,20,24,0.6)] max-[720px]:grid-cols-1">
          <label className="grid gap-1 text-xs text-muted">
            From
            <input
              type="date"
              value={filters.dateFrom ?? ""}
              onChange={(event) => onFilterChange({ ...filters, dateFrom: event.target.value })}
              className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
            />
          </label>
          <label className="grid gap-1 text-xs text-muted">
            To
            <input
              type="date"
              value={filters.dateTo ?? ""}
              onChange={(event) => onFilterChange({ ...filters, dateTo: event.target.value })}
              className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
            />
          </label>
          <label className="grid gap-1 text-xs text-muted">
            Source
            <select
              value={filters.sourceType ?? ""}
              onChange={(event) => onFilterChange({ ...filters, sourceType: event.target.value })}
              className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
            >
              <option value="">Everything</option>
              {Object.entries(SOURCE_LABELS).map(([value, label]) => (
                <option key={value} value={value}>{label}</option>
              ))}
            </select>
          </label>
        </div>
      ) : null}

      {entries.length === 0 ? (
        <div className="grid place-items-center gap-2 p-8 rounded border border-dashed border-line text-center">
          <ScrollText size={22} className="text-muted" aria-hidden="true" />
          <h3 className="m-0">No entries here</h3>
          <p className="m-0 text-muted text-sm max-w-md">
            Nothing has posted in this range. Posting a bill or an invoice writes
            its entry here.
          </p>
        </div>
      ) : (
        <div className="grid gap-2">
          {entries.map((entry) => {
            const detail = openEntries[entry.id];
            const isOpen = detail !== undefined;
            const balanced = entry.total_debit === entry.total_credit;
            return (
              <article
                key={entry.id}
                className="rounded border border-line bg-[rgba(12,20,24,0.65)]"
                aria-label={`Entry ${entry.entry_number}`}
              >
                <button
                  type="button"
                  onClick={() => onToggleEntry(entry.id)}
                  aria-expanded={isOpen}
                  className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-3 w-full p-3 text-left rounded hover:bg-white/[0.03]"
                >
                  {isOpen ? <ChevronDown size={15} aria-hidden="true" /> : <ChevronRight size={15} aria-hidden="true" />}
                  <span className="grid gap-0.5 min-w-0">
                    <span className="flex items-center gap-2 flex-wrap">
                      <strong className="font-mono text-sm">{entry.entry_number}</strong>
                      <span className="text-muted text-xs">{day(entry.entry_date)}</span>
                      {entry.journal_code ? (
                        <span className="px-1.5 rounded border border-line text-[11px] text-muted">
                          {entry.journal_code}
                        </span>
                      ) : null}
                      <span className="text-[11px] text-muted">{sourceLabel(entry.source_type)}</span>
                    </span>
                    <span className="truncate text-muted text-xs">{entry.description ?? "—"}</span>
                  </span>
                  <span className="grid justify-items-end gap-0.5">
                    <span className="tabular-nums">{money(entry.total_debit)}</span>
                    {/* An entry whose sides disagree is a defect, and the
                        journal is where someone would notice it. */}
                    {balanced ? (
                      <span className="text-muted text-[11px]">
                        {entry.line_count} {entry.line_count === 1 ? "line" : "lines"}
                      </span>
                    ) : (
                      <span className="text-amber text-[11px]">Does not balance</span>
                    )}
                  </span>
                </button>

                {isOpen ? (
                  <div className="px-3 pb-3">
                    <div className="overflow-x-auto rounded border border-line">
                      <table className="w-full text-sm border-collapse">
                        <thead>
                          <tr className="text-muted text-xs">
                            <th scope="col" className="p-2 text-left font-normal">Account</th>
                            <th scope="col" className="p-2 text-left font-normal">Description</th>
                            <th scope="col" className="p-2 text-right font-normal">Debit</th>
                            <th scope="col" className="p-2 text-right font-normal">Credit</th>
                          </tr>
                        </thead>
                        <tbody>
                          {detail?.lines.map((line) => (
                            <tr key={line.id} className="border-t border-line">
                              <td className="p-2">
                                <span className="font-mono text-xs">{line.account_code ?? "—"}</span>
                                <span className="block text-muted text-xs">{line.account_name ?? ""}</span>
                              </td>
                              <td className="p-2 text-muted">
                                {line.description ?? "—"}
                                {line.party_name ? (
                                  <span className="block text-xs">{line.party_name}</span>
                                ) : null}
                              </td>
                              <td className="p-2 text-right tabular-nums">
                                {Number(line.debit) ? money(line.debit) : "—"}
                              </td>
                              <td className="p-2 text-right tabular-nums">
                                {Number(line.credit) ? money(line.credit) : "—"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                        <tfoot>
                          <tr className="border-t border-line font-bold">
                            <td className="p-2" colSpan={2}>Total</td>
                            <td className="p-2 text-right tabular-nums">{money(entry.total_debit)}</td>
                            <td className="p-2 text-right tabular-nums">{money(entry.total_credit)}</td>
                          </tr>
                        </tfoot>
                      </table>
                    </div>
                  </div>
                ) : loadingEntryId === entry.id ? (
                  <p className="px-3 pb-3 m-0 text-muted text-xs" aria-live="polite">
                    Loading lines…
                  </p>
                ) : null}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}

export default JournalBrowser;
