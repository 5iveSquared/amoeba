"use client";

import { useCallback, useEffect, useId, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardList,
  Download,
  Info,
  Loader2,
  RefreshCw
} from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Field, Select } from "@/components/ui/Form";
import { Panel } from "@/components/ui/Panel";
import { Pill } from "@/components/ui/Pill";
import { Table, Td, Th } from "@/components/ui/Table";
import {
  exportTaxPrep,
  formatDay,
  formatMoney,
  formatRate,
  getTaxPrep,
  isZero,
  listTaxPeriodOptions,
  listTaxTransactions,
  messageFor,
  type TaxDirection,
  type TaxPeriodOption,
  type TaxPrepClient,
  type TaxPrepSummary,
  type TaxReadiness,
  type TaxTransaction
} from "@/lib/tax";

const PAGE_SIZE = 50;

/** Navigation out of this screen: the same `(path, businessId)` the app uses. */
export type Navigate = (path: string, businessId: string, replace?: boolean) => void;

export type TaxPrepProps = {
  businessId: string;
  businessLabel: string;
  /** The app's API client, passed in rather than read from context. */
  client: TaxPrepClient;
  navigate: Navigate;
};

const DIRECTION_LABELS: Record<string, string> = {
  input: "Input (purchases)",
  output: "Output (sales)",
  neutral: "No direction"
};

function directionLabel(direction: string): string {
  return DIRECTION_LABELS[direction] ?? direction;
}

const SOURCE_LABELS: Record<string, string> = {
  vendor_bill: "Bill",
  invoice: "Invoice"
};

function sourceLabel(sourceType: string): string {
  return SOURCE_LABELS[sourceType] ?? sourceType.replace(/_/g, " ");
}

function periodLabel(period: { period_code: string; starts_on: string; ends_on: string }): string {
  return `${period.period_code} · ${formatDay(period.starts_on)} – ${formatDay(period.ends_on)}`;
}

/** Why this period, in the words the server used to choose it. */
const SELECTED_BY_NOTE: Record<string, string> = {
  latest_ended: "Showing the most recent period that has ended.",
  latest: "No period has ended yet, so the newest one is shown.",
  requested: ""
};

function ErrorPanel({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <Panel border="border-amber/30" className="grid gap-2.5 bg-amber/[0.06]">
      <div className="flex items-center gap-2 text-amber text-sm">
        <AlertTriangle size={15} aria-hidden="true" />
        <strong>Could not load this period</strong>
      </div>
      <p className="m-0 text-muted text-sm leading-normal" role="alert">
        {message}
      </p>
      <div>
        <Button variant="ghost" type="button" onClick={onRetry}>
          <RefreshCw size={14} aria-hidden="true" /> Retry loading Tax Prep
        </Button>
      </div>
    </Panel>
  );
}

/**
 * One currency's figures.
 *
 * Nothing is summed across currencies, so each currency gets its own card
 * rather than a single row of totals that would have to pick one of them.
 */
function CurrencyFigures({
  currency,
  summary
}: {
  currency: string;
  summary: TaxPrepSummary;
}) {
  const figures: { label: string; value: string | undefined; note: string }[] = [
    { label: "Output tax", value: summary.output_tax?.[currency], note: "Collected on sales" },
    { label: "Input tax", value: summary.input_tax?.[currency], note: "Paid on purchases" },
    {
      label: "Recoverable input tax",
      value: summary.recoverable_input_tax?.[currency],
      note: "The reclaimable share"
    },
    {
      label: "Net due",
      value: summary.net_due?.[currency],
      note: "Output tax less recoverable input tax"
    }
  ];
  const neutral = summary.neutral_tax?.[currency];
  return (
    <Panel as="article" aria-label={`${currency} figures`} className="grid gap-3">
      <div className="flex items-center justify-between gap-2">
        <h3 className="m-0">{currency}</h3>
        <Pill>Posted records only</Pill>
      </div>
      <div className="grid gap-2.5 grid-cols-4 max-[1100px]:grid-cols-2">
        {figures.map((figure) => (
          <div
            key={figure.label}
            className="p-3 rounded border border-teal/[0.16] bg-white/[0.025]"
          >
            <div className="text-muted text-xs">{figure.label}</div>
            <div className="mt-1.5 text-[22px] font-[760] tabular-nums">
              {formatMoney(figure.value)}
            </div>
            <div className="mt-1 text-faint text-xs leading-normal">{figure.note}</div>
          </div>
        ))}
      </div>
      {neutral && !isZero(neutral) ? (
        <p className="m-0 text-amber text-xs leading-normal">
          {formatMoney(neutral, currency)} of tax was recorded against a code with no reporting
          direction. It is in neither total above.
        </p>
      ) : null}
    </Panel>
  );
}

