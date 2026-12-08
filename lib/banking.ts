/**
 * Typed client for the bank accounts, statement imports and reconciliations
 * that sit under the accounting surface.
 *
 * Every call goes through the shared client from `lib/api.ts` (via the
 * structural {@link AccountingClient}), so the base URL, the bearer token,
 * `X-Request-ID` and the `{ data: ... }` envelope are handled there. This
 * module adds the route shapes, the response types, and the problem slug
 * behind a failed banking mutation.
 *
 * Every money field is a string. The backend columns are `numeric(20,6)` and
 * Pydantic serialises Decimal as a JSON string; parsing them into JavaScript
 * numbers would introduce float error into figures that have to tie out
 * against the trial balance. Format them for display, compare them as
 * decimals — never with `Number()` arithmetic.
 *
 * These routes are declared `response_model_exclude_none=True`, so a nullable
 * field is omitted from the JSON entirely rather than sent as `null`. Optional
 * fields are therefore `field?: T`, not `T | null`. The one documented
 * exception is {@link StatementDuplicate}; see the note there.
 */

import {
  AccountingProblemError,
  problemSlug,
  type AccountingClient
} from "@/lib/accounting";
import { ApiProblemError, type ApiResponse } from "@/lib/api";

// ---------------------------------------------------------------------------
// Types — mirroring the models in endpoints/accounting.py
// ---------------------------------------------------------------------------

/**
 * Where one bank account stands against its ledger account.
 *
 * Read-only: this reports on the books, it does not change them.
 */
export type ReconciliationStatusRow = {
  bank_account_id: string;
  account_name: string;
  bank_name?: string;
  currency: string;
  ledger_account_id?: string;
  ledger_account_code?: string;
  ledger_account_name?: string;
  book_lines: number;
  matched_book_lines: number;
  unmatched_book_lines: number;
  ledger_balance: string;
  statement_lines: number;
  statement_total: string;
  statement_earliest?: string;
  statement_latest?: string;
  /** What somebody has to explain. The point of the whole report. */
  difference: string;
  /**
   * False when no statement has ever been imported — which is not the same as
   * an account that reconciles. Check this before showing `ties`, or an
   * account nobody has ever imported will read as clean.
   */
  has_statement_data: boolean;
  ties: boolean;
};

export type BankAccount = {
  id: string;
  account_name: string;
  bank_name?: string;
  masked_account_number?: string;
  currency: string;
  status: string;
  ledger_account_id?: string;
  ledger_account_code?: string;
  ledger_account_name?: string;
  transaction_count: number;
  created_at: string;
};

export type BankAccountCreate = {
  account_name: string;
  /** ISO 4217, exactly three characters. */
  currency: string;
  /**
   * The ledger account this bank account reconciles against. Getting this
   * wrong means reconciling against the wrong balance permanently, so the
   * backend refuses a non-cash account and a ledger account already claimed
   * by another bank account.
   */
  ledger_account_id: string;
  bank_name?: string;
  masked_account_number?: string;
};

export type StatementRow = {
  transaction_date: string;
  /** A money string, not a number. Negative for money leaving the account. */
  amount: string;
  description?: string;
  counterparty_name?: string;
  /**
   * The bank's own identifier where it supplies one. Trusted over the content
   * fingerprint, because the bank knows what counts as one transaction.
   */
  external_id?: string;
};

/**
 * A row the import held back because it looked like one already on file.
 *
 * Unlike every other type here, `description` really can arrive as `null`:
 * the backend builds these as raw dicts inside `StatementImportResult`, and
 * that route is not declared `response_model_exclude_none=True`. Handle both.
 */
export type StatementDuplicate = {
  transaction_date: string;
  amount: string;
  description?: string | null;
  /** The external id or content fingerprint that collided. */
  external_id: string;
};

export type PossibleStatementDuplicate = {
  /** Bare `YYYY-MM-DD`. */
  transaction_date: string;
  /** Decimal string, signed. Negative is money out. */
  amount: string;
  description?: string | null;
  /** How the row already on file words the same day and amount. */
  existing_descriptions: string[];
};

export type StatementImportResult = {
  imported: number;
  /**
   * Never discard these. Two identical payments on one day are legitimate and
   * only a person can tell, so show them and offer a forced re-import.
   */
  duplicates: StatementDuplicate[];
  /**
   * Same day and same amount as a row already on file, worded differently.
   *
   * This is what one transaction looks like arriving from a second source — a
   * PDF of a month already imported as CSV, say. The exact fingerprint misses
   * it because the descriptions never match, and importing it silently doubles
   * the account. Held back for a person instead.
   */
  possible_duplicates?: PossibleStatementDuplicate[];
};

