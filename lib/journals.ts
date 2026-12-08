/**
 * Typed client for reading the ledger back — the journal and the general
 * ledger.
 *
 * Read-only. Nothing here posts, so there are no mutation helpers and no
 * problem slugs to decode: a failure is a plain `ApiProblemError` from
 * `lib/api.ts`.
 *
 * Every money field is a string. The backend columns are `numeric(20,6)` and
 * Pydantic serialises Decimal as a JSON string; parsing them into JavaScript
 * numbers would introduce float error into figures that have to tie out
 * against the trial balance.
 */

import type { AccountingClient } from "@/lib/accounting";

// ---------------------------------------------------------------------------
// Types — mirroring the models in endpoints/accounting.py
// ---------------------------------------------------------------------------

export type JournalEntrySummary = {
  id: string;
  entry_number: string;
  entry_date: string;
  status: string;
  description?: string;
  currency: string;
  source_type?: string;
  source_id?: string;
  reversal_of_entry_id?: string;
  journal_code?: string;
  journal_name?: string;
  total_debit: string;
  total_credit: string;
  line_count: number;
  posted_at?: string;
  created_at: string;
};

export type JournalEntryLine = {
  id: string;
  line_number: number;
  description?: string;
  debit: string;
  credit: string;
  ledger_account_id?: string;
  account_code?: string;
  account_name?: string;
  account_type?: string;
  party_id?: string;
  party_name?: string;
};

export type JournalEntryDetail = JournalEntrySummary & {
  lines: JournalEntryLine[];
};

export type GeneralLedgerLine = {
  id: string;
  journal_entry_id: string;
  entry_number: string;
  entry_date: string;
  entry_description?: string;
  description?: string;
  source_type?: string;
  journal_code?: string;
  party_name?: string;
  debit: string;
  credit: string;
  /** The account's balance after this line, in the direction it runs. */
  running_balance: string;
};

export type GeneralLedgerReport = {
  account_id: string;
  account_code: string;
  account_name: string;
  account_type: string;
  normal_balance: string;
  date_from?: string;
  date_to?: string;
  /** Everything before `date_from`, so a filtered window still ties out. */
  opening_balance: string;
  closing_balance: string;
  total_debit: string;
  total_credit: string;
  lines: GeneralLedgerLine[];
};

export type JournalEntryFilters = {
  dateFrom?: string;
  dateTo?: string;
  journalId?: string;
  sourceType?: string;
  accountId?: string;
  limit?: number;
};

// ---------------------------------------------------------------------------
// Calls
// ---------------------------------------------------------------------------

function queryString(parameters: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(parameters)) {
    if (value !== undefined && value !== "") search.set(key, String(value));
  }
  const rendered = search.toString();
  return rendered ? `?${rendered}` : "";
}

export async function listJournalEntries(
  client: AccountingClient,
  businessId: string,
  filters: JournalEntryFilters = {}
): Promise<JournalEntrySummary[]> {
  const query = queryString({
    date_from: filters.dateFrom,
    date_to: filters.dateTo,
    journal_id: filters.journalId,
    source_type: filters.sourceType,
    account_id: filters.accountId,
    limit: filters.limit
  });
  const response = await client.get<JournalEntrySummary[]>(
    `/v1/businesses/${businessId}/accounting/journal-entries${query}`
  );
  return response.data;
}

export async function getJournalEntry(
  client: AccountingClient,
  businessId: string,
  entryId: string
): Promise<JournalEntryDetail> {
  const response = await client.get<JournalEntryDetail>(
    `/v1/businesses/${businessId}/accounting/journal-entries/${entryId}`
  );
  return response.data;
}

export async function getGeneralLedger(
  client: AccountingClient,
  businessId: string,
  accountId: string,
  range: { dateFrom?: string; dateTo?: string } = {}
): Promise<GeneralLedgerReport> {
  const query = queryString({
    account_id: accountId,
    date_from: range.dateFrom,
    date_to: range.dateTo
  });
  const response = await client.get<GeneralLedgerReport>(
    `/v1/businesses/${businessId}/accounting/general-ledger${query}`
  );
  return response.data;
}

export function createJournalsApi(client: AccountingClient, businessId: string) {
  return {
    listJournalEntries: (filters?: JournalEntryFilters) =>
      listJournalEntries(client, businessId, filters),
    getJournalEntry: (entryId: string) => getJournalEntry(client, businessId, entryId),
    getGeneralLedger: (accountId: string, range?: { dateFrom?: string; dateTo?: string }) =>
      getGeneralLedger(client, businessId, accountId, range)
  };
}

export type JournalsApi = ReturnType<typeof createJournalsApi>;