/**
 * What is standing between this period and a return someone can sign.
 *
 * Each blocked line says plainly what it is and links to the screen that
 * clears it. Nothing here is an estimate: every count is of real rows.
 */
function Readiness({
  readiness,
  businessId,
  navigate
}: {
  readiness: TaxReadiness;
  businessId: string;
  navigate: Navigate;
}) {
  const checks: {
    key: keyof TaxReadiness;
    count: number;
    blocked: string;
    cleared: string;
    to?: { path: string; label: string };
  }[] = [
    {
      key: "held_review_items",
      count: readiness.held_review_items,
      blocked: "documents are held because their tax could not be resolved",
      cleared: "No document is held for review",
      to: { path: "/review-queue", label: "Open the Review Queue" }
    },
    {
      key: "unposted_bills",
      count: readiness.unposted_bills,
      blocked: "draft bills are dated inside this period and have not posted",
      cleared: "No draft bill is dated in this period",
      to: { path: "/bills", label: "Open Bills" }
    },
    {
      key: "unposted_invoices",
      count: readiness.unposted_invoices,
      blocked: "draft invoices are dated inside this period and have not posted",
      cleared: "No draft invoice is dated in this period",
      to: { path: "/invoices", label: "Open Invoices" }
    },
    {
      key: "unreconciled_bank_accounts",
      count: readiness.unreconciled_bank_accounts,
      blocked: "bank accounts are not reconciled through the end of this period",
      cleared: "Every bank account with activity is reconciled through period end",
      to: { path: "/reconciliation", label: "Open Reconciliation" }
    }
  ];

  return (
    <Panel aria-labelledby="tax-prep-readiness" className="grid gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="tax-prep-readiness" className="m-0">
          Readiness
        </h2>
        {readiness.clear ? (
          <span className="inline-flex items-center gap-1.5 text-green text-xs">
            <CheckCircle2 size={14} aria-hidden="true" /> Nothing is blocking this period
          </span>
        ) : (
          <span className="inline-flex items-center gap-1.5 text-amber text-xs">
            <AlertTriangle size={14} aria-hidden="true" /> Something is still open
          </span>
        )}
      </div>

      <ul className="grid gap-2 m-0 p-0 list-none">
        {checks.map((check) => (
          <li
            key={String(check.key)}
            className="flex items-start justify-between gap-3 p-3 rounded border border-teal/[0.16] bg-[#0d2029] max-[720px]:flex-col"
          >
            <div className="flex items-start gap-2.5 min-w-0">
              {check.count > 0 ? (
                <AlertTriangle size={15} aria-hidden="true" className="shrink-0 mt-0.5 text-amber" />
              ) : (
                <CheckCircle2 size={15} aria-hidden="true" className="shrink-0 mt-0.5 text-green" />
              )}
              <p className="m-0 text-sm leading-normal">
                {check.count > 0 ? (
                  <>
                    <strong>{check.count}</strong> {check.blocked}.
                  </>
                ) : (
                  check.cleared
                )}
              </p>
            </div>
            {check.count > 0 && check.to ? (
              <Button
                variant="ghost"
                type="button"
                className="shrink-0"
                onClick={() => navigate(check.to!.path, businessId)}
              >
                {check.to.label}
              </Button>
            ) : null}
          </li>
        ))}
      </ul>

      {readiness.intake_not_running && readiness.intake_health ? (
        <div className="grid gap-2 p-3 rounded border border-amber/40 bg-amber/[0.06]" role="alert">
          <div className="flex items-start gap-2.5">
            <AlertTriangle size={15} aria-hidden="true" className="shrink-0 mt-0.5 text-amber" />
            <p className="m-0 text-sm leading-normal">{readiness.intake_health.warning}</p>
          </div>
          <ul className="grid gap-1 m-0 pl-[25px] list-none text-muted text-xs leading-normal">
            {readiness.intake_health.problems.map((problem, index) => (
              <li key={`${problem.key}-${index}`}>
                <strong className="text-text font-semibold">{problem.title}</strong> — {problem.detail}
              </li>
            ))}
          </ul>
          <Button
            variant="ghost"
            type="button"
            className="justify-self-start"
            onClick={() => navigate("/automations", businessId)}
          >
            Open Automations
          </Button>
        </div>
      ) : null}

      {readiness.bank_accounts_without_data?.length ? (
        <p className="m-0 text-muted text-xs leading-normal">
          Nothing to reconcile — no statement lines or posted activity:{" "}
          {readiness.bank_accounts_without_data.map((account) => account.account_name).join(", ")}.
        </p>
      ) : null}

      {Object.keys(readiness.held_by_reason).length > 0 ? (
        <p className="m-0 text-muted text-xs leading-normal">
          Held for:{" "}
          {Object.entries(readiness.held_by_reason)
            .map(([reason, count]) => `${reason.replace(/_/g, " ")} (${count})`)
            .join(", ")}
          .
        </p>
      ) : null}

      {readiness.complete ? null : (
        <p className="m-0 text-amber text-xs leading-normal" role="alert">
          These counts are a floor, not the whole answer: there were more draft bills than the
          readiness check reads in one pass.
        </p>
      )}

      <div className="flex gap-2.5 p-3 rounded border border-teal/[0.16] bg-teal/[0.06]">
        <Info size={15} aria-hidden="true" className="shrink-0 mt-px text-teal" />
        <p className="m-0 text-muted text-xs leading-normal">
          A clear checklist is not a filed return.{" "}
          <strong className="text-text font-semibold">Amoeba does not file, and does not estimate.</strong>{" "}
          Locking the period is the deliberate step, and it happens on{" "}
          <button
            type="button"
            className="underline text-teal"
            onClick={() => navigate("/tax-periods", businessId)}
          >
            Tax Periods
          </button>
          .
        </p>
      </div>
    </Panel>
  );
}

