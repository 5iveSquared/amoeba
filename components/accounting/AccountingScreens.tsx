"use client";

import { useCallback, useEffect, useState } from "react";

import { useApiClient } from "@/components/ApiClientProvider";
import { createAccountingApi } from "@/lib/accounting";
import { ApiProblemError } from "@/lib/api";
import AgentRules from "@/components/accounting/AgentRules";
import ReviewQueue from "@/components/accounting/ReviewQueue";
import TaxPeriods from "@/components/accounting/TaxPeriods";
import JournalBrowser from "@/components/accounting/JournalBrowser";
import GeneralLedger, { type LedgerAccountOption } from "@/components/accounting/GeneralLedger";
import BankAccounts from "@/components/accounting/BankAccounts";
import ReconciliationStatus from "@/components/accounting/ReconciliationStatus";
import ReconciliationWorkbench from "@/components/accounting/ReconciliationWorkbench";
import StatementImport from "@/components/accounting/StatementImport";
import { StatementExtractionReview } from "@/components/accounting/StatementExtraction";
import { createBankingApi, type StatementExtraction } from "@/lib/banking";

/** The chart of accounts, with the type the bank-account form needs. */
type ChartAccount = LedgerAccountOption & { account_type: string };
import {
  createJournalsApi,
  type GeneralLedgerReport,
  type JournalEntryDetail,
  type JournalEntrySummary
} from "@/lib/journals";

/**
 * Containers that connect the accounting screens to the API.
 *
 * The screens themselves are presentational — they take data and emit intent.
 * All fetching, error handling and refresh logic lives here, so the components
 * stay testable without a network and this file stays the only place that
 * knows about transport.
 */

function useAccounting(businessId: string) {
  const client = useApiClient();
  return createAccountingApi(client, businessId);
}

/** The server's `detail` is written for people; show it rather than a generic. */
function messageFor(caught: unknown): string {
  if (caught instanceof ApiProblemError) return caught.detail || caught.title;
  if (caught instanceof Error) return caught.message;
  return "Something went wrong.";
}

function ErrorNotice({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div
      role="alert"
      className="flex items-start justify-between gap-3 p-3 rounded border border-amber/30 bg-amber/[0.08] text-sm"
    >
      <span>{message}</span>
      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="shrink-0 px-2 h-7 rounded border border-line text-xs hover:bg-white/[0.04]"
        >
          Try again
        </button>
      ) : null}
    </div>
  );
}

function Loading({ label }: { label: string }) {
  return (
    <p className="text-muted text-sm" aria-live="polite">
      {label}
    </p>
  );
}

// ---------------------------------------------------------------------------
// Review queue + agent proposals
// ---------------------------------------------------------------------------

