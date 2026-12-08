import { describe, expect, it, vi } from "vitest";
import { ApiHttpError, ApiProblemError, createApiClient } from "@/lib/api";
import { AccountingProblemError } from "@/lib/accounting";
import {
  archiveBankAccount,
  autoMatchReconciliation,
  bankingProblemSlug,
  closeReconciliation,
  createBankAccount,
  createBankingApi,
  createReconciliation,
  excludeBankTransaction,
  getReconciliation,
  getReconciliationStatus,
  importStatement,
  isBankingProblem,
  listBankAccounts,
  listBankTransactions,
  listReconciliations,
  matchReconciliationItem,
  reopenReconciliation,
  restoreBankTransaction,
  unmatchReconciliationItem,
  updateStatementBalances,
  type BankAccount,
  type BankTransaction,
  type Reconciliation,
  type ReconciliationDetail,
  type ReconciliationStatusRow,
  type StatementImportResult,
  type StatementRow
} from "@/lib/banking";

const BUSINESS_ID = "business-1";
const ACCOUNT_ID = "bank-account-1";
const RECONCILIATION_ID = "reconciliation-1";
const API_URL = "https://api.example.test";
const ROOT = `${API_URL}/v1/businesses/${BUSINESS_ID}/accounting`;

/** A real client over a mocked fetch, so URL, method, envelope and errors are all exercised. */
function clientWith(fetcher: ReturnType<typeof vi.fn>) {
  return createApiClient({
    apiUrl: API_URL,
    getSession: async () => ({ access_token: "supabase-access-token" }),
    fetcher,
    createRequestId: () => "req-client-banking"
  });
}

function jsonFetch(data: unknown, status = 200) {
  return vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ data }), {
      status,
      headers: { "content-type": "application/json" }
    })
  );
}

function problemFetch({
  slug,
  title,
  detail,
  status = 409
}: {
  slug: string;
  title: string;
  detail: string;
  status?: number;
}) {
  return vi.fn().mockResolvedValue(
    new Response(
      JSON.stringify({
        type: `https://api.amoeba.app/problems/${slug}`,
        title,
        status,
        detail,
        request_id: "req-server-banking"
      }),
      { status, headers: { "content-type": "application/problem+json" } }
    )
  );
}

/** The URL and init the mocked fetch was called with. */
function callOf(fetcher: ReturnType<typeof vi.fn>): [string, RequestInit] {
  return fetcher.mock.calls[0] as [string, RequestInit];
}

function bodyOf(fetcher: ReturnType<typeof vi.fn>): unknown {
  return JSON.parse(String(callOf(fetcher)[1].body));
}

// ---------------------------------------------------------------------------
// Fixtures — shaped the way the routes actually serialise: money as strings,
// nullable fields omitted rather than sent as null.
// ---------------------------------------------------------------------------

const STATUS_ROW: ReconciliationStatusRow = {
  bank_account_id: ACCOUNT_ID,
  account_name: "Operating",
  bank_name: "First National",
  currency: "USD",
  ledger_account_id: "ledger-1",
  ledger_account_code: "1010",
  ledger_account_name: "Cash — Operating",
  book_lines: 42,
  matched_book_lines: 40,
  unmatched_book_lines: 2,
  ledger_balance: "18450.250000",
  statement_lines: 41,
  statement_total: "18300.000000",
  statement_earliest: "2026-01-02",
  statement_latest: "2026-06-30",
  difference: "150.250000",
  has_statement_data: true,
  ties: false
};

const BANK_ACCOUNT: BankAccount = {
  id: ACCOUNT_ID,
  account_name: "Operating",
  bank_name: "First National",
  masked_account_number: "****4021",
  currency: "USD",
  status: "active",
  ledger_account_id: "ledger-1",
  ledger_account_code: "1010",
  ledger_account_name: "Cash — Operating",
  transaction_count: 41,
  created_at: "2026-01-01T00:00:00Z"
};

const BANK_TRANSACTION: BankTransaction = {
  id: "bank-txn-1",
  external_id: "FN-99120",
  transaction_date: "2026-06-30",
  description: "ACH credit",
  amount: "1200.000000",
  currency: "USD",
  status: "posted",
  created_at: "2026-07-01T00:00:00Z"
};

const RECONCILIATION: Reconciliation = {
  id: RECONCILIATION_ID,
  reconciliation_number: "REC-2026-06",
  status: "draft",
  bank_account_id: ACCOUNT_ID,
  statement_starts_on: "2026-06-01",
  statement_ends_on: "2026-06-30",
  statement_opening_balance: "17100.000000",
  statement_closing_balance: "18300.000000",
  created_at: "2026-07-01T00:00:00Z"
};

