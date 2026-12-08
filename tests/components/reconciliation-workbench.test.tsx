import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  ReconciliationWorkbench,
  type ReconciliationSummary,
  type ReconciliationWorkbenchProps,
  type WorkbenchBankLine,
  type WorkbenchBookLine,
  type WorkbenchMatch
} from "@/components/accounting/ReconciliationWorkbench";

const BANK_LINE_ID = "70000000-0000-0000-0000-000000000001";
const BOOK_LINE_ID = "70000000-0000-0000-0000-000000000002";
const MATCH_ID = "70000000-0000-0000-0000-000000000003";

function reconciliation(overrides: Partial<ReconciliationSummary> = {}): ReconciliationSummary {
  return {
    id: "70000000-0000-0000-0000-000000000000",
    reconciliation_number: "REC-2026-03",
    status: "draft",
    statement_starts_on: "2026-03-01",
    statement_ends_on: "2026-03-31",
    statement_opening_balance: "12000.00",
    statement_closing_balance: "18250.00",
    cleared_balance: "17000.00",
    difference: "-1250.00",
    can_close: false,
    ...overrides
  };
}

const bankLine: WorkbenchBankLine = {
  id: BANK_LINE_ID,
  transaction_date: "2026-03-14",
  description: "Coffee supplier ACH",
  amount: "-1250.00"
};

const bookLine: WorkbenchBookLine = {
  id: BOOK_LINE_ID,
  entry_number: "JE-00841",
  entry_date: "2026-03-14",
  description: "Beans, March",
  debit: "0.00",
  credit: "1250.00"
};

const matchedItem: WorkbenchMatch = {
  id: MATCH_ID,
  amount: "-940.00",
  bank_transaction: {
    id: "70000000-0000-0000-0000-000000000011",
    transaction_date: "2026-03-02",
    description: "Landlord rent",
    amount: "-940.00"
  },
  journal_line: {
    id: "70000000-0000-0000-0000-000000000012",
    entry_number: "JE-00802",
    entry_date: "2026-03-02",
    description: "March rent",
    debit: "0.00",
    credit: "940.00"
  }
};

function renderWorkbench(overrides: Partial<ReconciliationWorkbenchProps> = {}) {
  const handlers = {
    onAutoMatch: vi.fn(),
    onMatch: vi.fn(),
    onUnmatch: vi.fn(),
    onClose: vi.fn(),
    onReopen: vi.fn()
  };
  const props: ReconciliationWorkbenchProps = {
    reconciliation: reconciliation(),
    matched: [matchedItem],
    unmatchedBankLines: [bankLine],
    unmatchedBookLines: [bookLine],
    ...handlers,
    ...overrides
  };
  const view = render(<ReconciliationWorkbench {...props} />);
  return { ...handlers, view, props };
}

