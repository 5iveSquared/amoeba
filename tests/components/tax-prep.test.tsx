import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TaxPrep } from "@/components/accounting/TaxPrep";
import { formatMoney, formatRate, isZero } from "@/lib/tax";
import type { TaxPrepClient } from "@/lib/tax";

const BUSINESS = "11111111-2222-4333-8444-555555555555";
const MARCH = "a0000000-0000-0000-0000-0000000000d2";
const FEBRUARY = "a0000000-0000-0000-0000-0000000000d1";

const PERIODS = [
  {
    id: MARCH,
    period_code: "2026-03",
    tax_year: 2026,
    starts_on: "2026-03-01",
    ends_on: "2026-03-31",
    status: "open",
    basis: "accrual",
    jurisdiction: null
  },
  {
    id: FEBRUARY,
    period_code: "2026-02",
    tax_year: 2026,
    starts_on: "2026-02-01",
    ends_on: "2026-02-28",
    status: "locked",
    basis: "accrual",
    jurisdiction: null
  }
];

const CLEAR_READINESS = {
  held_review_items: 0,
  unposted_bills: 0,
  unposted_invoices: 0,
  unreconciled_bank_accounts: 0,
  clear: true,
  complete: true,
  held_by_reason: {},
  held_items: [],
  bank_accounts: [],
  draft_bills: [],
  draft_invoices: []
};

function summary(overrides: Record<string, unknown> = {}) {
  return {
    period: {
      id: MARCH,
      period_code: "2026-03",
      tax_year: 2026,
      starts_on: "2026-03-01",
      ends_on: "2026-03-31",
      status: "open",
      basis: "accrual",
      jurisdiction: null,
      locked_at: null
    },
    period_selected_by: "latest_ended",
    currencies: ["EUR", "USD"],
    output_tax: { EUR: "40.000000", USD: "200.000000" },
    input_tax: { EUR: "0.000000", USD: "180.000000" },
    recoverable_input_tax: { EUR: "0.000000", USD: "140.000000" },
    net_due: { EUR: "40.000000", USD: "60.000000" },
    neutral_tax: { EUR: "0.000000", USD: "0.000000" },
    taxable_amount: { EUR: "200.000000", USD: "1900.000000" },
    transaction_count: 4,
    excluded_transactions: { unposted: 0, untraced: 0 },
    by_tax_code: [
      {
        tax_code_id: "90000000-0000-0000-0000-0000000000c2",
        tax_code: "VAT-IN",
        direction: "input",
        currency: "USD",
        rate: "0.20",
        taxable: "500.000000",
        tax: "100.000000",
        recoverable: "100.000000",
        document_count: 1
      },
      {
        tax_code_id: "90000000-0000-0000-0000-0000000000c1",
        tax_code: "VAT-OUT",
        direction: "output",
        currency: "USD",
        rate: null,
        taxable: "1000.000000",
        tax: "200.000000",
        recoverable: "0.000000",
        document_count: 1
      }
    ],
    readiness: CLEAR_READINESS,
    ...overrides
  };
}

function transaction(overrides: Record<string, unknown> = {}) {
  return {
    id: "t-1",
    transaction_date: "2026-03-10",
    direction: "output",
    currency: "USD",
    taxable_amount: "1000.000000",
    tax_amount: "200.000000",
    recoverable_amount: "0.000000",
    tax_code: "VAT-OUT",
    tax_code_id: "90000000-0000-0000-0000-0000000000c1",
    rate: "0.20",
    source_type: "invoice",
    source_id: "b0000000-0000-0000-0000-0000000000e3",
    source_number: "INV-1",
    journal_entry_id: "e-1",
    journal_line_id: null,
    entry_number: "JE-1",
    entry_date: "2026-03-10",
    ...overrides
  };
}

type Responses = {
  summary?: Record<string, unknown>;
  transactions?: Record<string, unknown>;
  periods?: unknown[];
  /** Keyed by the `before` cursor, for the "Load more" page. */
  pages?: Record<string, Record<string, unknown>>;
};

