"use client";

import { CircleHelp, FileQuestion, ScanLine, ShieldCheck, TriangleAlert } from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";

/**
 * One bank account's standing against the ledger account it is mapped to.
 *
 * The shape is declared here rather than imported so this screen stays
 * presentational: everything it draws arrives through props.
 */
export type ReconciliationStatusRow = {
  bank_account_id: string;
  account_name: string;
  currency: string;
  ledger_account_code?: string | null;
  ledger_account_name?: string | null;
  /** Posted ledger lines that hit the mapped account. */
  book_lines: number;
  matched_book_lines: number;
  /** The worklist: book lines no statement line points at yet. */
  unmatched_book_lines: number;
  /** Decimal strings. Never parsed — see `money`. */
  ledger_balance: string;
  statement_lines: number;
  statement_total: string;
  difference: string;
  /** False when no statement has ever been imported for this account. */
  has_statement_data: boolean;
  ties: boolean;
};

export type ReconciliationStatusProps = {
  /** Rendered in the order given — the API returns them by account code. */
  rows: ReconciliationStatusRow[];
  onOpenAccount: (bankAccountId: string) => void;
};

/**
 * Money arrives as a decimal string and stays one. These figures tie out
 * against a trial balance, and a round trip through `Number` is a silent
 * rounding step at the fifteenth digit — so grouping and the negative sign are
 * done by string surgery instead.
 *
 * Negatives render in parentheses: the convention an accountant reads, and one
 * that survives being skimmed down a column where a leading minus does not.
 */
function money(value: string | null | undefined): string {
  if (value === undefined || value === null || value.trim() === "") return "—";
  const trimmed = value.trim();
  const negative = trimmed.startsWith("-");
  const [whole, fraction = ""] = trimmed.replace(/^[-+]/, "").split(".");
  const grouped = (whole === "" ? "0" : whole).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const rendered = `${grouped}.${fraction.padEnd(2, "0").slice(0, 2)}`;
  return negative ? `(${rendered})` : rendered;
}

type State = "ties" | "differs" | "unknown";

/**
 * Three states, and they must not be confusable.
 *
 * `unknown` is the one worth being careful about: with no statement imported,
 * the backend's `difference` is simply the ledger balance against nothing, so
 * it can read as a tidy zero on an account nobody has ever checked. Showing
 * that as "reconciled" would claim a verification that never happened, so the
 * figure is withheld and the state is named for what it is.
 */
function stateOf(row: ReconciliationStatusRow): State {
  if (!row.has_statement_data) return "unknown";
  return row.ties ? "ties" : "differs";
}

const STATE_META: Record<
  State,
  { label: string; tone: string; ring: string; Icon: typeof ShieldCheck }
> = {
  ties: {
    label: "Reconciled",
    tone: "text-green",
    ring: "border-green/[0.35] bg-green/[0.08]",
    Icon: ShieldCheck
  },
  differs: {
    label: "Difference to explain",
    tone: "text-amber",
    ring: "border-amber/[0.35] bg-amber/[0.08]",
    Icon: TriangleAlert
  },
  unknown: {
    label: "Never checked",
    tone: "text-violet",
    ring: "border-violet/[0.35] bg-violet/[0.08]",
    Icon: CircleHelp
  }
};

function StatePill({ state }: { state: State }) {
  const meta = STATE_META[state];
  return (
    <span
      className={`inline-flex items-center gap-1.5 min-h-6 px-2 rounded-full border text-xs whitespace-nowrap ${meta.ring} ${meta.tone}`}
    >
      <meta.Icon size={12} aria-hidden="true" />
      {meta.label}
    </span>
  );
}