const RECONCILIATION_DETAIL: ReconciliationDetail = {
  ...RECONCILIATION,
  matched: [
    {
      id: "item-1",
      bank_transaction_id: "bank-txn-1",
      journal_line_id: "line-1",
      amount: "1200.000000"
    }
  ],
  unmatched_bank_lines: [{ id: "bank-txn-2", amount: "150.250000" }],
  unmatched_book_lines: [{ id: "line-2", amount: "150.250000" }],
  cleared_balance: "18150.000000",
  difference: "150.250000",
  can_close: false
};

const STATEMENT_ROWS: StatementRow[] = [
  {
    transaction_date: "2026-06-30",
    amount: "1200.000000",
    description: "ACH credit",
    counterparty_name: "Acme LLC",
    external_id: "FN-99120"
  },
  { transaction_date: "2026-06-30", amount: "-45.500000" }
];

describe("bank account routes", () => {
  it("reads the reconciliation status report and unwraps the data envelope", async () => {
    const fetcher = jsonFetch([STATUS_ROW]);

    await expect(getReconciliationStatus(clientWith(fetcher), BUSINESS_ID)).resolves.toEqual([
      STATUS_ROW
    ]);

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${ROOT}/reconciliation-status`);
    expect(init.method).toBe("GET");
  });

  it("keeps money as the strings the backend sent, digit for digit", async () => {
    const fetcher = jsonFetch([STATUS_ROW]);

    const [row] = await getReconciliationStatus(clientWith(fetcher), BUSINESS_ID);

    // Parsing to a number would round these and the report would stop tying out.
    expect(row.ledger_balance).toBe("18450.250000");
    expect(row.difference).toBe("150.250000");
    expect(typeof row.difference).toBe("string");
  });

  it("lists bank accounts without a query by default", async () => {
    const fetcher = jsonFetch([BANK_ACCOUNT]);

    await expect(listBankAccounts(clientWith(fetcher), BUSINESS_ID)).resolves.toEqual([
      BANK_ACCOUNT
    ]);

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/bank-accounts`);
  });

  it("sends include_archived when it is asked for", async () => {
    const fetcher = jsonFetch([]);

    await listBankAccounts(clientWith(fetcher), BUSINESS_ID, { includeArchived: true });

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/bank-accounts?include_archived=true`);
  });

  it("creates a bank account, posting the body through and reading a 201", async () => {
    const fetcher = jsonFetch(BANK_ACCOUNT, 201);

    await expect(
      createBankAccount(clientWith(fetcher), BUSINESS_ID, {
        account_name: "Operating",
        currency: "USD",
        ledger_account_id: "ledger-1",
        bank_name: "First National"
      })
    ).resolves.toEqual(BANK_ACCOUNT);

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${ROOT}/bank-accounts`);
    expect(init.method).toBe("POST");
    expect(bodyOf(fetcher)).toEqual({
      account_name: "Operating",
      currency: "USD",
      ledger_account_id: "ledger-1",
      bank_name: "First National"
    });
  });

  it("archives a bank account with an empty body", async () => {
    const fetcher = jsonFetch({ ...BANK_ACCOUNT, status: "archived" });

    await expect(
      archiveBankAccount(clientWith(fetcher), BUSINESS_ID, ACCOUNT_ID)
    ).resolves.toMatchObject({ status: "archived" });

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${ROOT}/bank-accounts/${ACCOUNT_ID}/archive`);
    expect(init.method).toBe("POST");
    expect(bodyOf(fetcher)).toEqual({});
  });

  it("lists bank transactions for one account", async () => {
    const fetcher = jsonFetch([BANK_TRANSACTION]);

    await expect(
      listBankTransactions(clientWith(fetcher), BUSINESS_ID, ACCOUNT_ID)
    ).resolves.toEqual([BANK_TRANSACTION]);

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/bank-accounts/${ACCOUNT_ID}/transactions`);
  });

  it("escapes path segments rather than splicing them into the URL raw", async () => {
    const fetcher = jsonFetch([]);

    await listBankTransactions(clientWith(fetcher), "biz/../other", "acct 1");

    expect(callOf(fetcher)[0]).toBe(
      `${API_URL}/v1/businesses/biz%2F..%2Fother/accounting/bank-accounts/acct%201/transactions`
    );
  });

  it("sends the Supabase bearer token on banking calls", async () => {
    const fetcher = jsonFetch([]);

    await listBankAccounts(clientWith(fetcher), BUSINESS_ID);

    expect(callOf(fetcher)[1].headers).toMatchObject({
      Authorization: "Bearer supabase-access-token",
      "X-Request-ID": "req-client-banking"
    });
  });
});