export type BankTransaction = {
  id: string;
  external_id?: string;
  transaction_date: string;
  description?: string;
  amount: string;
  currency: string;
  status: string;
  counterparty_name?: string;
  journal_entry_id?: string;
  entry_number?: string;
  created_at: string;
};

/** `draft` is being worked on, `reconciled` is closed, `reopened` was closed and undone. */
export type ReconciliationStatus = "draft" | "reconciled" | "reopened";

export type Reconciliation = {
  id: string;
  reconciliation_number: string;
  status: ReconciliationStatus;
  bank_account_id: string;
  statement_starts_on: string;
  statement_ends_on: string;
  statement_opening_balance: string;
  statement_closing_balance: string;
  reconciled_at?: string;
  reopened_at?: string;
  created_at: string;
};

export type ReconciliationCreate = {
  statement_starts_on: string;
  statement_ends_on: string;
  statement_opening_balance: string;
  statement_closing_balance: string;
};

/**
 * One pairing between a bank line and a book line.
 *
 * Deliberately loose: this route is being built in parallel, so the declared
 * fields are the ones the UI needs and the index signature keeps anything
 * extra readable without a type error.
 */
export type ReconciliationItem = {
  id: string;
  bank_transaction_id?: string;
  journal_line_id?: string;
  journal_entry_id?: string;
  entry_number?: string;
  transaction_date?: string;
  description?: string;
  amount?: string;
  matched_at?: string;
  [key: string]: unknown;
};

/** An unpaired line on either side, in whatever shape the route reports it. */
export type ReconciliationUnmatchedLine = {
  id: string;
  transaction_date?: string;
  description?: string;
  amount?: string;
  [key: string]: unknown;
};

/** A statement line in the period that someone took off the statement. */
export type ExcludedBankLine = ReconciliationUnmatchedLine & {
  excluded_at: string;
  excluded_reason?: string | null;
};

export type ReconciliationDetail = Reconciliation & {
  matched: ReconciliationItem[];
  unmatched_bank_lines: ReconciliationUnmatchedLine[];
  unmatched_book_lines: ReconciliationUnmatchedLine[];
  /** Not counted anywhere; listed so a mistaken exclusion can be restored. */
  excluded_bank_lines?: ExcludedBankLine[];
  cleared_balance: string;
  difference: string;
  /** False until the difference is nil. Closing anyway is refused server-side. */
  can_close: boolean;
};

/**
 * What one auto-match run did.
 *
 * Loose for the same reason as {@link ReconciliationItem}: read `matched` for
 * the count and re-fetch the detail for the authoritative state.
 */
export type AutoMatchResult = {
  matched?: number;
  items?: ReconciliationItem[];
  [key: string]: unknown;
};

/** A statement line after it was excluded or restored. */
export type BankLineExclusion = {
  id: string;
  bank_account_id: string;
  transaction_date: string;
  description?: string | null;
  amount: string;
  currency: string;
  external_id?: string | null;
  /** Null once restored. */
  excluded_at?: string | null;
  excluded_reason?: string | null;
};

/** Either balance may be left out to keep it as it is. */
export type StatementBalancesInput = {
  statementOpeningBalance?: string;
  statementClosingBalance?: string;
  reason?: string;
};

/** A client that can also send PATCH, which correcting balances needs. */
type PatchingClient = AccountingClient & {
  patch?<T>(path: string, body: unknown): Promise<ApiResponse<T>>;
};

/** Which side of the reconciliation to pair. At least one is required. */
export type ReconciliationMatchInput = {
  bankTransactionId?: string;
  journalLineId?: string;
};

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

/**
 * Problem slugs these routes raise on purpose. Each one is a state the UI can
 * explain and offer a next step for, rather than a generic failure.
 *
 * The server's `detail` is written for a person to read — surface it, never
 * replace it with a message of your own.
 */
export type BankingProblemSlug =
  | "bank-account-not-found"
  | "ledger-account-not-found"
  | "ledger-account-not-cash"
  | "ledger-account-already-mapped"
  | "reconciliation-not-found"
  | "reconciliation-does-not-balance"
  | "reconciliation-already-closed"
  | "bank-transaction-matched";

export const BANKING_PROBLEM_SLUGS: readonly BankingProblemSlug[] = [
  "bank-account-not-found",
  "ledger-account-not-found",
  "ledger-account-not-cash",
  "ledger-account-already-mapped",
  "reconciliation-not-found",
  "reconciliation-does-not-balance",
  "reconciliation-already-closed",
  "bank-transaction-matched"
];

