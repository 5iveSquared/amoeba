import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import GeneralLedger from "@/components/accounting/GeneralLedger";
import JournalBrowser from "@/components/accounting/JournalBrowser";
import type { GeneralLedgerReport, JournalEntryDetail, JournalEntrySummary } from "@/lib/journals";

const ENTRY: JournalEntrySummary = {
  id: "entry-1",
  entry_number: "JE-000001",
  entry_date: "2026-01-10",
  status: "posted",
  description: "Invoice INV-1",
  currency: "USD",
  source_type: "invoice",
  journal_code: "SAL",
  journal_name: "Sales",
  total_debit: "1500.00",
  total_credit: "1500.00",
  line_count: 2,
  created_at: "2026-01-10T00:00:00Z"
};

const DETAIL: JournalEntryDetail = {
  ...ENTRY,
  lines: [
    {
      id: "line-1",
      line_number: 1,
      description: "Receivable",
      debit: "1500.00",
      credit: "0",
      account_code: "1100",
      account_name: "Accounts Receivable"
    },
    {
      id: "line-2",
      line_number: 2,
      description: "Revenue",
      debit: "0",
      credit: "1500.00",
      account_code: "4000",
      account_name: "Sales Revenue"
    }
  ]
};

function renderJournal(overrides: Partial<React.ComponentProps<typeof JournalBrowser>> = {}) {
  const onToggleEntry = vi.fn();
  const onFilterChange = vi.fn();
  render(
    <JournalBrowser
      entries={[ENTRY]}
      openEntries={{}}
      onToggleEntry={onToggleEntry}
      onFilterChange={onFilterChange}
      filters={{}}
      {...overrides}
    />
  );
  return { onToggleEntry, onFilterChange };
}

describe("JournalBrowser", () => {
  it("lists an entry with what it is and what it was worth", () => {
    renderJournal();
    expect(screen.getByText("JE-000001")).toBeInTheDocument();
    expect(screen.getByText("Invoice INV-1")).toBeInTheDocument();
    expect(screen.getByText("1,500.00")).toBeInTheDocument();
  });

  it("names the source in words rather than a slug", () => {
    renderJournal();
    expect(screen.getByText("Invoice")).toBeInTheDocument();
    expect(screen.queryByText("invoice")).not.toBeInTheDocument();
  });

  it("flags an entry whose sides disagree", () => {
    // The journal is where somebody would notice a broken posting, so an
    // unbalanced entry must not look like an ordinary row.
    renderJournal({
      entries: [{ ...ENTRY, total_credit: "1400.00" }]
    });
    expect(screen.getByText("Does not balance")).toBeInTheDocument();
  });

  it("does not flag a balanced entry", () => {
    renderJournal();
    expect(screen.queryByText("Does not balance")).not.toBeInTheDocument();
    expect(screen.getByText("2 lines")).toBeInTheDocument();
  });

  it("asks for an entry's lines when it is opened", () => {
    const { onToggleEntry } = renderJournal();
    fireEvent.click(screen.getByRole("button", { name: /JE-000001/ }));
    expect(onToggleEntry).toHaveBeenCalledWith("entry-1");
  });

  it("shows the lines and the accounts they hit once open", () => {
    renderJournal({ openEntries: { "entry-1": DETAIL } });
    expect(screen.getByText("Accounts Receivable")).toBeInTheDocument();
    expect(screen.getByText("Sales Revenue")).toBeInTheDocument();
    expect(screen.getByText("1100")).toBeInTheDocument();
  });

  it("leaves the unused side of a line blank rather than showing zero", () => {
    // A 0.00 in the credit column reads as a credit that happened.
    renderJournal({ openEntries: { "entry-1": DETAIL } });
    const table = screen.getByRole("table");
    expect(within(table).getAllByText("—").length).toBeGreaterThan(0);
  });

  it("reports an empty range without sounding like a failure", () => {
    renderJournal({ entries: [] });
    expect(screen.getByText("No entries here")).toBeInTheDocument();
  });

  it("passes a date filter up", () => {
    const { onFilterChange } = renderJournal();
    fireEvent.click(screen.getByRole("button", { name: /Filters/ }));
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-02-01" } });
    expect(onFilterChange).toHaveBeenCalledWith({ dateFrom: "2026-02-01" });
  });
});

// ---------------------------------------------------------------------------

const REPORT: GeneralLedgerReport = {
  account_id: "acct-1",
  account_code: "1000",
  account_name: "Cash",
  account_type: "asset_cash",
  normal_balance: "debit",
  opening_balance: "380.00",
  closing_balance: "680.00",
  total_debit: "800.00",
  total_credit: "500.00",
  date_from: "2026-02-01",
  lines: [
    {
      id: "gl-1",
      journal_entry_id: "entry-3",
      entry_number: "JE-000003",
      entry_date: "2026-02-05",
      entry_description: "Invoice INV-2",
      debit: "300.00",
      credit: "0",
      running_balance: "680.00"
    }
  ]
};

function renderLedger(overrides: Partial<React.ComponentProps<typeof GeneralLedger>> = {}) {
  const onSelectAccount = vi.fn();
  const onRangeChange = vi.fn();
  render(
    <GeneralLedger
      accounts={[{ id: "acct-1", account_code: "1000", name: "Cash" }]}
      selectedAccountId="acct-1"
      onSelectAccount={onSelectAccount}
      report={REPORT}
      range={{}}
      onRangeChange={onRangeChange}
      {...overrides}
    />
  );
  return { onSelectAccount, onRangeChange };
}

describe("GeneralLedger", () => {
  it("asks for an account before reporting anything", () => {
    renderLedger({ selectedAccountId: null, report: null });
    expect(screen.getByText("Pick an account")).toBeInTheDocument();
  });

  it("shows the opening balance as a row of its own", () => {
    // A filtered ledger that starts at zero misstates every balance under it,
    // so the carried-in figure has to be visible, not a footnote.
    renderLedger();
    expect(screen.getByText(/Opening balance/)).toBeInTheDocument();
    expect(screen.getByText("380.00")).toBeInTheDocument();
  });

  it("runs a balance alongside each line", () => {
    renderLedger();
    const rows = screen.getAllByRole("row");
    const lineRow = rows.find((row) => within(row).queryByText("JE-000003"));
    expect(lineRow).toBeDefined();
    expect(within(lineRow!).getByText("680.00")).toBeInTheDocument();
  });

  it("says which way the account runs", () => {
    renderLedger();
    expect(screen.getByText("Debit-normal")).toBeInTheDocument();
  });

  it("renders a negative balance in parentheses", () => {
    // The convention an accountant reads, and it survives being skimmed.
    renderLedger({ report: { ...REPORT, closing_balance: "-125.50" } });
    expect(screen.getByText("(125.50)")).toBeInTheDocument();
  });

  it("says so plainly when an account had no activity", () => {
    renderLedger({ report: { ...REPORT, lines: [] } });
    expect(screen.getByText("No activity in this range.")).toBeInTheDocument();
  });

  it("passes an account choice up", () => {
    const { onSelectAccount } = renderLedger();
    fireEvent.change(screen.getByLabelText("Account"), { target: { value: "acct-1" } });
    expect(onSelectAccount).toHaveBeenCalledWith("acct-1");
  });
});