export function ReviewQueueScreen({ businessId }: { businessId: string }) {
  const api = useAccounting(businessId);
  const [items, setItems] = useState<Awaited<ReturnType<typeof api.listReviewItems>>>([]);
  const [proposals, setProposals] = useState<Awaited<ReturnType<typeof api.listProposals>>>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [isRunningAgent, setRunningAgent] = useState(false);
  const [busyProposalId, setBusyProposalId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextItems, nextProposals] = await Promise.all([
        api.listReviewItems("open"),
        api.listProposals("pending")
      ]);
      setItems(nextItems);
      setProposals(nextProposals);
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoading(false);
    }
    // `api` is rebuilt each render; businessId is what actually changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function runAgent() {
    setRunningAgent(true);
    setError(null);
    try {
      await api.runAccountingAgent();
      await load();
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setRunningAgent(false);
    }
  }

  async function decide(proposalId: string, note: string | undefined, approve: boolean) {
    setBusyProposalId(proposalId);
    setError(null);
    try {
      if (approve) await api.approveProposal(proposalId, note);
      else await api.rejectProposal(proposalId, note);
      // Approving applies a fix and resolves the hold, so both lists move.
      await load();
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setBusyProposalId(null);
    }
  }

  if (loading) return <Loading label="Loading the review queue…" />;

  return (
    <div className="grid gap-4">
      {error ? <ErrorNotice message={error} onRetry={() => void load()} /> : null}
      <ReviewQueue
        items={items}
        proposals={proposals}
        onRunAgent={() => void runAgent()}
        onApprove={(id, note) => void decide(id, note, true)}
        onReject={(id, note) => void decide(id, note, false)}
        isRunningAgent={isRunningAgent}
        busyProposalId={busyProposalId}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Tax periods
// ---------------------------------------------------------------------------

export function TaxPeriodsScreen({
  businessId,
  businessLabel
}: {
  businessId: string;
  businessLabel?: string;
}) {
  const api = useAccounting(businessId);
  const [periods, setPeriods] = useState<Awaited<ReturnType<typeof api.listTaxPeriods>>>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyPeriodId, setBusyPeriodId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setPeriods(await api.listTaxPeriods());
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function setLock(periodId: string, locked: boolean) {
    setBusyPeriodId(periodId);
    setError(null);
    try {
      const updated = locked
        ? await api.lockTaxPeriod(periodId)
        : await api.unlockTaxPeriod(periodId);
      setPeriods((current) =>
        current.map((period) => (period.id === updated.id ? updated : period))
      );
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setBusyPeriodId(null);
    }
  }

  if (loading) return <Loading label="Loading tax periods…" />;

  return (
    <div className="grid gap-4">
      {error ? <ErrorNotice message={error} onRetry={() => void load()} /> : null}
      <TaxPeriods
        periods={periods}
        onLock={(id) => void setLock(id, true)}
        onUnlock={(id) => void setLock(id, false)}
        busyPeriodId={busyPeriodId}
        businessLabel={businessLabel}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Rules the agent has earned, and the ones it is asking for
// ---------------------------------------------------------------------------

export function AgentRulesScreen({ businessId }: { businessId: string }) {
  const api = useAccounting(businessId);
  const [candidates, setCandidates] = useState<
    Awaited<ReturnType<typeof api.listPromotionCandidates>>
  >([]);
  const [rules, setRules] = useState<Awaited<ReturnType<typeof api.listRules>>>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextCandidates, nextRules] = await Promise.all([
        api.listPromotionCandidates(),
        api.listRules()
      ]);
      setCandidates(nextCandidates);
      setRules(nextRules);
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function promote(patternKey: string) {
    setBusyKey(patternKey);
    setError(null);
    try {
      await api.promoteRule(patternKey);
      // Promotion removes the candidate and adds a rule, so reload both.
      await load();
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setBusyKey(null);
    }
  }

  async function revoke(ruleId: string) {
    setBusyKey(ruleId);
    setError(null);
    try {
      const updated = await api.revokeRule(ruleId);
      setRules((current) => current.map((rule) => (rule.id === updated.id ? updated : rule)));
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setBusyKey(null);
    }
  }

  if (loading) return <Loading label="Loading agent rules…" />;

  return (
    <div className="grid gap-4">
      {error ? <ErrorNotice message={error} onRetry={() => void load()} /> : null}
      <AgentRules
        candidates={candidates}
        rules={rules}
        onPromote={(key) => void promote(key)}
        onRevoke={(id) => void revoke(id)}
        busyKey={busyKey}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Reading the ledger back
// ---------------------------------------------------------------------------

export function JournalScreen({ businessId }: { businessId: string }) {
  const client = useApiClient();
  const api = createJournalsApi(client, businessId);
  const [entries, setEntries] = useState<JournalEntrySummary[]>([]);
  const [openEntries, setOpenEntries] = useState<Record<string, JournalEntryDetail | undefined>>({});
  const [filters, setFilters] = useState<{ dateFrom?: string; dateTo?: string; sourceType?: string }>({});
  const [loading, setLoading] = useState(true);
  const [loadingEntryId, setLoadingEntryId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setEntries(await api.listJournalEntries(filters));
      // A changed filter can hide an open entry; drop the expansions rather
      // than leave detail showing for a row that is no longer listed.
      setOpenEntries({});
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId, filters.dateFrom, filters.dateTo, filters.sourceType]);

  useEffect(() => {
    void load();
  }, [load]);

  async function toggle(entryId: string) {
    if (openEntries[entryId]) {
      setOpenEntries((current) => {
        const next = { ...current };
        delete next[entryId];
        return next;
      });
      return;
    }
    setLoadingEntryId(entryId);
    setError(null);
    try {
      const detail = await api.getJournalEntry(entryId);
      setOpenEntries((current) => ({ ...current, [entryId]: detail }));
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoadingEntryId(null);
    }
  }

  if (loading) return <Loading label="Loading the journal…" />;

  return (
    <div className="grid gap-4">
      {error ? <ErrorNotice message={error} onRetry={() => void load()} /> : null}
      <JournalBrowser
        entries={entries}
        openEntries={openEntries}
        onToggleEntry={(id) => void toggle(id)}
        onFilterChange={setFilters}
        filters={filters}
        loadingEntryId={loadingEntryId}
      />
    </div>
  );
}

export function GeneralLedgerScreen({ businessId }: { businessId: string }) {
  const client = useApiClient();
  const api = createJournalsApi(client, businessId);
  const [accounts, setAccounts] = useState<LedgerAccountOption[]>([]);
  const [selectedAccountId, setSelectedAccountId] = useState<string | null>(null);
  const [report, setReport] = useState<GeneralLedgerReport | null>(null);
  const [range, setRange] = useState<{ dateFrom?: string; dateTo?: string }>({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    void client
      .get<LedgerAccountOption[]>(
        `/v1/businesses/${businessId}/accounting/chart-of-accounts`
      )
      .then((response) => {
        if (current) setAccounts(response.data);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      });
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId]);

  useEffect(() => {
    if (!selectedAccountId) {
      setReport(null);
      return;
    }
    let current = true;
    setLoading(true);
    setError(null);
    void api
      .getGeneralLedger(selectedAccountId, range)
      .then((next) => {
        if (current) setReport(next);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      })
      .finally(() => {
        if (current) setLoading(false);
      });
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId, selectedAccountId, range.dateFrom, range.dateTo]);

  return (
    <div className="grid gap-4">
      {error ? <ErrorNotice message={error} /> : null}
      <GeneralLedger
        accounts={accounts}
        selectedAccountId={selectedAccountId}
        onSelectAccount={(id) => setSelectedAccountId(id || null)}
        report={report}
        range={range}
        onRangeChange={setRange}
        loading={loading}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Banking — accounts, statements, and reconciling them
// ---------------------------------------------------------------------------

export function BankAccountsScreen({ businessId }: { businessId: string }) {
  const client = useApiClient();
  const api = createBankingApi(client, businessId);
  const [accounts, setAccounts] = useState<Awaited<ReturnType<typeof api.listBankAccounts>>>([]);
  const [ledgerAccounts, setLedgerAccounts] = useState<ChartAccount[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [createError, setCreateError] = useState<string | undefined>(undefined);
  const [busyId, setBusyId] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [nextAccounts, chart] = await Promise.all([
        api.listBankAccounts(),
        client.get<ChartAccount[]>(
          `/v1/businesses/${businessId}/accounting/chart-of-accounts`
        )
      ]);
      setAccounts(nextAccounts);
      setLedgerAccounts(chart.data);
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function create(payload: Parameters<typeof api.createBankAccount>[0]) {
    setCreateError(undefined);
    try {
      await api.createBankAccount(payload);
      await load();
    } catch (caught) {
      // Both mapping failures are about the ledger account choice, and the
      // server's text names the offending account. Show it verbatim.
      setCreateError(messageFor(caught));
    }
  }

  async function archive(bankAccountId: string) {
    setBusyId(bankAccountId);
    setError(null);
    try {
      await api.archiveBankAccount(bankAccountId);
      await load();
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setBusyId(null);
    }
  }

  if (loading) return <Loading label="Loading bank accounts…" />;

  return (
    <div className="grid gap-4">
      {error ? <ErrorNotice message={error} onRetry={() => void load()} /> : null}
      <BankAccounts
        accounts={accounts}
        ledgerAccounts={ledgerAccounts}
        onCreate={(payload) => void create(payload)}
        onArchive={(id) => void archive(id)}
        busyId={busyId}
        createError={createError}
      />
    </div>
  );
}

export function ReconciliationStatusScreen({
  businessId,
  onOpenAccount
}: {
  businessId: string;
  onOpenAccount: (bankAccountId: string) => void;
}) {
  const client = useApiClient();
  const api = createBankingApi(client, businessId);
  const [rows, setRows] = useState<Awaited<ReturnType<typeof api.getReconciliationStatus>>>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setRows(await api.getReconciliationStatus());
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId]);

  useEffect(() => {
    void load();
  }, [load]);

  if (loading) return <Loading label="Checking where each account stands…" />;

  return (
    <div className="grid gap-4">
      {error ? <ErrorNotice message={error} onRetry={() => void load()} /> : null}
      <ReconciliationStatus rows={rows} onOpenAccount={onOpenAccount} />
    </div>
  );
}


// ---------------------------------------------------------------------------
// Adapting the reconciliation view to the workbench
// ---------------------------------------------------------------------------
//
// The client types are deliberately loose where the nested shapes were being
// built in parallel, and the backend names a matched row `item_id` while the
// workbench calls it `id`. Both are reasonable in isolation, so the seam
// between them is where they get reconciled rather than either side bending.

type LooseRow = Record<string, unknown>;

const text = (row: LooseRow | undefined, key: string): string =>
  typeof row?.[key] === "string" ? (row[key] as string) : "";

const maybeText = (row: LooseRow | undefined, key: string): string | undefined =>
  typeof row?.[key] === "string" ? (row[key] as string) : undefined;

function toBankLine(row: LooseRow) {
  return {
    id: text(row, "id"),
    transaction_date: text(row, "transaction_date"),
    description: maybeText(row, "description"),
    amount: text(row, "amount")
  };
}

function toBookLine(row: LooseRow) {
  return {
    id: text(row, "id"),
    entry_number: text(row, "entry_number"),
    entry_date: text(row, "entry_date"),
    description: maybeText(row, "description"),
    debit: text(row, "debit"),
    credit: text(row, "credit")
  };
}

function toMatches(rows: LooseRow[] | undefined) {
  return (rows ?? []).map((row) => ({
    // `item_id` on the wire, `id` in the component.
    id: text(row, "item_id") || text(row, "id"),
    amount: text(row, "amount"),
    bank_transaction: row.bank_transaction
      ? toBankLine(row.bank_transaction as LooseRow)
      : undefined,
    journal_line: row.journal_line ? toBookLine(row.journal_line as LooseRow) : undefined
  }));
}

/**
 * Reconciling one bank account.
 *
 * Two states in one screen: no reconciliation chosen, so pick or start one;
 * and one chosen, so work it. Splitting them into separate routes would mean
 * a page you can only reach by knowing an id.
 */
export function ReconciliationWorkbenchScreen({ businessId }: { businessId: string }) {
  const client = useApiClient();
  const api = createBankingApi(client, businessId);
  const [accounts, setAccounts] = useState<Awaited<ReturnType<typeof api.listBankAccounts>>>([]);
  const [accountId, setAccountId] = useState<string | null>(null);
  const [reconciliations, setReconciliations] = useState<
    Awaited<ReturnType<typeof api.listReconciliations>>
  >([]);
  const [openId, setOpenId] = useState<string | null>(null);
  const [detail, setDetail] = useState<Awaited<ReturnType<typeof api.getReconciliation>> | null>(
    null
  );
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [draft, setDraft] = useState({
    statement_starts_on: "",
    statement_ends_on: "",
    statement_opening_balance: "",
    statement_closing_balance: ""
  });

  useEffect(() => {
    let current = true;
    void api
      .listBankAccounts()
      .then((next) => {
        if (!current) return;
        setAccounts(next);
        setAccountId((existing) => existing ?? next[0]?.id ?? null);
      })
      .catch((caught: unknown) => current && setError(messageFor(caught)))
      .finally(() => current && setLoading(false));
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId]);

  const loadList = useCallback(async () => {
    if (!accountId) return;
    setError(null);
    try {
      setReconciliations(await api.listReconciliations(accountId));
    } catch (caught) {
      setError(messageFor(caught));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accountId, businessId]);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  const loadDetail = useCallback(async () => {
    if (!openId) {
      setDetail(null);
      return;
    }
    setError(null);
    try {
      setDetail(await api.getReconciliation(openId));
    } catch (caught) {
      setError(messageFor(caught));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openId, businessId]);

  useEffect(() => {
    void loadDetail();
  }, [loadDetail]);

  /** Every mutation refreshes the view; the difference must never go stale. */
  async function act(work: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await work();
      await loadDetail();
      await loadList();
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setBusy(false);
    }
  }

  async function start() {
    if (!accountId) return;
    await act(async () => {
      const created = await api.createReconciliation(accountId, draft);
      setOpenId(created.id);
      setDraft({
        statement_starts_on: "",
        statement_ends_on: "",
        statement_opening_balance: "",
        statement_closing_balance: ""
      });
    });
  }

  if (loading) return <Loading label="Loading bank accounts…" />;

  if (accounts.length === 0) {
    return (
      <div className="grid gap-3 p-8 rounded border border-dashed border-line text-center">
        <h2 className="m-0">No bank accounts yet</h2>
        <p className="m-0 text-muted text-sm">
          Reconciling needs a bank account to reconcile. Add one under Bank
          Accounts first.
        </p>
      </div>
    );
  }

  return (
    <div className="grid gap-4">
      {error ? <ErrorNotice message={error} onRetry={() => void loadDetail()} /> : null}

      {detail ? (
        <>
          <button
            type="button"
            onClick={() => setOpenId(null)}
            className="justify-self-start h-8 px-3 rounded border border-line text-sm text-[#bfd0d1] hover:border-teal/30 hover:text-text"
          >
            ← All reconciliations
          </button>
          <ReconciliationWorkbench
            reconciliation={detail}
            matched={toMatches(detail.matched)}
            unmatchedBankLines={(detail.unmatched_bank_lines ?? []).map(toBankLine)}
            unmatchedBookLines={(detail.unmatched_book_lines ?? []).map(toBookLine)}
            onAutoMatch={(windowDays) =>
              void act(() => api.autoMatchReconciliation(detail.id, { windowDays }))
            }
            onMatch={(bankTransactionId, journalLineId) =>
              void act(() =>
                api.matchReconciliationItem(detail.id, { bankTransactionId, journalLineId })
              )
            }
            onUnmatch={(itemId) =>
              void act(() => api.unmatchReconciliationItem(detail.id, itemId))
            }
            excludedBankLines={(detail.excluded_bank_lines ?? []).map((row) => ({
              ...toBankLine(row),
              excluded_reason: maybeText(row, "excluded_reason")
            }))}
            onExclude={(bankTransactionId, reason) =>
              void act(() => api.excludeBankTransaction(bankTransactionId, reason))
            }
            onRestore={(bankTransactionId) =>
              void act(() => api.restoreBankTransaction(bankTransactionId))
            }
            onUpdateBalances={(change) =>
              void act(() => api.updateStatementBalances(detail.id, change))
            }
            onClose={() => void act(() => api.closeReconciliation(detail.id))}
            onReopen={() => void act(() => api.reopenReconciliation(detail.id))}
            busy={busy}
          />
        </>
      ) : (
        <section className="grid gap-4">
          <div>
            <p className="m-0 text-teal text-[11px] font-bold tracking-[0.14em] uppercase">
              Accounting
            </p>
            <h2 className="m-0 mt-1 text-[26px]">Reconciliation</h2>
            <p className="m-0 mt-1.5 text-muted text-sm">
              Check one statement period against the books, and prove the two
              agree.
            </p>
          </div>

          <label className="grid gap-1 text-xs text-muted max-w-md">
            Bank account
            <select
              value={accountId ?? ""}
              onChange={(event) => {
                setAccountId(event.target.value);
                setOpenId(null);
              }}
              className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
            >
              {accounts.map((account) => (
                <option key={account.id} value={account.id}>
                  {account.account_name}
                </option>
              ))}
            </select>
          </label>

          {reconciliations.length > 0 ? (
            <div className="overflow-x-auto rounded border border-line">
              <table className="w-full text-sm border-collapse">
                <thead>
                  <tr className="text-muted text-xs">
                    <th scope="col" className="p-2 text-left font-normal">Reconciliation</th>
                    <th scope="col" className="p-2 text-left font-normal">Period</th>
                    <th scope="col" className="p-2 text-right font-normal">Difference</th>
                    <th scope="col" className="p-2 text-left font-normal">Status</th>
                    <th scope="col" className="p-2" />
                  </tr>
                </thead>
                <tbody>
                  {reconciliations.map((row) => (
                    <tr key={row.id} className="border-t border-line">
                      <td className="p-2 font-mono text-xs">{row.reconciliation_number}</td>
                      <td className="p-2 text-muted">
                        {row.statement_starts_on} → {row.statement_ends_on}
                      </td>
                      <td className="p-2 text-right tabular-nums">
                        {maybeText(row as unknown as LooseRow, "difference") ?? "—"}
                      </td>
                      <td className="p-2 text-muted">{row.status}</td>
                      <td className="p-2 text-right">
                        <button
                          type="button"
                          onClick={() => setOpenId(row.id)}
                          className="h-8 px-3 rounded border border-line text-xs hover:border-teal/30 hover:bg-white/[0.04]"
                        >
                          Open {row.reconciliation_number}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="m-0 text-muted text-sm">
              Nothing reconciled on this account yet. Start with the closing
              balance from a statement.
            </p>
          )}

          <div className="grid gap-3 p-4 rounded border border-line bg-[rgba(12,20,24,0.6)]">
            <h3 className="m-0">Start a reconciliation</h3>
            <p className="m-0 text-muted text-xs">
              Take the opening and closing balances from the statement itself.
              They are what the books get checked against.
            </p>
            <div className="grid grid-cols-4 gap-3 max-[720px]:grid-cols-1">
              {(
                [
                  ["statement_starts_on", "Period from", "date"],
                  ["statement_ends_on", "Period to", "date"],
                  ["statement_opening_balance", "Opening balance", "text"],
                  ["statement_closing_balance", "Closing balance", "text"]
                ] as const
              ).map(([field, label, type]) => (
                <label key={field} className="grid gap-1 text-xs text-muted">
                  {label}
                  <input
                    type={type}
                    inputMode={type === "text" ? "decimal" : undefined}
                    value={draft[field]}
                    onChange={(event) =>
                      setDraft((current) => ({ ...current, [field]: event.target.value }))
                    }
                    className="h-9 px-2 rounded border border-line bg-panel text-text text-sm"
                  />
                </label>
              ))}
            </div>
            <button
              type="button"
              onClick={() => void start()}
              disabled={
                busy ||
                !draft.statement_starts_on ||
                !draft.statement_ends_on ||
                draft.statement_opening_balance === "" ||
                draft.statement_closing_balance === ""
              }
              className="justify-self-start h-9 px-4 rounded border border-teal/40 bg-teal/[0.14] text-sm text-text disabled:opacity-50 disabled:cursor-not-allowed"
            >
              Start reconciliation
            </button>
          </div>
        </section>
      )}
    </div>
  );
}

/**
 * Uploading a statement into one bank account.
 *
 * The CSV is parsed here rather than on the server. Every bank exports
 * different headers and date formats, so somebody has to map columns to
 * meaning — and that is a conversation with a person, not a parse. The server
 * receives rows already mapped.
 */
export function StatementImportScreen({
  businessId,
  bankAccountId,
  onDone
}: {
  businessId: string;
  bankAccountId: string;
  onDone: () => void;
}) {
  const client = useApiClient();
  const api = createBankingApi(client, businessId);
  const [account, setAccount] = useState<{ account_name: string } | null>(null);
  const [parsedRows, setParsedRows] = useState<string[][]>([]);
  // A PDF has no columns to map, so it takes the other path: read first, then
  // review what was read. Only one of these is ever populated.
  const [extraction, setExtraction] = useState<StatementExtraction | null>(null);
  const [extracting, setExtracting] = useState(false);
  const [importResult, setImportResult] = useState<
    Awaited<ReturnType<typeof api.importStatement>> | undefined
  >(undefined);
  const [importing, setImporting] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    void api
      .listBankAccounts({ includeArchived: true })
      .then((accounts) => {
        if (!current) return;
        setAccount(accounts.find((a) => a.id === bankAccountId) ?? null);
      })
      .catch((caught: unknown) => current && setError(messageFor(caught)))
      .finally(() => current && setLoading(false));
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [businessId, bankAccountId]);

  function isPdf(file: File): boolean {
    return file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf");
  }

  async function readPdf(file: File) {
    setExtracting(true);
    try {
      setExtraction(await api.extractStatement(bankAccountId, file));
    } catch (caught) {
      // The server's message names the actual problem — too long, not a PDF,
      // reading not configured — and each has a different remedy, so it is
      // shown as written rather than replaced with something generic.
      setError(messageFor(caught));
    } finally {
      setExtracting(false);
    }
  }

  function readFile(file: File) {
    setError(null);
    setImportResult(undefined);
    setExtraction(null);
    if (isPdf(file)) {
      setParsedRows([]);
      void readPdf(file);
      return;
    }
    const reader = new FileReader();
    reader.onerror = () =>
      setError("That file could not be read. If it is open in another program, close it and try again.");
    reader.onload = () => {
      try {
        setParsedRows(parseCsv(String(reader.result ?? "")));
      } catch {
        setError("That does not look like a CSV. Export the statement as CSV and try again.");
      }
    };
    reader.readAsText(file);
  }

  async function importRows(
    rows: Parameters<Parameters<typeof StatementImport>[0]["onImport"]>[0],
    force: boolean
  ) {
    setImporting(true);
    setError(null);
    try {
      setImportResult(
        await api.importStatement(
          bankAccountId,
          rows.map((row) => ({
            transaction_date: row.transaction_date,
            amount: row.amount,
            description: row.description
          })),
          { force }
        )
      );
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setImporting(false);
    }
  }

  if (loading) return <Loading label="Loading the account…" />;

  return (
    <div className="grid gap-4">
      <button
        type="button"
        onClick={onDone}
        className="justify-self-start h-8 px-3 rounded border border-line text-sm text-[#bfd0d1] hover:border-teal/30 hover:text-text"
      >
        ← Back to reconciliation
      </button>
      {error ? <ErrorNotice message={error} /> : null}
      {extracting ? <Loading label="Reading the statement…" /> : null}
      {extraction && !importResult ? (
        <StatementExtractionReview
          accountName={account?.account_name ?? "this account"}
          extraction={extraction}
          importing={importing}
          onImport={() =>
            void importRows(
              extraction.rows.map((row) => ({
                transaction_date: row.transaction_date,
                amount: row.amount,
                description: row.description
              })),
              false
            )
          }
          onDiscard={() => {
            setExtraction(null);
            setError(null);
          }}
        />
      ) : null}
      {extraction && !importResult ? null : (
        <StatementImport
          accountName={account?.account_name ?? "this account"}
          parsedRows={parsedRows}
          onFileSelected={readFile}
          onImport={(rows, force) => void importRows(rows, force)}
          importResult={importResult}
          importing={importing}
        />
      )}
    </div>
  );
}

/**
 * A CSV parser that understands quoted fields.
 *
 * Splitting on commas breaks the moment a bank writes a description like
 * `"ACME, INC"`, which shifts every column after it and silently imports the
 * wrong amounts. Small enough to keep here rather than take a dependency.
 */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;

  for (let index = 0; index < text.length; index += 1) {
    const character = text[index];

    if (quoted) {
      if (character === '"') {
        // A doubled quote inside a quoted field is a literal quote.
        if (text[index + 1] === '"') {
          field += '"';
          index += 1;
        } else {
          quoted = false;
        }
      } else {
        field += character;
      }
      continue;
    }

    if (character === '"') {
      quoted = true;
    } else if (character === ",") {
      row.push(field);
      field = "";
    } else if (character === "\n" || character === "\r") {
      // Only end the row on the first character of a CRLF pair.
      if (character === "\r" && text[index + 1] === "\n") index += 1;
      row.push(field);
      field = "";
      if (row.some((value) => value.trim() !== "")) rows.push(row);
      row = [];
    } else {
      field += character;
    }
  }

  row.push(field);
  if (row.some((value) => value.trim() !== "")) rows.push(row);
  return rows;
}