function client(responses: Responses = {}, overrides: Partial<TaxPrepClient> = {}) {
  const get = vi.fn().mockImplementation((path: string) => {
    if (path.includes("/tax-periods")) {
      return Promise.resolve({ data: responses.periods ?? PERIODS });
    }
    if (path.includes("/tax-prep/transactions")) {
      const before = new URL(`http://x${path}`).searchParams.get("before");
      if (before && responses.pages?.[before]) {
        return Promise.resolve({ data: responses.pages[before] });
      }
      return Promise.resolve({
        data: responses.transactions ?? {
          period: null,
          transactions: [transaction()],
          next_cursor: null,
          limit: 50,
          filters: {}
        }
      });
    }
    return Promise.resolve({ data: responses.summary ?? summary() });
  });
  return { get, downloadBlob: vi.fn(), ...overrides } as unknown as TaxPrepClient & {
    get: ReturnType<typeof vi.fn>;
    downloadBlob: ReturnType<typeof vi.fn>;
  };
}

function renderTaxPrep(responses: Responses = {}, overrides: Partial<TaxPrepClient> = {}) {
  const api = client(responses, overrides);
  const navigate = vi.fn();
  render(
    <TaxPrep businessId={BUSINESS} businessLabel="Tax Co" client={api} navigate={navigate} />
  );
  return { api, navigate };
}

describe("formatMoney", () => {
  it("keeps every digit it was given rather than parsing a float", () => {
    // A float would round the last cent off this.
    expect(formatMoney("9007199254740993.01")).toBe("9,007,199,254,740,993.01");
    expect(formatMoney("200.000000")).toBe("200.00");
    expect(formatMoney("-1234.5")).toBe("-1,234.50");
    expect(formatMoney("40", "EUR")).toBe("40.00 EUR");
  });

  it("says nothing rather than zero when there is no figure", () => {
    expect(formatMoney(undefined)).toBe("—");
    expect(formatMoney(null)).toBe("—");
    expect(formatMoney("")).toBe("—");
  });
});

describe("formatRate", () => {
  it.each([
    ["0.20", "20%"],
    ["0.2", "20%"],
    ["0.075", "7.5%"],
    ["1", "100%"]
  ])("renders %s as %s", (rate, expected) => {
    expect(formatRate(rate)).toBe(expected);
  });

  it("shows no rate when none was recorded", () => {
    expect(formatRate(null)).toBe("—");
    expect(formatRate("")).toBe("—");
  });
});

describe("isZero", () => {
  it.each(["0", "0.000000", "-0.00", ""])("treats %s as zero", (value) => {
    expect(isZero(value)).toBe(true);
  });

  it.each(["0.01", "-0.01", "200.000000"])("treats %s as a figure", (value) => {
    expect(isZero(value)).toBe(false);
  });
});

