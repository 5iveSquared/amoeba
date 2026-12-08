"use client";

import { useState } from "react";
import {
  ArrowLeftRight,
  CircleCheck,
  EyeOff,
  Info,
  Link2Off,
  Lock,
  Pencil,
  RotateCcw,
  Undo2,
  Wand2
} from "lucide-react";

import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";

/**
 * Local prop shapes. This screen is presentational — every figure arrives
 * through props and every button reports intent — so it declares what it draws
 * rather than importing an API type it would then be coupled to.
 */
export type ReconciliationStatusValue = "draft" | "reconciled" | "reopened";

export type ReconciliationSummary = {
  id: string;
  reconciliation_number: string;
  status: ReconciliationStatusValue;
  /** Bare `YYYY-MM-DD`. */
  statement_starts_on: string;
  statement_ends_on: string;
  /** Decimal strings, never parsed. */
  statement_opening_balance: string;
  statement_closing_balance: string;
  cleared_balance: string;
  difference: string;
  /** The backend's verdict. The Close button follows it, and never guesses. */
  can_close: boolean;
};

export type WorkbenchBankLine = {
  id: string;
  /** Bare `YYYY-MM-DD`. */
  transaction_date: string;
  description?: string | null;
  amount: string;
};

/** A statement line taken off the statement, kept so it can be restored. */
export type WorkbenchExcludedLine = WorkbenchBankLine & {
  excluded_reason?: string | null;
};

/** Leave a balance out to keep it as it is. */
export type StatementBalancesChange = {
  statementOpeningBalance?: string;
  statementClosingBalance?: string;
  reason?: string;
};

export type WorkbenchBookLine = {
  id: string;
  entry_number: string;
  /** Bare `YYYY-MM-DD`. */
  entry_date: string;
  description?: string | null;
  debit: string;
  credit: string;
};

export type WorkbenchMatch = {
  id: string;
  amount: string;
  bank_transaction?: WorkbenchBankLine | null;
  journal_line?: WorkbenchBookLine | null;
};

export type ReconciliationWorkbenchProps = {
  reconciliation: ReconciliationSummary;
  matched: WorkbenchMatch[];
  unmatchedBankLines: WorkbenchBankLine[];
  unmatchedBookLines: WorkbenchBookLine[];
  onAutoMatch: (windowDays?: number) => void;
  onMatch: (bankTransactionId: string, journalLineId: string) => void;
  onUnmatch: (itemId: string) => void;
  /** Statement lines in the period that were excluded. */
  excludedBankLines?: WorkbenchExcludedLine[];
  /** Take a statement line off the statement. Absent: the screen offers no Exclude. */
  onExclude?: (bankTransactionId: string, reason: string) => void;
  onRestore?: (bankTransactionId: string) => void;
  /** Correct the statement figures. Absent: the balances are read-only. */
  onUpdateBalances?: (change: StatementBalancesChange) => void;
  onClose: () => void;
  onReopen: () => void;
  busy?: boolean;
};

const DEFAULT_WINDOW_DAYS = 7;
const WINDOW_CHOICES = [1, 3, 7, 14, 30];

/**
 * Money is a decimal string on the way in and a decimal string on the way out.
 * Parsing it to format it would put a float between the books and the screen,
 * and these figures have to tie out against a trial balance.
 *
 * Negatives render in parentheses — what an accountant reads, and legible in a
 * column where a leading minus is not.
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

/** Zero by inspection, not by arithmetic. "0", "0.00", "-0.000" all count. */
function isZero(value: string | null | undefined): boolean {
  if (value === undefined || value === null) return false;
  const trimmed = value.trim();
  return /\d/.test(trimmed) && /^[-+]?0*(\.0*)?$/.test(trimmed);
}

/**
 * Dates arrive as bare `YYYY-MM-DD`, which `Date` reads as UTC midnight.
 * Formatted in the viewer's local zone, a statement that ends on the 31st
 * slides to the 30th for everyone west of Greenwich — so every date part is
 * formatted in UTC.
 */