describe("statement import", () => {
  const RESULT: StatementImportResult = {
    imported: 1,
    duplicates: [
      {
        transaction_date: "2026-06-30",
        amount: "1200.000000",
        description: "ACH credit",
        external_id: "FN-99120"
      },
      {
        transaction_date: "2026-06-29",
        amount: "-45.500000",
        description: null,
        external_id: "sha256:abc123"
      }
    ]
  };

  it("posts the rows and defaults force to false", async () => {
    const fetcher = jsonFetch(RESULT);

    await importStatement(clientWith(fetcher), BUSINESS_ID, ACCOUNT_ID, STATEMENT_ROWS);

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${ROOT}/bank-accounts/${ACCOUNT_ID}/statement-import`);
    expect(init.method).toBe("POST");
    expect(bodyOf(fetcher)).toEqual({ rows: STATEMENT_ROWS, force: false });
  });

  it("sends force when a person has decided the duplicates are real", async () => {
    const fetcher = jsonFetch({ imported: 2, duplicates: [] });

    await importStatement(clientWith(fetcher), BUSINESS_ID, ACCOUNT_ID, STATEMENT_ROWS, {
      force: true
    });

    expect(bodyOf(fetcher)).toMatchObject({ force: true });
  });

  it("hands back every duplicate intact, nulls and all", async () => {
    const fetcher = jsonFetch(RESULT);

    const result = await importStatement(
      clientWith(fetcher),
      BUSINESS_ID,
      ACCOUNT_ID,
      STATEMENT_ROWS
    );

    // Dropping or reshaping these would hide rows the import silently skipped.
    expect(result).toEqual(RESULT);
    expect(result.imported).toBe(1);
    expect(result.duplicates).toHaveLength(2);
    expect(result.duplicates[0].external_id).toBe("FN-99120");
    expect(result.duplicates[1].description).toBeNull();
    expect(result.duplicates[1].amount).toBe("-45.500000");
  });
});

describe("reconciliation routes", () => {
  it("opens a reconciliation for a bank account", async () => {
    const fetcher = jsonFetch(RECONCILIATION);
    const input = {
      statement_starts_on: "2026-06-01",
      statement_ends_on: "2026-06-30",
      statement_opening_balance: "17100.000000",
      statement_closing_balance: "18300.000000"
    };

    await expect(
      createReconciliation(clientWith(fetcher), BUSINESS_ID, ACCOUNT_ID, input)
    ).resolves.toEqual(RECONCILIATION);

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${ROOT}/bank-accounts/${ACCOUNT_ID}/reconciliations`);
    expect(init.method).toBe("POST");
    expect(bodyOf(fetcher)).toEqual(input);
  });

  it("lists reconciliations for a bank account", async () => {
    const fetcher = jsonFetch([RECONCILIATION]);

    await expect(
      listReconciliations(clientWith(fetcher), BUSINESS_ID, ACCOUNT_ID)
    ).resolves.toEqual([RECONCILIATION]);

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${ROOT}/bank-accounts/${ACCOUNT_ID}/reconciliations`);
    expect(init.method).toBe("GET");
  });

  it("reads one reconciliation with both sides of the match", async () => {
    const fetcher = jsonFetch(RECONCILIATION_DETAIL);

    const detail = await getReconciliation(clientWith(fetcher), BUSINESS_ID, RECONCILIATION_ID);

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/reconciliations/${RECONCILIATION_ID}`);
    expect(detail).toEqual(RECONCILIATION_DETAIL);
    expect(detail.matched).toHaveLength(1);
    expect(detail.cleared_balance).toBe("18150.000000");
    expect(detail.can_close).toBe(false);
  });

  it("auto-matches with no window by default", async () => {
    const fetcher = jsonFetch({ matched: 12 });

    await expect(
      autoMatchReconciliation(clientWith(fetcher), BUSINESS_ID, RECONCILIATION_ID)
    ).resolves.toEqual({ matched: 12 });

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${ROOT}/reconciliations/${RECONCILIATION_ID}/auto-match`);
    expect(init.method).toBe("POST");
    expect(bodyOf(fetcher)).toEqual({});
  });

  it("passes window_days through when it is set", async () => {
    const fetcher = jsonFetch({ matched: 3 });

    await autoMatchReconciliation(clientWith(fetcher), BUSINESS_ID, RECONCILIATION_ID, {
      windowDays: 5
    });

    expect(bodyOf(fetcher)).toEqual({ window_days: 5 });
  });

  it("matches one side, omitting the key that was not given", async () => {
    const fetcher = jsonFetch(RECONCILIATION_DETAIL);

    await matchReconciliationItem(clientWith(fetcher), BUSINESS_ID, RECONCILIATION_ID, {
      bankTransactionId: "bank-txn-1"
    });

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/reconciliations/${RECONCILIATION_ID}/match`);
    expect(bodyOf(fetcher)).toEqual({ bank_transaction_id: "bank-txn-1" });
  });

  it("matches both sides when both are given", async () => {
    const fetcher = jsonFetch(RECONCILIATION_DETAIL);

    await matchReconciliationItem(clientWith(fetcher), BUSINESS_ID, RECONCILIATION_ID, {
      bankTransactionId: "bank-txn-1",
      journalLineId: "line-1"
    });

    expect(bodyOf(fetcher)).toEqual({
      bank_transaction_id: "bank-txn-1",
      journal_line_id: "line-1"
    });
  });

  it("unmatches by item id", async () => {
    const fetcher = jsonFetch(RECONCILIATION_DETAIL);

    await unmatchReconciliationItem(clientWith(fetcher), BUSINESS_ID, RECONCILIATION_ID, "item-1");

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/reconciliations/${RECONCILIATION_ID}/unmatch`);
    expect(bodyOf(fetcher)).toEqual({ item_id: "item-1" });
  });

  it("closes and reopens with an empty body", async () => {
    const closeFetcher = jsonFetch({ ...RECONCILIATION, status: "reconciled" });
    await expect(
      closeReconciliation(clientWith(closeFetcher), BUSINESS_ID, RECONCILIATION_ID)
    ).resolves.toMatchObject({ status: "reconciled" });
    expect(callOf(closeFetcher)[0]).toBe(`${ROOT}/reconciliations/${RECONCILIATION_ID}/close`);
    expect(bodyOf(closeFetcher)).toEqual({});

    const reopenFetcher = jsonFetch({ ...RECONCILIATION, status: "reopened" });
    await expect(
      reopenReconciliation(clientWith(reopenFetcher), BUSINESS_ID, RECONCILIATION_ID)
    ).resolves.toMatchObject({ status: "reopened" });
    expect(callOf(reopenFetcher)[0]).toBe(`${ROOT}/reconciliations/${RECONCILIATION_ID}/reopen`);
    expect(bodyOf(reopenFetcher)).toEqual({});
  });
});

describe("banking problem responses", () => {
  const cases: { slug: string; title: string; detail: string; status: number }[] = [
    {
      slug: "ledger-account-already-mapped",
      title: "That ledger account is already in use",
      detail:
        "'Operating' already reconciles against 1010 Cash — Operating. Two bank accounts on one ledger account cannot both tie out.",
      status: 409
    },
    {
      slug: "ledger-account-not-cash",
      title: "That account does not hold money",
      detail:
        "4000 Sales is income. A bank statement can only be reconciled against an account that holds money.",
      status: 422
    },
    {
      slug: "bank-account-not-found",
      title: "Bank account not found",
      detail: "The requested bank account is not available.",
      status: 404
    },
    {
      slug: "reconciliation-not-found",
      title: "Reconciliation not found",
      detail: "That reconciliation is not available in this business.",
      status: 404
    },
    {
      slug: "reconciliation-does-not-balance",
      title: "The reconciliation does not balance",
      detail: "150.25 is still unexplained. Match or explain it before closing.",
      status: 422
    },
    {
      slug: "reconciliation-already-closed",
      title: "Reconciliation is already closed",
      detail: "REC-2026-06 is reconciled. Reopen it before making further changes.",
      status: 409
    }
  ];

  it.each(cases)("carries the slug, title and detail of $slug", async (problem) => {
    const client = clientWith(problemFetch(problem));

    const error = await createBankAccount(client, BUSINESS_ID, {
      account_name: "Operating",
      currency: "USD",
      ledger_account_id: "ledger-1"
    }).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiProblemError);
    expect(error).toMatchObject({
      slug: problem.slug,
      title: problem.title,
      detail: problem.detail,
      status: problem.status,
      requestId: "req-server-banking"
    });
    // The detail is written for a person to read, so it must survive as the
    // error message rather than being replaced by something generic.
    expect((error as Error).message).toBe(problem.detail);
    expect(bankingProblemSlug(error)).toBe(problem.slug);
  });

  it("stays an AccountingProblemError so existing error handling keeps working", async () => {
    const client = clientWith(
      problemFetch({
        slug: "reconciliation-does-not-balance",
        title: "The reconciliation does not balance",
        detail: "150.25 is still unexplained.",
        status: 422
      })
    );

    const error = await closeReconciliation(client, BUSINESS_ID, RECONCILIATION_ID).catch(
      (e: unknown) => e
    );

    expect(error).toBeInstanceOf(AccountingProblemError);
    expect(isBankingProblem(error, "reconciliation-does-not-balance")).toBe(true);
    expect(isBankingProblem(error, "reconciliation-already-closed")).toBe(false);
  });

  it("reports a statement import against an account that is gone", async () => {
    const client = clientWith(
      problemFetch({
        slug: "bank-account-not-found",
        title: "Bank account not found",
        detail: "The requested bank account is not available.",
        status: 404
      })
    );

    const error = await importStatement(client, BUSINESS_ID, ACCOUNT_ID, STATEMENT_ROWS).catch(
      (e: unknown) => e
    );

    expect(bankingProblemSlug(error)).toBe("bank-account-not-found");
    expect((error as AccountingProblemError).detail).toContain("not available");
  });

  it("leaves a non-problem HTTP failure as ApiHttpError", async () => {
    const client = clientWith(
      vi.fn().mockResolvedValue(
        new Response("<html>502 Bad Gateway</html>", {
          status: 502,
          headers: { "content-type": "text/html" }
        })
      )
    );

    const error = await getReconciliationStatus(client, BUSINESS_ID).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiHttpError);
    expect(error).not.toBeInstanceOf(AccountingProblemError);
    expect(bankingProblemSlug(error)).toBeNull();
  });

  it("returns null for anything that is not a problem+json error", () => {
    expect(bankingProblemSlug(new Error("offline"))).toBeNull();
    expect(bankingProblemSlug(null)).toBeNull();
  });

  it("does not silently resolve when the network fails", async () => {
    const fetcher = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    const client = clientWith(fetcher);

    // A resolved promise here would render a clean reconciliation report for
    // books nobody actually checked.
    await expect(getReconciliationStatus(client, BUSINESS_ID)).rejects.toThrow("Failed to fetch");
    await expect(listBankAccounts(client, BUSINESS_ID)).rejects.toBeInstanceOf(TypeError);
    await expect(
      importStatement(client, BUSINESS_ID, ACCOUNT_ID, STATEMENT_ROWS)
    ).rejects.toBeInstanceOf(TypeError);
    await expect(
      closeReconciliation(client, BUSINESS_ID, RECONCILIATION_ID)
    ).rejects.toBeInstanceOf(TypeError);
  });
});

describe("createBankingApi", () => {
  it("binds the client and business id", async () => {
    const fetcher = jsonFetch([STATUS_ROW]);
    const banking = createBankingApi(clientWith(fetcher), BUSINESS_ID);

    await expect(banking.getReconciliationStatus()).resolves.toEqual([STATUS_ROW]);

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/reconciliation-status`);
  });

  it("passes options through the bound helpers", async () => {
    const fetcher = jsonFetch({ imported: 0, duplicates: [] });
    const banking = createBankingApi(clientWith(fetcher), BUSINESS_ID);

    await banking.importStatement(ACCOUNT_ID, STATEMENT_ROWS, { force: true });

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/bank-accounts/${ACCOUNT_ID}/statement-import`);
    expect(bodyOf(fetcher)).toEqual({ rows: STATEMENT_ROWS, force: true });
  });
});

describe("excluding statement lines and correcting balances", () => {
  it("excludes a line with its reason", async () => {
    const fetcher = jsonFetch({ id: "line-1", excluded_at: "2026-10-31T00:00:00Z" });
    await excludeBankTransaction(clientWith(fetcher), BUSINESS_ID, "line-1", "Imported twice");

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/bank-transactions/line-1/exclude`);
    expect(bodyOf(fetcher)).toEqual({ reason: "Imported twice" });
  });

  it("restores a line", async () => {
    const fetcher = jsonFetch({ id: "line-1", excluded_at: null });
    await restoreBankTransaction(clientWith(fetcher), BUSINESS_ID, "line-1");

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/bank-transactions/line-1/restore`);
  });

  it("patches only the balances given", async () => {
    const fetcher = jsonFetch({ id: RECONCILIATION_ID });
    await updateStatementBalances(clientWith(fetcher), BUSINESS_ID, RECONCILIATION_ID, {
      statementClosingBalance: "80.94",
      reason: "Wrong export"
    });

    expect(callOf(fetcher)[0]).toBe(`${ROOT}/reconciliations/${RECONCILIATION_ID}`);
    expect(callOf(fetcher)[1].method).toBe("PATCH");
    expect(bodyOf(fetcher)).toEqual({ statement_closing_balance: "80.94", reason: "Wrong export" });
  });
});