describe("TaxPrep", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("has exactly one h1 and says Amoeba does not file", async () => {
    renderTaxPrep();

    expect(await screen.findByRole("heading", { level: 1, name: "Tax Prep" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByText(/does not file returns and does not estimate/i)).toBeInTheDocument();
  });

  it("shows each currency's figures separately and never a combined total", async () => {
    renderTaxPrep();

    const usd = within(await screen.findByLabelText("USD figures"));
    expect(usd.getByText("200.00")).toBeInTheDocument();
    expect(usd.getByText("60.00")).toBeInTheDocument();

    const eur = within(screen.getByLabelText("EUR figures"));
    // EUR shows 40.00 twice: as output tax, and as the net due it becomes.
    expect(eur.getAllByText("40.00")).toHaveLength(2);
    // 240.00 would be the two output figures added together.
    expect(screen.queryByText("240.00")).not.toBeInTheDocument();
  });

  it("says which period it chose when the caller did not name one", async () => {
    renderTaxPrep();

    expect(
      await screen.findByText(/most recent period that has ended/i)
    ).toBeInTheDocument();
  });

  it("reloads the figures for the period the picker selects", async () => {
    const { api } = renderTaxPrep();
    await screen.findByLabelText("USD figures");

    fireEvent.change(screen.getByLabelText("Period"), { target: { value: FEBRUARY } });

    await waitFor(() =>
      expect(
        api.get.mock.calls.some(
          (call: unknown[]) =>
            typeof call[0] === "string" &&
            (call[0] as string).includes("/tax-prep?") &&
            (call[0] as string).includes(FEBRUARY)
        )
      ).toBe(true)
    );
  });

  it("says a period has no tax rather than showing zeros", async () => {
    renderTaxPrep({
      summary: summary({
        currencies: [],
        output_tax: {},
        input_tax: {},
        recoverable_input_tax: {},
        net_due: {},
        by_tax_code: [],
        transaction_count: 0
      })
    });

    expect(await screen.findByText(/No tax posted in 2026-03/i)).toBeInTheDocument();
    expect(screen.getByText(/it is an empty period/i)).toBeInTheDocument();
    expect(screen.getByText(/No tax code has posted activity/i)).toBeInTheDocument();
  });

  it("names the tax it could not count instead of folding it into a total", async () => {
    renderTaxPrep({
      summary: summary({ excluded_transactions: { unposted: 2, untraced: 1 } })
    });

    expect(
      await screen.findByText(/could not be counted/i)
    ).toBeInTheDocument();
    expect(screen.getByText(/journal entry that is not\s+posted/i)).toBeInTheDocument();
    expect(screen.getByText(/left out of every total above/i)).toBeInTheDocument();
  });

  it("shows no rate for a tax code that never recorded one", async () => {
    renderTaxPrep();

    // VAT-IN recorded 0.20; VAT-OUT recorded nothing, so its cell is a dash.
    expect(await screen.findByText("20%")).toBeInTheDocument();
    const outRow = screen.getByText("VAT-OUT", { selector: "strong" }).closest("tr")!;
    expect(within(outRow).getByText("—")).toBeInTheDocument();
  });

  it("says plainly that nothing is blocking a clear period", async () => {
    renderTaxPrep();

    expect(await screen.findByText(/Nothing is blocking this period/i)).toBeInTheDocument();
    expect(screen.getByText(/No document is held for review/i)).toBeInTheDocument();
    expect(screen.getByText(/A clear checklist is not a filed return/i)).toBeInTheDocument();
  });

  it("names what is blocking and links to the screen that clears it", async () => {
    const { navigate } = renderTaxPrep({
      summary: summary({
        readiness: {
          ...CLEAR_READINESS,
          clear: false,
          held_review_items: 2,
          unposted_bills: 1,
          held_by_reason: { no_tax_code: 2 }
        }
      })
    });

    expect(
      await screen.findByText(/held because their tax could not be resolved/i)
    ).toBeInTheDocument();
    expect(screen.getByText(/no tax code \(2\)/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Open the Review Queue/i }));
    expect(navigate).toHaveBeenCalledWith("/review-queue", BUSINESS);

    fireEvent.click(screen.getByRole("button", { name: /Tax Periods/i }));
    expect(navigate).toHaveBeenCalledWith("/tax-periods", BUSINESS);
  });

  it("says an empty period with dead intake is not ready, and where to fix it", async () => {
    const { navigate } = renderTaxPrep({
      summary: summary({
        readiness: {
          ...CLEAR_READINESS,
          clear: false,
          intake_not_running: true,
          bank_accounts_without_data: [{ bank_account_id: "ba-1", account_name: "Savings" }],
          intake_health: {
            posted_entries_in_period: 0,
            period_looks_empty: true,
            problems: [
              { key: "job_never_run", title: "Gmail inbox sweep has never run", detail: "No run has ever been recorded." }
            ],
            holds_close: true,
            warning: "2026-03 has no posted entries, and the intake that would have recorded it is not running."
          }
        }
      })
    });

    expect(await screen.findByText(/intake that would have recorded it is not running/i)).toBeInTheDocument();
    expect(screen.getByText("Gmail inbox sweep has never run")).toBeInTheDocument();
    expect(screen.getByText(/Nothing to reconcile.*Savings/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Open Automations/i }));
    expect(navigate).toHaveBeenCalledWith("/automations", BUSINESS);
  });

  it("warns when the readiness counts are only a floor", async () => {
    renderTaxPrep({
      summary: summary({ readiness: { ...CLEAR_READINESS, complete: false } })
    });

    expect(await screen.findByText(/a floor, not the whole answer/i)).toBeInTheDocument();
  });

  it("lists the transactions behind the totals with their document", async () => {
    renderTaxPrep();

    expect(await screen.findByText("INV-1")).toBeInTheDocument();
    const row = screen.getByText("INV-1").closest("tr")!;
    expect(within(row).getByText("JE-1")).toBeInTheDocument();
    expect(screen.getByText(/That is every posted tax transaction/i)).toBeInTheDocument();
  });

  it("filters the transactions by direction through the server", async () => {
    const { api } = renderTaxPrep();
    await screen.findByText("INV-1");

    fireEvent.change(screen.getByLabelText("Direction"), { target: { value: "input" } });

    await waitFor(() =>
      expect(
        api.get.mock.calls.some(
          (call: unknown[]) =>
            typeof call[0] === "string" && (call[0] as string).includes("direction=input")
        )
      ).toBe(true)
    );
  });

  it("loads the next page from the cursor rather than an offset", async () => {
    const { api } = renderTaxPrep({
      transactions: {
        period: null,
        transactions: [transaction()],
        next_cursor: "2026-03-10|t-1",
        limit: 50,
        filters: {}
      },
      pages: {
        "2026-03-10|t-1": {
          period: null,
          transactions: [transaction({ id: "t-2", source_number: "BILL-9" })],
          next_cursor: null,
          limit: 50,
          filters: {}
        }
      }
    });

    fireEvent.click(await screen.findByRole("button", { name: "Load more transactions" }));

    expect(await screen.findByText("BILL-9")).toBeInTheDocument();
    // The first page is still on screen: pages append, they do not replace.
    expect(screen.getByText("INV-1")).toBeInTheDocument();
    expect(
      api.get.mock.calls.some(
        (call: unknown[]) =>
          typeof call[0] === "string" &&
          (call[0] as string).includes(encodeURIComponent("2026-03-10|t-1"))
      )
    ).toBe(true);
  });

  it("says when no transaction matches the filters", async () => {
    renderTaxPrep({
      transactions: { period: null, transactions: [], next_cursor: null, limit: 50, filters: {} }
    });

    expect(
      await screen.findByText(/No posted tax transaction in this period matches/i)
    ).toBeInTheDocument();
  });

  it("downloads the export and names the file", async () => {
    const downloadBlob = vi.fn().mockResolvedValue({
      blob: new Blob(["transaction_date\r\n"], { type: "text/csv" }),
      filename: "tax-prep-2026-03.csv",
      contentType: "text/csv"
    });
    const { api } = renderTaxPrep({}, { downloadBlob });

    fireEvent.click(await screen.findByRole("button", { name: "Export this period as CSV" }));

    await waitFor(() => expect(downloadBlob).toHaveBeenCalledTimes(1));
    expect(downloadBlob.mock.calls[0][0]).toContain("/tax-prep/export.csv");
    expect(downloadBlob.mock.calls[0][0]).toContain(MARCH);
    expect(await screen.findByText(/Export downloaded as tax-prep-2026-03.csv/)).toBeInTheDocument();
    expect(api.get).toHaveBeenCalled();
  });

  it("says when the downloaded export was capped", async () => {
    const downloadBlob = vi.fn().mockResolvedValue({
      blob: new Blob(["# Truncated: this export stops at 10,000 rows\r\n"], { type: "text/csv" }),
      filename: "tax-prep-2026-03.csv",
      contentType: "text/csv"
    });
    renderTaxPrep({}, { downloadBlob });

    fireEvent.click(await screen.findByRole("button", { name: "Export this period as CSV" }));

    expect(await screen.findByText(/stops at the row cap/i)).toBeInTheDocument();
  });

  it("repeats the server's refusal when the export fails", async () => {
    const downloadBlob = vi.fn().mockRejectedValue(new Error("Network unreachable"));
    renderTaxPrep({}, { downloadBlob });

    fireEvent.click(await screen.findByRole("button", { name: "Export this period as CSV" }));

    expect(await screen.findByText(/Could not export: Network unreachable/)).toBeInTheDocument();
  });

  it("offers no export before a period is loaded", () => {
    renderTaxPrep();

    expect(screen.getByRole("button", { name: "Export this period as CSV" })).toBeDisabled();
  });

  it("says a business with no periods has nothing to prepare", async () => {
    renderTaxPrep({
      periods: [],
      summary: {
        period: null,
        period_selected_by: "none",
        message: "This business has no tax periods yet."
      }
    });

    expect(await screen.findByText("No tax periods yet")).toBeInTheDocument();
    expect(screen.getByText(/This business has no tax periods yet./)).toBeInTheDocument();
    expect(screen.getByLabelText("Period")).toBeDisabled();
  });

  it("surfaces the server's message when the period cannot be read", async () => {
    const get = vi.fn().mockImplementation((path: string) => {
      if (path.includes("/tax-periods")) return Promise.resolve({ data: PERIODS });
      return Promise.reject(new Error("The requested tax period is not available."));
    });
    renderTaxPrep({}, { get } as Partial<TaxPrepClient>);

    expect(
      await screen.findByText("The requested tax period is not available.")
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Retry loading Tax Prep/i })).toBeInTheDocument();
  });

  it("shows a loading state before anything has arrived", () => {
    renderTaxPrep();

    expect(screen.getByText("Loading Tax Prep…")).toBeInTheDocument();
  });
});
