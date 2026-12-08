import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  ReconciliationStatus,
  type ReconciliationStatusRow
} from "@/components/accounting/ReconciliationStatus";

const CHECKING_ID = "60000000-0000-0000-0000-000000000001";
const SAVINGS_ID = "60000000-0000-0000-0000-000000000002";
const PETTY_ID = "60000000-0000-0000-0000-000000000003";

function row(overrides: Partial<ReconciliationStatusRow> = {}): ReconciliationStatusRow {
  return {
    bank_account_id: CHECKING_ID,
    account_name: "Operating Checking",
    currency: "USD",
    ledger_account_code: "1010",
    ledger_account_name: "Cash at bank",
    book_lines: 40,
    matched_book_lines: 40,
    unmatched_book_lines: 0,
    ledger_balance: "18250.00",
    statement_lines: 40,
    statement_total: "18250.00",
    difference: "0.00",
    has_statement_data: true,
    ties: true,
    ...overrides
  };
}

/** A row that has a statement and does not agree with it. */
function differing(overrides: Partial<ReconciliationStatusRow> = {}): ReconciliationStatusRow {
  return row({
    bank_account_id: SAVINGS_ID,
    account_name: "Reserve Savings",
    book_lines: 30,
    matched_book_lines: 18,
    unmatched_book_lines: 12,
    ledger_balance: "17000.00",
    statement_lines: 26,
    statement_total: "18250.00",
    difference: "-1250.00",
    has_statement_data: true,
    ties: false,
    ...overrides
  });
}

/** A row nobody has ever imported a statement for. */
function unchecked(overrides: Partial<ReconciliationStatusRow> = {}): ReconciliationStatusRow {
  return row({
    bank_account_id: PETTY_ID,
    account_name: "Petty Cash",
    ledger_account_code: "1000",
    ledger_account_name: "Cash on hand",
    book_lines: 9,
    matched_book_lines: 0,
    unmatched_book_lines: 9,
    ledger_balance: "412.00",
    statement_lines: 0,
    statement_total: "0.00",
    difference: "412.00",
    has_statement_data: false,
    ties: false,
    ...overrides
  });
}

function renderStatus(rows: ReconciliationStatusRow[]) {
  const onOpenAccount = vi.fn();
  render(<ReconciliationStatus rows={rows} onOpenAccount={onOpenAccount} />);
  return { onOpenAccount };
}

function rowFor(accountName: string): HTMLElement {
  const cell = screen.getByText(accountName).closest("tr");
  if (!cell) throw new Error(`no row for ${accountName}`);
  return cell;
}

describe("ReconciliationStatus", () => {
  it("says plainly that an account which ties has nothing left to explain", () => {
    renderStatus([row()]);
    const checking = rowFor("Operating Checking");

    expect(within(checking).getByText("Reconciled")).toBeInTheDocument();
    expect(within(checking).getByText(/ledger and the statement agree/i)).toBeInTheDocument();
    expect(within(checking).getByText("0.00")).toBeInTheDocument();
  });

  it("puts a non-zero difference on the row as the largest figure", () => {
    renderStatus([differing()]);
    const savings = rowFor("Reserve Savings");

    const difference = within(savings).getByText("(1,250.00)");
    expect(difference).toBeInTheDocument();
    // The number somebody has to explain is the most legible thing on the row.
    expect(difference.className).toContain("text-xl");
    expect(difference.className).toContain("font-bold");
    expect(within(savings).getByText("Difference to explain")).toBeInTheDocument();
  });

  it("shows the unmatched book lines as the worklist behind a difference", () => {
    renderStatus([differing()]);
    const savings = rowFor("Reserve Savings");

    expect(within(savings).getByText(/12 book lines have no statement line/i)).toBeInTheDocument();
    expect(within(savings).getByText(/until the difference reaches zero/i)).toBeInTheDocument();
  });

  it("does not read as reconciled when no statement was ever imported", () => {
    renderStatus([unchecked()]);
    const petty = rowFor("Petty Cash");

    // The whole point: an account nobody checked must never claim it agrees.
    expect(within(petty).queryByText(/reconciled/i)).not.toBeInTheDocument();
    expect(within(petty).getByText("Never checked")).toBeInTheDocument();
    expect(within(petty).getByText("Unknown")).toBeInTheDocument();
    expect(within(petty).getByText(/No statement has ever been imported/i)).toBeInTheDocument();
  });

  it("withholds a difference figure for an account with no statement", () => {
    renderStatus([unchecked()]);
    const petty = rowFor("Petty Cash");

    // The backend's `difference` here is the ledger balance against nothing.
    // Printing it would invent a result, so it is not printed at all.
    expect(within(petty).queryByText("(412.00)")).not.toBeInTheDocument();
    expect(within(petty).getByText("No statement imported")).toBeInTheDocument();
    expect(within(petty).getByText("—")).toBeInTheDocument();
  });

  it("offers importing a statement as the next step for an unchecked account", () => {
    const { onOpenAccount } = renderStatus([unchecked()]);

    expect(screen.getByText("Import a statement")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Open Petty Cash" }));

    expect(onOpenAccount).toHaveBeenCalledWith(PETTY_ID);
    expect(onOpenAccount).toHaveBeenCalledTimes(1);
  });

  it("opens the account the button belongs to", () => {
    const { onOpenAccount } = renderStatus([row(), differing(), unchecked()]);

    fireEvent.click(screen.getByRole("button", { name: "Open Reserve Savings" }));

    expect(onOpenAccount).toHaveBeenCalledWith(SAVINGS_ID);
  });

  it("renders a negative balance in parentheses rather than with a minus sign", () => {
    renderStatus([differing({ ledger_balance: "-4300.5", difference: "-1250.00" })]);
    const savings = rowFor("Reserve Savings");

    expect(within(savings).getByText("(4,300.50)")).toBeInTheDocument();
    expect(within(savings).queryByText("-4300.5")).not.toBeInTheDocument();
  });

  it("counts the three states separately in the summary", () => {
    renderStatus([row(), differing(), unchecked()]);

    const summary = within(screen.getByRole("group", { name: /Standing across all accounts/i }));
    expect(summary.getByText(/reconciled$/i)).toBeInTheDocument();
    expect(summary.getByText(/with a difference to explain/i)).toBeInTheDocument();
    expect(summary.getByText(/never checked/i)).toBeInTheDocument();
  });

  it("says there is nothing to report when no bank accounts exist", () => {
    renderStatus([]);

    expect(screen.getByText("No bank accounts yet")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