/**
 * The slug behind a rejected banking call, or `null` if it was not a
 * problem+json failure.
 *
 * Banking lives on the accounting routes and reuses
 * {@link AccountingProblemError}, so one `instanceof` check covers the whole
 * accounting surface.
 */
export function bankingProblemSlug(error: unknown): string | null {
  if (error instanceof ApiProblemError) return problemSlug(error.type);
  return null;
}

/** True when `error` is one of the banking states the UI has a specific answer for. */
export function isBankingProblem(error: unknown, slug: BankingProblemSlug): boolean {
  return bankingProblemSlug(error) === slug;
}

/**
 * Rerun a call so any problem+json failure carries its slug.
 *
 * Nothing else is touched: network failures, `ApiHttpError` and `ApiParseError`
 * propagate exactly as `lib/api.ts` threw them, so a dead backend can never
 * resolve into an empty list that reads like real data.
 */
async function withSlug<T>(run: () => Promise<{ data: T }>): Promise<T> {
  try {
    return (await run()).data;
  } catch (error) {
    if (error instanceof ApiProblemError && !(error instanceof AccountingProblemError)) {
      throw new AccountingProblemError(error);
    }
    throw error;
  }
}

// ---------------------------------------------------------------------------
// Routes
// ---------------------------------------------------------------------------

function queryString(
  parameters: Record<string, string | number | boolean | undefined>
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(parameters)) {
    if (value !== undefined && value !== "") search.set(key, String(value));
  }
  const rendered = search.toString();
  return rendered ? `?${rendered}` : "";
}

function base(businessId: string): string {
  return `/v1/businesses/${encodeURIComponent(businessId)}/accounting`;
}

function segment(value: string): string {
  return encodeURIComponent(value);
}

/** Where every bank account stands against its ledger account. */
export function getReconciliationStatus(
  client: AccountingClient,
  businessId: string
): Promise<ReconciliationStatusRow[]> {
  return withSlug(() =>
    client.get<ReconciliationStatusRow[]>(`${base(businessId)}/reconciliation-status`)
  );
}

export function listBankAccounts(
  client: AccountingClient,
  businessId: string,
  options: { includeArchived?: boolean } = {}
): Promise<BankAccount[]> {
  const query = queryString({ include_archived: options.includeArchived });
  return withSlug(() => client.get<BankAccount[]>(`${base(businessId)}/bank-accounts${query}`));
}

/** Create a bank account. Rejects a ledger account that is not cash or already mapped. */
export function createBankAccount(
  client: AccountingClient,
  businessId: string,
  input: BankAccountCreate
): Promise<BankAccount> {
  return withSlug(() => client.post<BankAccount>(`${base(businessId)}/bank-accounts`, input));
}

/** Archive an account, freeing its ledger account for a correct mapping. */
export function archiveBankAccount(
  client: AccountingClient,
  businessId: string,
  bankAccountId: string
): Promise<BankAccount> {
  return withSlug(() =>
    client.post<BankAccount>(
      `${base(businessId)}/bank-accounts/${segment(bankAccountId)}/archive`,
      {}
    )
  );
}

/**
 * A row read off a statement PDF. Not imported — these come back for a person
 * to check, and only the ordinary import route writes anything.
 */
export type ExtractedStatementRow = {
  transaction_date: string;
  amount: string;
  description?: string;
  external_id?: string;
};

/** A row the reader could not parse, reported rather than quietly dropped. */
export type RejectedStatementRow = {
  reason: string;
  raw: Record<string, string | null>;
};

/**
 * What was read off a PDF, and whether it can be shown to add up.
 *
 * `control_total_difference` is the value that matters: statements print their
 * own opening and closing balance, so `closing - (opening + rows_total)` proves
 * whether a row was dropped, duplicated, or read with the wrong sign. Zero means
 * the reading is arithmetically complete. `null` means the statement printed no
 * balances to check against, so nothing was verified.
 */
export type StatementExtraction = {
  rows: ExtractedStatementRow[];
  rejected: RejectedStatementRow[];
  opening_balance?: string;
  closing_balance?: string;
  rows_total: string;
  control_total_difference?: string;
  balances: boolean;
  period_start?: string;
  period_end?: string;
  account_hint?: string;
  model: string;
};

/**
 * Read a statement PDF into rows for review. Writes nothing.
 *
 * Extraction and import are separate calls on purpose: a model reading a PDF can
 * be wrong in ways that look right, so what comes back is a proposal a person
 * confirms, never a posting.
 */