const DAY = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  year: "numeric",
  timeZone: "UTC"
});
const SHORT_DAY = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  timeZone: "UTC"
});

function day(value: string, formatter: Intl.DateTimeFormat = DAY): string {
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isNaN(parsed.getTime()) ? value : formatter.format(parsed);
}

const STATUS_META: Record<ReconciliationStatusValue, { label: string; tone: string }> = {
  draft: { label: "Open", tone: "text-cyan" },
  reconciled: { label: "Closed", tone: "text-green" },
  reopened: { label: "Reopened", tone: "text-amber" }
};

/** A book line reads as whichever side of it carries a figure. */
function bookAmount(line: WorkbenchBookLine): { label: string; value: string } {
  return isZero(line.debit) ? { label: "Cr", value: line.credit } : { label: "Dr", value: line.debit };
}

function bankLabel(line: WorkbenchBankLine): string {
  return line.description?.trim() || `Statement line ${day(line.transaction_date, SHORT_DAY)}`;
}

function bookLabel(line: WorkbenchBookLine): string {
  return line.description?.trim() || line.entry_number;
}

function SelectableLine({
  selected,
  disabled,
  onSelect,
  label,
  meta,
  amount,
  amountPrefix
}: {
  selected: boolean;
  disabled: boolean;
  onSelect: () => void;
  label: string;
  meta: string;
  amount: string;
  amountPrefix?: string;
}) {
  return (
    <li>
      <button
        type="button"
        role="radio"
        aria-checked={selected}
        disabled={disabled}
        onClick={onSelect}
        className={`w-full flex items-center justify-between gap-3 p-2.5 text-left rounded border transition-colors ${
          selected
            ? "border-teal bg-teal/[0.12] text-text"
            : "border-line bg-[rgba(16,27,32,0.6)] text-text hover:border-teal/[0.45]"
        }`}
      >
        <span className="min-w-0">
          <span className="block text-sm truncate">{label}</span>
          <span className="block text-faint text-xs">{meta}</span>
        </span>
        <span className="shrink-0 text-sm tabular-nums whitespace-nowrap">
          {amountPrefix ? <span className="text-faint text-xs mr-1">{amountPrefix}</span> : null}
          {money(amount)}
        </span>
      </button>
    </li>
  );
}

/**
 * The matching screen for one reconciliation.
 *
 * Two ideas the screen has to carry, because getting either wrong turns a
 * control into a trap:
 *
 * * The difference is the whole point. It is the largest thing here, and the
 *   screen says plainly whether it has reached zero — everything else is in
 *   service of driving it there.
 * * Close follows `can_close` and nothing else. A button that looks available
 *   and then fails is worse than one that says why it is not, so the reason is
 *   on screen next to it. A reconciliation closed over an unexplained
 *   difference is not a reconciliation.
 */