function ByTaxCode({ summary }: { summary: TaxPrepSummary }) {
  const rows = summary.by_tax_code ?? [];
  return (
    <Panel aria-labelledby="tax-prep-by-code">
      <h2 id="tax-prep-by-code" className="mt-0">
        By tax code
      </h2>
      {rows.length === 0 ? (
        <p className="m-0 text-muted text-sm leading-normal">
          No tax code has posted activity in this period.
        </p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Tax code</Th>
              <Th>Direction</Th>
              <Th>Rate</Th>
              <Th className="text-right">Taxable</Th>
              <Th className="text-right">Tax</Th>
              <Th className="text-right">Recoverable</Th>
              <Th className="text-right">Documents</Th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={`${row.tax_code_id ?? "none"}-${row.direction}-${row.currency}`}>
                <Td>
                  <strong>{row.tax_code ?? "Code no longer exists"}</strong>{" "}
                  <span className="text-muted text-xs">{row.currency}</span>
                </Td>
                <Td className="text-muted text-xs">{directionLabel(row.direction)}</Td>
                {/* A rate that was never recorded is not inferred: showing one
                    would be a number the posted rows do not contain. */}
                <Td className="tabular-nums">{formatRate(row.rate)}</Td>
                <Td className="text-right tabular-nums">{formatMoney(row.taxable)}</Td>
                <Td className="text-right tabular-nums">{formatMoney(row.tax)}</Td>
                <Td className="text-right tabular-nums">{formatMoney(row.recoverable)}</Td>
                <Td className="text-right tabular-nums">{row.document_count}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Panel>
  );
}

/**
 * Tax Prep for one period.
 *
 * Replaces a template that showed an empty checklist, an export button that
 * did nothing, and five invented "readiness" steps. Every figure here is a
 * `SUM` over tax transactions whose journal entry is posted; anything the
 * server could not trace that way is named rather than folded into a zero.
 */
export function TaxPrep({ businessId, businessLabel, client, navigate }: TaxPrepProps) {
  const pickerId = useId();
  const directionId = useId();

  const [periods, setPeriods] = useState<TaxPeriodOption[] | null>(null);
  const [periodId, setPeriodId] = useState<string | null>(null);
  const [summary, setSummary] = useState<TaxPrepSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  const [direction, setDirection] = useState<TaxDirection | "">("");
  const [lines, setLines] = useState<TaxTransaction[] | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [linesError, setLinesError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);

  const [exporting, setExporting] = useState(false);
  const [exportMessage, setExportMessage] = useState<{ tone: "info" | "error"; text: string } | null>(
    null
  );

  const retry = useCallback(() => setAttempt((value) => value + 1), []);

  // The picker's options. Independent of the figures, so a failure to read the
  // period list never hides the period that is already on screen.
  useEffect(() => {
    let current = true;
    listTaxPeriodOptions(client, businessId)
      .then((result) => {
        if (current) setPeriods(result);
      })
      .catch(() => {
        if (current) setPeriods([]);
      });
    return () => {
      current = false;
    };
  }, [client, businessId, attempt]);

  useEffect(() => {
    let current = true;
    setSummary(null);
    setError(null);
    getTaxPrep(client, businessId, periodId)
      .then((result) => {
        if (!current) return;
        setSummary(result);
        // The server chose a period; adopt it so the picker and the
        // transactions below are reading the same month as the figures.
        if (result.period && !periodId) setPeriodId(result.period.id);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId, periodId, attempt]);

  useEffect(() => {
    let current = true;
    setLines(null);
    setLinesError(null);
    setNextCursor(null);
    listTaxTransactions(client, businessId, periodId, { direction }, { limit: PAGE_SIZE })
      .then((page) => {
        if (!current) return;
        setLines(page.transactions);
        setNextCursor(page.next_cursor);
      })
      .catch((caught: unknown) => {
        if (current) setLinesError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId, periodId, direction, attempt]);

  async function loadMore() {
    if (!nextCursor) return;
    setLoadingMore(true);
    setLinesError(null);
    try {
      const page = await listTaxTransactions(
        client,
        businessId,
        periodId,
        { direction },
        { before: nextCursor, limit: PAGE_SIZE }
      );
      setLines((existing) => [...(existing ?? []), ...page.transactions]);
      setNextCursor(page.next_cursor);
    } catch (caught) {
      setLinesError(messageFor(caught));
    } finally {
      setLoadingMore(false);
    }
  }

  async function runExport() {
    setExporting(true);
    setExportMessage(null);
    try {
      const { blob, filename, truncated } = await exportTaxPrep(client, businessId, periodId);
      if (typeof URL.createObjectURL === "function") {
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = filename;
        anchor.click();
        URL.revokeObjectURL(url);
      }
      setExportMessage({
        tone: "info",
        text: truncated
          ? "Export downloaded, but it stops at the row cap. The totals in the file still cover the whole period."
          : `Export downloaded as ${filename}.`
      });
    } catch (caught) {
      setExportMessage({ tone: "error", text: `Could not export: ${messageFor(caught)}` });
    } finally {
      setExporting(false);
    }
  }

  const period = summary?.period ?? null;
  const currencies = summary?.currencies ?? [];
  const excluded = summary?.excluded_transactions;

  return (
    <section aria-labelledby="tax-prep-heading" className="grid gap-3.5">
      <header className="flex items-start justify-between gap-[18px] flex-wrap">
        <div>
          <div className="text-teal text-xs font-bold uppercase tracking-[0.07em]">
            Finance · {businessLabel}
          </div>
          <h1 id="tax-prep-heading">Tax Prep</h1>
          <p className="m-0 text-muted leading-normal">
            One period’s tax, taken from posted journal entries only. Amoeba does not file returns
            and does not estimate — every figure here traces to a document that posted.
          </p>
        </div>
        <div className="flex flex-wrap items-end gap-2">
          <Field htmlFor={pickerId} label="Period">
            <Select
              id={pickerId}
              value={periodId ?? ""}
              disabled={!periods || periods.length === 0}
              onChange={(event) => {
                setPeriodId(event.target.value || null);
                setExportMessage(null);
              }}
            >
              {periods === null ? <option value="">Loading periods…</option> : null}
              {periods?.length === 0 ? <option value="">No periods yet</option> : null}
              {(periods ?? []).map((option) => (
                <option key={option.id} value={option.id}>
                  {periodLabel(option)}
                </option>
              ))}
            </Select>
          </Field>
          <Button
            type="button"
            variant="ghost"
            aria-label="Export this period as CSV"
            aria-busy={exporting}
            disabled={exporting || !period}
            onClick={runExport}
          >
            {exporting ? (
              <Loader2 size={14} aria-hidden="true" className="animate-spin" />
            ) : (
              <Download size={14} aria-hidden="true" />
            )}
            Export CSV
          </Button>
        </div>
      </header>

      {exportMessage ? (
        <p
          role={exportMessage.tone === "error" ? "alert" : "status"}
          className={`m-0 text-xs ${exportMessage.tone === "error" ? "text-amber" : "text-muted"}`}
        >
          {exportMessage.text}
        </p>
      ) : null}

      {error ? (
        <ErrorPanel message={error} onRetry={retry} />
      ) : summary === null ? (
        <Panel className="grid min-h-[160px] place-items-center text-muted" aria-live="polite">
          Loading Tax Prep…
        </Panel>
      ) : period === null ? (
        <Panel className="grid min-h-[180px] place-items-center text-center">
          <div className="grid justify-items-center gap-2">
            <ClipboardList size={28} className="text-muted" aria-hidden="true" />
            <strong>No tax periods yet</strong>
            <p className="m-0 max-w-[460px] text-muted text-sm leading-normal">
              {summary.message ??
                "The first period appears on its own when a document with tax is posted. There is nothing to set up."}
            </p>
          </div>
        </Panel>
      ) : (
        <>
          <Panel className="grid gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="m-0">{period.period_code}</h2>
              <Pill>
                {formatDay(period.starts_on)} – {formatDay(period.ends_on)}
              </Pill>
              <Pill className="capitalize">{period.status.replace(/_/g, " ")}</Pill>
              <Pill className="capitalize">{period.basis} basis</Pill>
              {period.jurisdiction ? <Pill>{period.jurisdiction}</Pill> : null}
            </div>
            {SELECTED_BY_NOTE[summary.period_selected_by] ? (
              <p className="m-0 text-faint text-xs leading-normal">
                {SELECTED_BY_NOTE[summary.period_selected_by]}
              </p>
            ) : null}
          </Panel>

          {currencies.length === 0 ? (
            <Panel className="grid gap-1.5">
              <strong>No tax posted in {period.period_code}</strong>
              <p className="m-0 text-muted text-sm leading-normal">
                No tax transaction in this period traces to a posted journal entry, so there is
                nothing to report. This is not a zero return — it is an empty period.
              </p>
            </Panel>
          ) : (
            currencies.map((currency) => (
              <CurrencyFigures key={currency} currency={currency} summary={summary} />
            ))
          )}

          {excluded && (excluded.unposted > 0 || excluded.untraced > 0) ? (
            <Panel border="border-amber/30" className="grid gap-1.5 bg-amber/[0.06]">
              <div className="flex items-center gap-2 text-amber text-sm">
                <AlertTriangle size={15} aria-hidden="true" />
                <strong>Some of this period’s tax could not be counted</strong>
              </div>
              <p className="m-0 text-muted text-sm leading-normal">
                {excluded.unposted > 0 ? (
                  <>
                    {excluded.unposted} tax transaction
                    {excluded.unposted === 1 ? "" : "s"} belong to a journal entry that is not
                    posted.{" "}
                  </>
                ) : null}
                {excluded.untraced > 0 ? (
                  <>
                    {excluded.untraced} have no journal entry at all, so nothing traces them.{" "}
                  </>
                ) : null}
                They are left out of every total above rather than counted into it.
              </p>
            </Panel>
          ) : null}

          {summary.readiness ? (
            <Readiness readiness={summary.readiness} businessId={businessId} navigate={navigate} />
          ) : null}

          <ByTaxCode summary={summary} />

          <Panel aria-labelledby="tax-prep-transactions" className="grid gap-3">
            <div className="flex flex-wrap items-end justify-between gap-2">
              <h2 id="tax-prep-transactions" className="m-0">
                Transactions
              </h2>
              <Field htmlFor={directionId} label="Direction">
                <Select
                  id={directionId}
                  value={direction}
                  onChange={(event) => setDirection(event.target.value as TaxDirection | "")}
                >
                  <option value="">All directions</option>
                  <option value="output">Output (sales)</option>
                  <option value="input">Input (purchases)</option>
                  <option value="neutral">No direction</option>
                </Select>
              </Field>
            </div>

            {linesError ? (
              <p role="alert" className="m-0 text-amber text-sm leading-normal">
                {linesError}
              </p>
            ) : null}

            {lines === null ? (
              <p className="m-0 text-muted text-sm" aria-live="polite">
                Loading transactions…
              </p>
            ) : lines.length === 0 ? (
              <p className="m-0 text-muted text-sm leading-normal">
                No posted tax transaction in this period matches these filters.
              </p>
            ) : (
              <>
                <Table>
                  <thead>
                    <tr>
                      <Th>Date</Th>
                      <Th>Document</Th>
                      <Th>Tax code</Th>
                      <Th>Direction</Th>
                      <Th className="text-right">Taxable</Th>
                      <Th className="text-right">Tax</Th>
                      <Th className="text-right">Recoverable</Th>
                      <Th>Entry</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {lines.map((line) => (
                      <tr key={line.id}>
                        <Td className="whitespace-nowrap">{formatDay(line.transaction_date)}</Td>
                        <Td>
                          <strong>{sourceLabel(line.source_type)}</strong>{" "}
                          {line.source_number ? (
                            line.source_number
                          ) : (
                            <span className="font-mono text-muted text-xs" title={line.source_id}>
                              {line.source_id.slice(0, 8)}…
                            </span>
                          )}
                        </Td>
                        <Td>
                          {line.tax_code ?? "—"}{" "}
                          <span className="text-muted text-xs">{line.currency}</span>
                        </Td>
                        <Td className="text-muted text-xs">{directionLabel(line.direction)}</Td>
                        <Td className="text-right tabular-nums">
                          {formatMoney(line.taxable_amount)}
                        </Td>
                        <Td className="text-right tabular-nums">{formatMoney(line.tax_amount)}</Td>
                        <Td className="text-right tabular-nums">
                          {formatMoney(line.recoverable_amount)}
                        </Td>
                        <Td className="text-muted text-xs">{line.entry_number ?? "—"}</Td>
                      </tr>
                    ))}
                  </tbody>
                </Table>
                {nextCursor ? (
                  <div>
                    <Button
                      variant="ghost"
                      type="button"
                      aria-label="Load more transactions"
                      aria-busy={loadingMore}
                      disabled={loadingMore}
                      onClick={loadMore}
                    >
                      {loadingMore ? (
                        <Loader2 size={14} aria-hidden="true" className="animate-spin" />
                      ) : null}
                      Load more
                    </Button>
                  </div>
                ) : (
                  <p className="m-0 text-faint text-xs">
                    That is every posted tax transaction in this period.
                  </p>
                )}
              </>
            )}
          </Panel>
        </>
      )}
    </section>
  );
}

export default TaxPrep;