function StatusRow({
  row,
  onOpenAccount
}: {
  row: ReconciliationStatusRow;
  onOpenAccount: (bankAccountId: string) => void;
}) {
  const state = stateOf(row);
  const meta = STATE_META[state];

  return (
    <tr className="border-t border-line align-top">
      <td className="p-2.5">
        <strong className="text-sm">{row.account_name}</strong>
        <p className="m-0 mt-0.5 text-muted text-xs">
          {row.ledger_account_code ? (
            <span className="font-mono">{row.ledger_account_code}</span>
          ) : null}
          {row.ledger_account_code && row.ledger_account_name ? " · " : null}
          {row.ledger_account_name ?? (row.ledger_account_code ? null : "No ledger account mapped")}
        </p>
        <p className="m-0 mt-1 text-faint text-xs">
          {row.book_lines} book {row.book_lines === 1 ? "line" : "lines"} ·{" "}
          {row.matched_book_lines} matched · {row.currency}
        </p>
      </td>

      <td className="p-2.5 text-right tabular-nums whitespace-nowrap">{money(row.ledger_balance)}</td>

      <td className="p-2.5 text-right tabular-nums whitespace-nowrap">
        {row.has_statement_data ? (
          <>
            {money(row.statement_total)}
            <span className="block text-faint text-xs">
              {row.statement_lines} statement {row.statement_lines === 1 ? "line" : "lines"}
            </span>
          </>
        ) : (
          <span className="text-muted text-xs">No statement imported</span>
        )}
      </td>

      {/* The difference is the number somebody has to explain, so it is the
          largest thing on the row — except where there is no statement, in
          which case there is no difference to speak of and saying one would
          be inventing a result. */}
      <td className="p-2.5 text-right whitespace-nowrap">
        {state === "unknown" ? (
          <>
            <span className="block text-muted text-xl tabular-nums">—</span>
            <span className="block text-violet text-xs">Unknown</span>
          </>
        ) : (
          <>
            <span className={`block text-xl font-bold tabular-nums ${meta.tone}`}>
              {money(row.difference)}
            </span>
            <span className="block text-faint text-xs">{row.currency}</span>
          </>
        )}
      </td>

      <td className="p-2.5">
        <StatePill state={state} />
        <p className="m-0 mt-1.5 text-muted text-xs leading-normal max-w-[26rem]">
          {state === "ties" ? (
            <>The ledger and the statement agree. Nothing is left to explain.</>
          ) : state === "differs" ? (
            <>
              <strong className="text-amber font-semibold">
                {row.unmatched_book_lines} book{" "}
                {row.unmatched_book_lines === 1 ? "line has" : "lines have"} no statement line
              </strong>{" "}
              yet. Work through them until the difference reaches zero.
            </>
          ) : (
            <>
              No statement has ever been imported, so nothing here has been verified. Import one to
              find out where this account stands.
            </>
          )}
        </p>
      </td>

      <td className="p-2.5 text-right">
        <Button
          variant={state === "ties" ? "ghost" : "primary"}
          type="button"
          aria-label={`Open ${row.account_name}`}
          onClick={() => onOpenAccount(row.bank_account_id)}
          className="text-xs whitespace-nowrap"
        >
          {state === "unknown" ? (
            <>
              <ScanLine size={13} aria-hidden="true" /> Import a statement
            </>
          ) : state === "differs" ? (
            <>Work the difference</>
          ) : (
            <>Review</>
          )}
        </Button>
      </td>
    </tr>
  );
}

/**
 * Where each bank account stands against its ledger.
 *
 * Read-only, and presentational: rows come in through props, and the one
 * button reports intent. Nothing here fetches.
 */
export function ReconciliationStatus({ rows, onOpenAccount }: ReconciliationStatusProps) {
  const tally = rows.reduce(
    (acc, row) => {
      acc[stateOf(row)] += 1;
      return acc;
    },
    { ties: 0, differs: 0, unknown: 0 }
  );

  return (
    <section aria-labelledby="reconciliation-status-heading" className="grid gap-3.5">
      <header>
        <div className="text-teal text-xs font-bold uppercase tracking-[0.07em]">Accounting</div>
        <h2 id="reconciliation-status-heading" className="mb-1">
          Reconciliation Status
        </h2>
        <p className="m-0 text-muted text-sm leading-normal">
          Every bank account, its ledger balance, the statement it was checked against, and the
          difference between them. An account with no statement has not been checked — it is not the
          same thing as one that agrees.
        </p>
      </header>

      {rows.length === 0 ? (
        <Panel>
          <div className="grid place-items-center gap-2 p-6 text-center">
            <FileQuestion size={22} className="text-muted" aria-hidden="true" />
            <strong className="text-sm">No bank accounts yet</strong>
            <p className="m-0 text-muted text-xs leading-normal max-w-md">
              Add a bank account and map it to the ledger account it posts to, and its standing
              appears here.
            </p>
          </div>
        </Panel>
      ) : (
        <>
          <div role="group" aria-label="Standing across all accounts" className="flex flex-wrap gap-2">
            <span className="inline-flex items-center gap-1.5 min-h-7 px-2.5 rounded-full border border-green/[0.35] bg-green/[0.08] text-green text-xs">
              <ShieldCheck size={12} aria-hidden="true" />
              <span className="tabular-nums">{tally.ties}</span> reconciled
            </span>
            <span className="inline-flex items-center gap-1.5 min-h-7 px-2.5 rounded-full border border-amber/[0.35] bg-amber/[0.08] text-amber text-xs">
              <TriangleAlert size={12} aria-hidden="true" />
              <span className="tabular-nums">{tally.differs}</span> with a difference to explain
            </span>
            <span className="inline-flex items-center gap-1.5 min-h-7 px-2.5 rounded-full border border-violet/[0.35] bg-violet/[0.08] text-violet text-xs">
              <CircleHelp size={12} aria-hidden="true" />
              <span className="tabular-nums">{tally.unknown}</span> never checked
            </span>
          </div>

          <div className="overflow-x-auto rounded border border-line">
            <table className="w-full text-sm border-collapse">
              <thead>
                <tr className="text-muted text-xs">
                  <th scope="col" className="p-2.5 text-left font-normal">
                    Account
                  </th>
                  <th scope="col" className="p-2.5 text-right font-normal">
                    Ledger balance
                  </th>
                  <th scope="col" className="p-2.5 text-right font-normal">
                    Statement
                  </th>
                  <th scope="col" className="p-2.5 text-right font-normal">
                    Difference
                  </th>
                  <th scope="col" className="p-2.5 text-left font-normal">
                    Standing
                  </th>
                  <th scope="col" className="p-2.5 text-right font-normal">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <StatusRow key={row.bank_account_id} row={row} onOpenAccount={onOpenAccount} />
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

export default ReconciliationStatus;