export function ReconciliationWorkbench({
  reconciliation,
  matched,
  unmatchedBankLines,
  unmatchedBookLines,
  onAutoMatch,
  onMatch,
  onUnmatch,
  excludedBankLines = [],
  onExclude,
  onRestore,
  onUpdateBalances,
  onClose,
  onReopen,
  busy = false
}: ReconciliationWorkbenchProps) {
  const [excludeReason, setExcludeReason] = useState("");
  const [editingBalances, setEditingBalances] = useState(false);
  const [balanceDraft, setBalanceDraft] = useState({ opening: "", closing: "", reason: "" });
  const [selectedBankId, setSelectedBankId] = useState<string | null>(null);
  const [selectedBookId, setSelectedBookId] = useState<string | null>(null);
  const [windowDays, setWindowDays] = useState<number>(DEFAULT_WINDOW_DAYS);
  // What auto-match was asked to do, and how many matches existed before it
  // ran, so the result can be reported from the props that come back rather
  // than from a fetch this component is not allowed to make.
  const [autoRun, setAutoRun] = useState<{ windowDays: number; before: number } | null>(null);

  const closed = reconciliation.status === "reconciled";
  const settled = isZero(reconciliation.difference);
  const statusMeta = STATUS_META[reconciliation.status] ?? STATUS_META.draft;
  const canPair = !closed && !busy;
  const readyToMatch = canPair && selectedBankId !== null && selectedBookId !== null;

  const autoMatchNote =
    autoRun && !busy
      ? matched.length > autoRun.before
        ? `Auto-match paired ${matched.length - autoRun.before} ${
            matched.length - autoRun.before === 1 ? "item" : "items"
          } within ${autoRun.windowDays} ${autoRun.windowDays === 1 ? "day" : "days"}. Anything it could not decide on its own was left below for you.`
        : `Auto-match found nothing it could pair on its own within ${autoRun.windowDays} ${
            autoRun.windowDays === 1 ? "day" : "days"
          }. Every remaining line is left below for you.`
      : null;

  /**
   * Why Close is unavailable. `can_close` is the backend's call; this only
   * puts the most likely reason into words so nobody clicks a dead button and
   * wonders what happened.
   */
  const blockedReason = !settled
    ? `A difference of ${money(reconciliation.difference)} is still unexplained. Close becomes available once it reaches zero.`
    : unmatchedBankLines.length > 0 || unmatchedBookLines.length > 0
      ? `${unmatchedBankLines.length} statement ${
          unmatchedBankLines.length === 1 ? "line" : "lines"
        } and ${unmatchedBookLines.length} book ${
          unmatchedBookLines.length === 1 ? "line is" : "lines are"
        } still unmatched.`
      : "This reconciliation is not ready to close yet.";

  function handleAutoMatch() {
    setAutoRun({ windowDays, before: matched.length });
    onAutoMatch(windowDays);
  }

  function handleExclude() {
    const reason = excludeReason.trim();
    if (!onExclude || selectedBankId === null || reason === "") return;
    onExclude(selectedBankId, reason);
    setSelectedBankId(null);
    setExcludeReason("");
  }

  function startEditingBalances() {
    setBalanceDraft({
      opening: reconciliation.statement_opening_balance,
      closing: reconciliation.statement_closing_balance,
      reason: ""
    });
    setEditingBalances(true);
  }

  /** Sends only the figures that changed, so an untouched one is never rewritten. */
  function saveBalances() {
    if (!onUpdateBalances) return;
    const change: StatementBalancesChange = {};
    if (balanceDraft.opening.trim() !== reconciliation.statement_opening_balance) {
      change.statementOpeningBalance = balanceDraft.opening.trim();
    }
    if (balanceDraft.closing.trim() !== reconciliation.statement_closing_balance) {
      change.statementClosingBalance = balanceDraft.closing.trim();
    }
    if (balanceDraft.reason.trim()) change.reason = balanceDraft.reason.trim();
    if (
      change.statementOpeningBalance !== undefined ||
      change.statementClosingBalance !== undefined
    ) {
      onUpdateBalances(change);
    }
    setEditingBalances(false);
  }

  const balancePattern = /^-?\d+(\.\d+)?$/;
  const balancesValid =
    balancePattern.test(balanceDraft.opening.trim()) &&
    balancePattern.test(balanceDraft.closing.trim());

  function handleMatch() {
    if (selectedBankId === null || selectedBookId === null) return;
    onMatch(selectedBankId, selectedBookId);
    setSelectedBankId(null);
    setSelectedBookId(null);
  }

  return (
    <section aria-labelledby="reconciliation-workbench-heading" className="grid gap-3.5">
      <header>
        <div className="text-teal text-xs font-bold uppercase tracking-[0.07em]">
          Accounting · Reconciliation
        </div>
        <div className="flex items-baseline gap-2.5 flex-wrap">
          <h2 id="reconciliation-workbench-heading" className="mb-1">
            {reconciliation.reconciliation_number}
          </h2>
          <span
            className={`inline-flex items-center gap-1.5 min-h-6 px-2 rounded-full bg-white/[0.06] text-xs ${statusMeta.tone}`}
          >
            <span className="w-[7px] h-[7px] rounded-full bg-current" />
            {statusMeta.label}
          </span>
        </div>
        <p className="m-0 text-muted text-sm leading-normal">
          Statement period {day(reconciliation.statement_starts_on)} –{" "}
          {day(reconciliation.statement_ends_on)}. Pair each statement line with the ledger line it
          belongs to until the difference reaches zero.
        </p>
      </header>

      {/* The hero. Everything below exists to drive this number to zero. */}
      <Panel border={settled ? "border-green/[0.35]" : "border-amber/[0.35]"}>
        <div className="flex items-end justify-between gap-4 flex-wrap">
          <div role="group" aria-label="Difference">
            <div className="text-muted text-xs font-bold uppercase tracking-[0.07em]">
              Difference
            </div>
            <div
              aria-live="polite"
              className={`text-[44px] leading-tight font-bold tabular-nums ${
                settled ? "text-green" : "text-amber"
              }`}
            >
              {money(reconciliation.difference)}
            </div>
            <p className={`m-0 mt-1 text-sm ${settled ? "text-green" : "text-amber"}`}>
              {settled ? (
                <>
                  <CircleCheck size={13} aria-hidden="true" className="inline align-[-2px] mr-1" />
                  The difference is zero. Nothing is left to explain.
                </>
              ) : (
                <>This is not zero. It has to be explained before this period can be closed.</>
              )}
            </p>
          </div>

          <dl className="grid grid-cols-2 gap-x-6 gap-y-1.5 m-0 text-sm">
            <dt className="text-muted text-xs">Opening balance</dt>
            <dd className="m-0 text-right tabular-nums">
              {money(reconciliation.statement_opening_balance)}
            </dd>
            <dt className="text-muted text-xs">Closing balance</dt>
            <dd className="m-0 text-right tabular-nums">
              {money(reconciliation.statement_closing_balance)}
            </dd>
            <dt className="text-muted text-xs">Cleared</dt>
            <dd className="m-0 text-right tabular-nums">{money(reconciliation.cleared_balance)}</dd>
            <dt className="text-muted text-xs">Matched</dt>
            <dd className="m-0 text-right tabular-nums">{matched.length}</dd>
            {onUpdateBalances && !closed && !editingBalances ? (
              <dd className="col-span-2 m-0 text-right">
                <button
                  type="button"
                  disabled={busy}
                  onClick={startEditingBalances}
                  className="inline-flex items-center gap-1 text-teal text-xs hover:underline disabled:opacity-50"
                >
                  <Pencil size={12} aria-hidden="true" /> Correct balances
                </button>
              </dd>
            ) : null}
          </dl>
        </div>

        {editingBalances ? (
          <form
            aria-label="Correct statement balances"
            onSubmit={(event) => {
              event.preventDefault();
              if (balancesValid) saveBalances();
            }}
            className="grid gap-2.5 mt-3.5 pt-3.5 border-t border-line"
          >
            <p className="m-0 text-muted text-xs leading-normal max-w-xl">
              Use the balances printed on the bank statement for this period. The change and its
              reason go in the audit log.
            </p>
            <div className="flex gap-2.5 flex-wrap">
              <label className="grid gap-1 text-muted text-xs">
                Opening balance
                <input
                  value={balanceDraft.opening}
                  inputMode="decimal"
                  onChange={(event) =>
                    setBalanceDraft({ ...balanceDraft, opening: event.target.value })
                  }
                  className="h-9 w-36 px-2 rounded border border-line bg-panel text-text text-sm tabular-nums"
                />
              </label>
              <label className="grid gap-1 text-muted text-xs">
                Closing balance
                <input
                  value={balanceDraft.closing}
                  inputMode="decimal"
                  onChange={(event) =>
                    setBalanceDraft({ ...balanceDraft, closing: event.target.value })
                  }
                  className="h-9 w-36 px-2 rounded border border-line bg-panel text-text text-sm tabular-nums"
                />
              </label>
              <label className="grid gap-1 grow min-w-48 text-muted text-xs">
                Reason
                <input
                  value={balanceDraft.reason}
                  maxLength={500}
                  placeholder="e.g. typed from the wrong statement"
                  onChange={(event) =>
                    setBalanceDraft({ ...balanceDraft, reason: event.target.value })
                  }
                  className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
                />
              </label>
            </div>
            <div className="flex gap-2">
              <Button type="submit" disabled={!balancesValid || busy} className="text-sm">
                Save balances
              </Button>
              <Button
                variant="ghost"
                type="button"
                onClick={() => setEditingBalances(false)}
                className="text-sm"
              >
                Cancel
              </Button>
            </div>
          </form>
        ) : null}

        <div className="flex items-center gap-2 flex-wrap mt-3.5 pt-3.5 border-t border-line">
          {closed ? (
            <>
              <p className="m-0 mr-auto text-muted text-xs leading-normal max-w-lg">
                This reconciliation is closed. Reopen it if a statement was re-imported or a match
                turned out to be wrong — that is a normal thing to need, and nothing is lost by
                doing it.
              </p>
              <Button
                variant="ghost"
                type="button"
                disabled={busy}
                aria-busy={busy}
                onClick={onReopen}
                className="text-sm"
              >
                <RotateCcw size={14} aria-hidden="true" /> Reopen
              </Button>
            </>
          ) : (
            <>
              <p
                id="reconciliation-close-reason"
                className={`m-0 mr-auto text-xs leading-normal max-w-lg ${
                  reconciliation.can_close ? "text-muted" : "text-amber"
                }`}
              >
                {reconciliation.can_close
                  ? "Everything ties out. Closing locks this statement period as reconciled."
                  : blockedReason}
              </p>
              <Button
                type="button"
                disabled={!reconciliation.can_close || busy}
                aria-busy={busy}
                aria-describedby="reconciliation-close-reason"
                onClick={onClose}
                className="text-sm"
              >
                <Lock size={14} aria-hidden="true" /> Close reconciliation
              </Button>
            </>
          )}
        </div>
      </Panel>

      <Panel>
        <div className="flex items-center gap-2.5 flex-wrap">
          <Wand2 size={15} aria-hidden="true" className="text-teal shrink-0" />
          <label className="flex items-center gap-2 text-muted text-xs">
            Match within
            <select
              value={windowDays}
              disabled={!canPair}
              onChange={(event) => setWindowDays(Number(event.target.value))}
              aria-label="Auto-match date window in days"
              className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
            >
              {WINDOW_CHOICES.map((choice) => (
                <option key={choice} value={choice}>
                  {choice} {choice === 1 ? "day" : "days"}
                </option>
              ))}
            </select>
          </label>
          <Button
            variant="ghost"
            type="button"
            disabled={!canPair}
            aria-busy={busy}
            onClick={handleAutoMatch}
            className="text-sm"
          >
            Auto-match
          </Button>
          <p className="m-0 text-faint text-xs leading-normal max-w-md">
            Auto-match only pairs a statement line with a ledger line when exactly one candidate
            fits. Anything ambiguous is deliberately left for a person.
          </p>
        </div>
        {autoMatchNote ? (
          <p aria-live="polite" className="m-0 mt-2.5 text-teal text-xs leading-normal">
            {autoMatchNote}
          </p>
        ) : busy && autoRun ? (
          <p aria-live="polite" className="m-0 mt-2.5 text-muted text-xs">
            Auto-matching…
          </p>
        ) : null}
      </Panel>

      {/* The pairing gesture: one from the left, one from the right, then
          Match. The button sits between the columns so the movement of the
          eye and the movement of the hand agree. */}
      <div className="grid grid-cols-2 gap-3 max-[860px]:grid-cols-1">
        <Panel aria-label="Unmatched statement lines">
          <div className="flex items-baseline justify-between gap-2 mb-2.5">
            <h3 className="m-0 text-sm">Statement lines</h3>
            <span className="text-faint text-xs tabular-nums">{unmatchedBankLines.length} unmatched</span>
          </div>
          {unmatchedBankLines.length === 0 ? (
            <p className="m-0 p-3 rounded border border-dashed border-line text-muted text-xs text-center">
              Every statement line has been matched.
            </p>
          ) : (
            <ul role="radiogroup" aria-label="Unmatched statement lines" className="grid gap-1.5 m-0 p-0 list-none">
              {unmatchedBankLines.map((line) => (
                <SelectableLine
                  key={line.id}
                  selected={selectedBankId === line.id}
                  disabled={!canPair}
                  onSelect={() => setSelectedBankId(selectedBankId === line.id ? null : line.id)}
                  label={bankLabel(line)}
                  meta={day(line.transaction_date)}
                  amount={line.amount}
                />
              ))}
            </ul>
          )}
        </Panel>

        <Panel aria-label="Unmatched book lines">
          <div className="flex items-baseline justify-between gap-2 mb-2.5">
            <h3 className="m-0 text-sm">Book lines</h3>
            <span className="text-faint text-xs tabular-nums">{unmatchedBookLines.length} unmatched</span>
          </div>
          {unmatchedBookLines.length === 0 ? (
            <p className="m-0 p-3 rounded border border-dashed border-line text-muted text-xs text-center">
              Every book line has been matched.
            </p>
          ) : (
            <ul role="radiogroup" aria-label="Unmatched book lines" className="grid gap-1.5 m-0 p-0 list-none">
              {unmatchedBookLines.map((line) => {
                const side = bookAmount(line);
                return (
                  <SelectableLine
                    key={line.id}
                    selected={selectedBookId === line.id}
                    disabled={!canPair}
                    onSelect={() => setSelectedBookId(selectedBookId === line.id ? null : line.id)}
                    label={bookLabel(line)}
                    meta={`${line.entry_number} · ${day(line.entry_date)}`}
                    amount={side.value}
                    amountPrefix={side.label}
                  />
                );
              })}
            </ul>
          )}
        </Panel>
      </div>

      <div className="flex items-center justify-center gap-3 flex-wrap">
        <Button
          type="button"
          disabled={!readyToMatch}
          aria-busy={busy}
          onClick={handleMatch}
          className="text-sm"
        >
          <ArrowLeftRight size={14} aria-hidden="true" /> Match selected
        </Button>
        <p className="m-0 text-faint text-xs">
          {closed
            ? "Matching is off while this reconciliation is closed."
            : readyToMatch
              ? "Pairs the two selected lines."
              : "Pick one statement line and one book line to pair them."}
        </p>
      </div>

      {onExclude && canPair && selectedBankId !== null ? (
        <Panel aria-label="Exclude the selected statement line">
          <form
            onSubmit={(event) => {
              event.preventDefault();
              handleExclude();
            }}
            className="flex items-end gap-2.5 flex-wrap"
          >
            <label className="grid gap-1 grow min-w-60 text-muted text-xs">
              Not on the real statement? Say why, then exclude it.
              <input
                value={excludeReason}
                maxLength={500}
                placeholder="e.g. imported twice from Odoo"
                onChange={(event) => setExcludeReason(event.target.value)}
                className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
              />
            </label>
            <Button
              variant="ghost"
              type="submit"
              disabled={excludeReason.trim() === "" || busy}
              className="text-sm"
            >
              <EyeOff size={14} aria-hidden="true" /> Exclude line
            </Button>
          </form>
          <p className="m-0 mt-2 text-faint text-xs leading-normal">
            The line stays on file, so importing the statement again will not bring it back, and it
            can be restored below.
          </p>
        </Panel>
      ) : null}

      {excludedBankLines.length > 0 ? (
        <Panel aria-label="Excluded statement lines">
          <div className="flex items-baseline justify-between gap-2 mb-2.5">
            <h3 className="m-0 text-sm">Excluded statement lines</h3>
            <span className="text-faint text-xs tabular-nums">
              {excludedBankLines.length} not counted
            </span>
          </div>
          <ul className="grid gap-1.5 m-0 p-0 list-none">
            {excludedBankLines.map((line) => (
              <li
                key={line.id}
                className="flex items-center justify-between gap-3 p-2.5 rounded border border-line text-sm"
              >
                <span className="min-w-0">
                  <span className="block truncate text-muted line-through">{bankLabel(line)}</span>
                  <span className="block text-faint text-xs">
                    {day(line.transaction_date)}
                    {line.excluded_reason ? ` · ${line.excluded_reason}` : ""}
                  </span>
                </span>
                <span className="flex items-center gap-2 shrink-0">
                  <span className="tabular-nums text-muted">{money(line.amount)}</span>
                  {onRestore ? (
                    <Button
                      variant="ghost"
                      type="button"
                      aria-label={`Restore ${bankLabel(line)}`}
                      disabled={closed || busy}
                      onClick={() => onRestore(line.id)}
                      className="text-xs"
                    >
                      <Undo2 size={13} aria-hidden="true" /> Restore
                    </Button>
                  ) : null}
                </span>
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}

      <Panel>
        <div className="flex items-baseline justify-between gap-2 mb-2.5">
          <h3 className="m-0 text-sm">Matched</h3>
          <span className="text-faint text-xs tabular-nums">{matched.length} pairs</span>
        </div>
        {matched.length === 0 ? (
          <p className="m-0 p-3 rounded border border-dashed border-line text-muted text-xs text-center">
            Nothing matched yet.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm border-collapse">
              <thead>
                <tr className="text-muted text-xs">
                  <th scope="col" className="p-2 text-left font-normal">
                    Statement line
                  </th>
                  <th scope="col" className="p-2 text-left font-normal">
                    Book line
                  </th>
                  <th scope="col" className="p-2 text-right font-normal">
                    Amount
                  </th>
                  <th scope="col" className="p-2 text-right font-normal">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {matched.map((item) => {
                  const label = item.bank_transaction
                    ? bankLabel(item.bank_transaction)
                    : item.journal_line
                      ? bookLabel(item.journal_line)
                      : item.id;
                  return (
                    <tr key={item.id} className="border-t border-line align-top">
                      <td className="p-2">
                        {item.bank_transaction ? (
                          <>
                            {bankLabel(item.bank_transaction)}
                            <span className="block text-faint text-xs">
                              {day(item.bank_transaction.transaction_date)} ·{" "}
                              <span className="tabular-nums">
                                {money(item.bank_transaction.amount)}
                              </span>
                            </span>
                          </>
                        ) : (
                          <span className="text-muted text-xs">No statement line</span>
                        )}
                      </td>
                      <td className="p-2">
                        {item.journal_line ? (
                          <>
                            {bookLabel(item.journal_line)}
                            <span className="block text-faint text-xs">
                              <span className="font-mono">{item.journal_line.entry_number}</span> ·{" "}
                              {day(item.journal_line.entry_date)}
                            </span>
                          </>
                        ) : (
                          <span className="text-muted text-xs">No book line</span>
                        )}
                      </td>
                      <td className="p-2 text-right tabular-nums whitespace-nowrap">
                        {money(item.amount)}
                      </td>
                      <td className="p-2 text-right">
                        <Button
                          variant="ghost"
                          type="button"
                          aria-label={`Unmatch ${label}`}
                          disabled={closed || busy}
                          onClick={() => onUnmatch(item.id)}
                          className="text-xs"
                        >
                          <Link2Off size={13} aria-hidden="true" /> Unmatch
                        </Button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        <div className="flex gap-2 mt-3 p-2.5 rounded border border-teal/[0.16] bg-teal/[0.06]">
          <Info size={14} aria-hidden="true" className="shrink-0 mt-px text-teal" />
          <p className="m-0 text-muted text-xs leading-normal">
            A wrong pair is not permanent. Unmatch puts both lines back on the lists above, and the
            difference moves with them.
          </p>
        </div>
      </Panel>
    </section>
  );
}

export default ReconciliationWorkbench;