export function extractStatement(
  client: AccountingClient,
  businessId: string,
  bankAccountId: string,
  file: File
): Promise<StatementExtraction> {
  const form = new FormData();
  form.append("file", file);
  return withSlug(() =>
    client.upload<StatementExtraction>(
      `${base(businessId)}/bank-accounts/${segment(bankAccountId)}/statement-extract`,
      form
    )
  );
}

/**
 * Import statement rows, reporting what looked like a duplicate.
 *
 * `force` imports the held-back rows anyway; pass it only after a person has
 * looked at the `duplicates` from an unforced run.
 */
export function importStatement(
  client: AccountingClient,
  businessId: string,
  bankAccountId: string,
  rows: StatementRow[],
  options: { force?: boolean } = {}
): Promise<StatementImportResult> {
  return withSlug(() =>
    client.post<StatementImportResult>(
      `${base(businessId)}/bank-accounts/${segment(bankAccountId)}/statement-import`,
      { rows, force: options.force ?? false }
    )
  );
}

export function listBankTransactions(
  client: AccountingClient,
  businessId: string,
  bankAccountId: string
): Promise<BankTransaction[]> {
  return withSlug(() =>
    client.get<BankTransaction[]>(
      `${base(businessId)}/bank-accounts/${segment(bankAccountId)}/transactions`
    )
  );
}

export function createReconciliation(
  client: AccountingClient,
  businessId: string,
  bankAccountId: string,
  input: ReconciliationCreate
): Promise<Reconciliation> {
  return withSlug(() =>
    client.post<Reconciliation>(
      `${base(businessId)}/bank-accounts/${segment(bankAccountId)}/reconciliations`,
      input
    )
  );
}

export function listReconciliations(
  client: AccountingClient,
  businessId: string,
  bankAccountId: string
): Promise<Reconciliation[]> {
  return withSlug(() =>
    client.get<Reconciliation[]>(
      `${base(businessId)}/bank-accounts/${segment(bankAccountId)}/reconciliations`
    )
  );
}

/** One reconciliation with both sides of the match laid out. */
export function getReconciliation(
  client: AccountingClient,
  businessId: string,
  reconciliationId: string
): Promise<ReconciliationDetail> {
  return withSlug(() =>
    client.get<ReconciliationDetail>(
      `${base(businessId)}/reconciliations/${segment(reconciliationId)}`
    )
  );
}

/**
 * Pair everything the backend is confident about.
 *
 * `windowDays` widens how far apart a bank line and a book line may be dated
 * and still count as the same event.
 */
export function autoMatchReconciliation(
  client: AccountingClient,
  businessId: string,
  reconciliationId: string,
  options: { windowDays?: number } = {}
): Promise<AutoMatchResult> {
  return withSlug(() =>
    client.post<AutoMatchResult>(
      `${base(businessId)}/reconciliations/${segment(reconciliationId)}/auto-match`,
      options.windowDays === undefined ? {} : { window_days: options.windowDays }
    )
  );
}

/** Pair one bank line with one book line by hand. */
export function matchReconciliationItem(
  client: AccountingClient,
  businessId: string,
  reconciliationId: string,
  selection: ReconciliationMatchInput
): Promise<ReconciliationDetail> {
  const body: Record<string, string> = {};
  if (selection.bankTransactionId !== undefined) {
    body.bank_transaction_id = selection.bankTransactionId;
  }
  if (selection.journalLineId !== undefined) body.journal_line_id = selection.journalLineId;
  return withSlug(() =>
    client.post<ReconciliationDetail>(
      `${base(businessId)}/reconciliations/${segment(reconciliationId)}/match`,
      body
    )
  );
}

/** Undo one pairing. */
export function unmatchReconciliationItem(
  client: AccountingClient,
  businessId: string,
  reconciliationId: string,
  itemId: string
): Promise<ReconciliationDetail> {
  return withSlug(() =>
    client.post<ReconciliationDetail>(
      `${base(businessId)}/reconciliations/${segment(reconciliationId)}/unmatch`,
      { item_id: itemId }
    )
  );
}

/**
 * Take a statement line off the statement, such as a duplicate import.
 * Refused server-side while the line is matched; the line can be restored.
 */
export function excludeBankTransaction(
  client: AccountingClient,
  businessId: string,
  bankTransactionId: string,
  reason: string
): Promise<BankLineExclusion> {
  return withSlug(() =>
    client.post<BankLineExclusion>(
      `${base(businessId)}/bank-transactions/${segment(bankTransactionId)}/exclude`,
      { reason }
    )
  );
}

/** Put an excluded statement line back on the statement. */
export function restoreBankTransaction(
  client: AccountingClient,
  businessId: string,
  bankTransactionId: string
): Promise<BankLineExclusion> {
  return withSlug(() =>
    client.post<BankLineExclusion>(
      `${base(businessId)}/bank-transactions/${segment(bankTransactionId)}/restore`,
      {}
    )
  );
}