describe("ReconciliationWorkbench", () => {
  it("makes the difference the loudest thing on the screen", () => {
    renderWorkbench();

    const hero = within(screen.getByRole("group", { name: "Difference" })).getByText("(1,250.00)");
    expect(hero.className).toContain("text-[44px]");
    expect(hero.className).toContain("font-bold");
    expect(screen.getByText(/This is not zero/i)).toBeInTheDocument();
  });

  it("says so when the difference has reached zero", () => {
    renderWorkbench({
      reconciliation: reconciliation({ difference: "0.00", can_close: true }),
      unmatchedBankLines: [],
      unmatchedBookLines: []
    });

    expect(screen.getByText("0.00")).toBeInTheDocument();
    expect(screen.getByText(/The difference is zero/i)).toBeInTheDocument();
  });

  it("enables Match only once one line from each column is selected", () => {
    const { onMatch } = renderWorkbench();

    const match = screen.getByRole("button", { name: /Match selected/i });
    expect(match).toBeDisabled();

    fireEvent.click(screen.getByRole("radio", { name: /Coffee supplier ACH/ }));
    expect(match).toBeDisabled();

    fireEvent.click(screen.getByRole("radio", { name: /Beans, March/ }));
    expect(match).toBeEnabled();

    fireEvent.click(match);
    expect(onMatch).toHaveBeenCalledWith(BANK_LINE_ID, BOOK_LINE_ID);
    expect(onMatch).toHaveBeenCalledTimes(1);
  });

  it("marks the selected lines so the pairing is visible before it is committed", () => {
    renderWorkbench();

    const bank = screen.getByRole("radio", { name: /Coffee supplier ACH/ });
    expect(bank).toHaveAttribute("aria-checked", "false");

    fireEvent.click(bank);
    expect(bank).toHaveAttribute("aria-checked", "true");

    // Clicking the same line again lets go of it rather than trapping it.
    fireEvent.click(bank);
    expect(bank).toHaveAttribute("aria-checked", "false");
  });

  it("unmatches the pair the button belongs to", () => {
    const { onUnmatch } = renderWorkbench();

    fireEvent.click(screen.getByRole("button", { name: "Unmatch Landlord rent" }));

    expect(onUnmatch).toHaveBeenCalledWith(MATCH_ID);
    expect(screen.getByText(/A wrong pair is not permanent/i)).toBeInTheDocument();
  });

  it("refuses to close over an unexplained difference and says why", () => {
    const { onClose } = renderWorkbench();

    const close = screen.getByRole("button", { name: /Close reconciliation/i });
    expect(close).toBeDisabled();
    expect(
      screen.getByText(/A difference of \(1,250\.00\) is still unexplained/i)
    ).toBeInTheDocument();

    fireEvent.click(close);
    expect(onClose).not.toHaveBeenCalled();
  });

  it("names the unmatched lines as the blocker when the difference is already zero", () => {
    renderWorkbench({
      reconciliation: reconciliation({ difference: "0.00", can_close: false })
    });

    expect(screen.getByRole("button", { name: /Close reconciliation/i })).toBeDisabled();
    expect(screen.getByText(/1 statement line and 1 book line is still unmatched/i)).toBeInTheDocument();
  });

  it("closes when the backend says it can", () => {
    const { onClose } = renderWorkbench({
      reconciliation: reconciliation({ difference: "0.00", can_close: true }),
      unmatchedBankLines: [],
      unmatchedBookLines: []
    });

    const close = screen.getByRole("button", { name: /Close reconciliation/i });
    expect(close).toBeEnabled();
    expect(screen.getByText(/Everything ties out/i)).toBeInTheDocument();

    fireEvent.click(close);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("shows a reconciled period as closed, offers Reopen, and stops matching", () => {
    const { onReopen } = renderWorkbench({
      reconciliation: reconciliation({ status: "reconciled", difference: "0.00", can_close: false }),
      unmatchedBankLines: [bankLine],
      unmatchedBookLines: [bookLine]
    });

    expect(screen.getByText("Closed")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Close reconciliation/i })).not.toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Coffee supplier ACH/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Match selected/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Auto-match/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Unmatch Landlord rent" })).toBeDisabled();

    // Reopening is a normal correction, not a hazard, so it is stated plainly.
    const reopen = screen.getByRole("button", { name: /Reopen/i });
    expect(reopen).toBeEnabled();
    expect(screen.getByText(/that is a normal thing to need/i)).toBeInTheDocument();

    fireEvent.click(reopen);
    expect(onReopen).toHaveBeenCalledTimes(1);
  });

  it("auto-matches over a seven day window by default and leaves ambiguity to a person", () => {
    const { onAutoMatch } = renderWorkbench();

    expect(screen.getByLabelText(/Auto-match date window/i)).toHaveValue("7");
    expect(screen.getByText(/ambiguous is deliberately left for a person/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Auto-match/i }));
    expect(onAutoMatch).toHaveBeenCalledWith(7);
  });

  it("reports what auto-match did once the lists come back", () => {
    const { view, props, onAutoMatch } = renderWorkbench({ matched: [] });

    fireEvent.change(screen.getByLabelText(/Auto-match date window/i), { target: { value: "14" } });
    fireEvent.click(screen.getByRole("button", { name: /Auto-match/i }));
    expect(onAutoMatch).toHaveBeenCalledWith(14);

    view.rerender(<ReconciliationWorkbench {...props} matched={[matchedItem]} />);
    expect(screen.getByText(/Auto-match paired 1 item within 14 days/i)).toBeInTheDocument();

    view.rerender(<ReconciliationWorkbench {...props} matched={[]} />);
    expect(screen.getByText(/found nothing it could pair on its own/i)).toBeInTheDocument();
  });

  it("renders negative amounts in parentheses everywhere they appear", () => {
    renderWorkbench();

    const statement = screen.getByRole("radio", { name: /Coffee supplier ACH/ });
    expect(within(statement).getByText("(1,250.00)")).toBeInTheDocument();
    expect(screen.getAllByText("(940.00)").length).toBeGreaterThan(0);
    expect(screen.queryByText("-1250.00")).not.toBeInTheDocument();
  });

  it("formats statement dates in UTC so a period does not slide a day", () => {
    renderWorkbench();

    expect(screen.getByText(/Mar 1, 2026 – Mar 31, 2026/)).toBeInTheDocument();
  });

  it("stops every control while a request is in flight", () => {
    renderWorkbench({
      reconciliation: reconciliation({ difference: "0.00", can_close: true }),
      busy: true
    });

    expect(screen.getByRole("button", { name: /Close reconciliation/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Auto-match/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Match selected/i })).toBeDisabled();
  });
});