/** Correct an open reconciliation's statement opening or closing balance. */
export function updateStatementBalances(
  client: PatchingClient,
  businessId: string,
  reconciliationId: string,
  input: StatementBalancesInput
): Promise<ReconciliationDetail> {
  const patch = client.patch;
  if (!patch) return Promise.reject(new Error("This client cannot change balances."));
  const body: Record<string, string> = {};
  if (input.statementOpeningBalance !== undefined) {
    body.statement_opening_balance = input.statementOpeningBalance;
  }
  if (input.statementClosingBalance !== undefined) {
    body.statement_closing_balance = input.statementClosingBalance;
  }
  if (input.reason) body.reason = input.reason;
  return withSlug(() =>
    patch.call<PatchingClient, [string, unknown], Promise<ApiResponse<ReconciliationDetail>>>(
      client,
      `${base(businessId)}/reconciliations/${segment(reconciliationId)}`,
      body
    )
  );
}

/** Close a reconciliation. Refused server-side while the difference is not nil. */
export function closeReconciliation(
  client: AccountingClient,
  businessId: string,
  reconciliationId: string
): Promise<Reconciliation> {
  return withSlug(() =>
    client.post<Reconciliation>(
      `${base(businessId)}/reconciliations/${segment(reconciliationId)}/close`,
      {}
    )
  );
}

/** Undo a close, so a corrected statement can be worked through again. */
export function reopenReconciliation(
  client: AccountingClient,
  businessId: string,
  reconciliationId: string
): Promise<Reconciliation> {
  return withSlug(() =>
    client.post<Reconciliation>(
      `${base(businessId)}/reconciliations/${segment(reconciliationId)}/reopen`,
      {}
    )
  );
}

// ---------------------------------------------------------------------------
// Bound helper
// ---------------------------------------------------------------------------

/**
 * Bind a client and business id once, for components that work in one business.
 *
 * ```ts
 * const banking = createBankingApi(useApiClient(), businessId);
 * const report = await banking.getReconciliationStatus();
 * ```
 */
export function createBankingApi(client: PatchingClient, businessId: string) {
  return {
    getReconciliationStatus: () => getReconciliationStatus(client, businessId),
    listBankAccounts: (options?: { includeArchived?: boolean }) =>
      listBankAccounts(client, businessId, options),
    createBankAccount: (input: BankAccountCreate) => createBankAccount(client, businessId, input),
    archiveBankAccount: (bankAccountId: string) =>
      archiveBankAccount(client, businessId, bankAccountId),
    extractStatement: (bankAccountId: string, file: File) =>
      extractStatement(client, businessId, bankAccountId, file),
    importStatement: (bankAccountId: string, rows: StatementRow[], options?: { force?: boolean }) =>
      importStatement(client, businessId, bankAccountId, rows, options),
    listBankTransactions: (bankAccountId: string) =>
      listBankTransactions(client, businessId, bankAccountId),
    createReconciliation: (bankAccountId: string, input: ReconciliationCreate) =>
      createReconciliation(client, businessId, bankAccountId, input),
    listReconciliations: (bankAccountId: string) =>
      listReconciliations(client, businessId, bankAccountId),
    getReconciliation: (reconciliationId: string) =>
      getReconciliation(client, businessId, reconciliationId),
    autoMatchReconciliation: (reconciliationId: string, options?: { windowDays?: number }) =>
      autoMatchReconciliation(client, businessId, reconciliationId, options),
    matchReconciliationItem: (reconciliationId: string, selection: ReconciliationMatchInput) =>
      matchReconciliationItem(client, businessId, reconciliationId, selection),
    unmatchReconciliationItem: (reconciliationId: string, itemId: string) =>
      unmatchReconciliationItem(client, businessId, reconciliationId, itemId),
    excludeBankTransaction: (bankTransactionId: string, reason: string) =>
      excludeBankTransaction(client, businessId, bankTransactionId, reason),
    restoreBankTransaction: (bankTransactionId: string) =>
      restoreBankTransaction(client, businessId, bankTransactionId),
    updateStatementBalances: (reconciliationId: string, input: StatementBalancesInput) =>
      updateStatementBalances(client, businessId, reconciliationId, input),
    closeReconciliation: (reconciliationId: string) =>
      closeReconciliation(client, businessId, reconciliationId),
    reopenReconciliation: (reconciliationId: string) =>
      reopenReconciliation(client, businessId, reconciliationId)
  };
}

export type BankingApi = ReturnType<typeof createBankingApi>;