describe("ReconciliationWorkbench exclusions and balances", () => {
  it("excludes the selected statement line only once a reason is given", () => {
    const onExclude = vi.fn();
    renderWorkbench({ onExclude });

    expect(screen.queryByRole("button", { name: /Exclude line/i })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("radio", { name: /Coffee supplier ACH/ }));

    const exclude = screen.getByRole("button", { name: /Exclude line/i });
    expect(exclude).toBeDisabled();
    fireEvent.change(screen.getByPlaceholderText(/imported twice/i), {
      target: { value: "  Imported twice  " }
    });
    fireEvent.click(exclude);

    expect(onExclude).toHaveBeenCalledWith(BANK_LINE_ID, "Imported twice");
  });

  it("lists excluded lines with their reason and restores the one clicked", () => {
    const onRestore = vi.fn();
    renderWorkbench({
      onRestore,
      excludedBankLines: [
        {
          id: "70000000-0000-0000-0000-000000000021",
          transaction_date: "2026-03-20",
          description: "Duplicate fee",
          amount: "-18.00",
          excluded_reason: "Imported twice"
        }
      ]
    });

    const panel = screen.getByRole("region", { name: "Excluded statement lines" });
    expect(within(panel).getByText(/Imported twice/)).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole("button", { name: "Restore Duplicate fee" }));
    expect(onRestore).toHaveBeenCalledWith("70000000-0000-0000-0000-000000000021");
  });

  it("sends only the balance that changed, with the reason", () => {
    const onUpdateBalances = vi.fn();
    renderWorkbench({ onUpdateBalances });

    fireEvent.click(screen.getByRole("button", { name: /Correct balances/i }));
    fireEvent.change(screen.getByLabelText("Closing balance"), { target: { value: "80.94" } });
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Wrong export" } });
    fireEvent.click(screen.getByRole("button", { name: /Save balances/i }));

    expect(onUpdateBalances).toHaveBeenCalledWith({
      statementClosingBalance: "80.94",
      reason: "Wrong export"
    });
  });

  it("will not save a balance that is not a number", () => {
    const onUpdateBalances = vi.fn();
    renderWorkbench({ onUpdateBalances });

    fireEvent.click(screen.getByRole("button", { name: /Correct balances/i }));
    fireEvent.change(screen.getByLabelText("Closing balance"), { target: { value: "80,94" } });
    expect(screen.getByRole("button", { name: /Save balances/i })).toBeDisabled();
  });

  it("offers no balance correction once the reconciliation is closed", () => {
    renderWorkbench({
      onUpdateBalances: vi.fn(),
      reconciliation: reconciliation({ status: "reconciled", difference: "0.00" })
    });
    expect(screen.queryByRole("button", { name: /Correct balances/i })).not.toBeInTheDocument();
  });
});
