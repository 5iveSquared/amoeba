import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { StatementExtractionReview } from "@/components/accounting/StatementExtraction";
import type { StatementExtraction } from "@/lib/banking";

/**
 * A model read these rows off a PDF, so the screen's job is not to display them
 * — it is to tell the person whether the reading can be trusted, and to stop a
 * reading that provably lost something from sliding into the books unnoticed.
 */
function extraction(overrides: Partial<StatementExtraction> = {}): StatementExtraction {
  return {
    rows: [
      { transaction_date: "2026-03-02", amount: "-320.00", description: "ACME SUPPLIES, INC" },
      { transaction_date: "2026-03-05", amount: "1500.00", description: "Client deposit" }
    ],
    rejected: [],
    opening_balance: "1000.00",
    closing_balance: "2180.00",
    rows_total: "1180.00",
    control_total_difference: "0",
    balances: true,
    period_start: "2026-03-01",
    period_end: "2026-03-31",
    model: "claude-opus-5",
    ...overrides
  };
}

function renderReview(overrides: Partial<StatementExtraction> = {}, importing = false) {
  const onImport = vi.fn();
  const onDiscard = vi.fn();
  render(
    <StatementExtractionReview
      accountName="Operating checking"
      extraction={extraction(overrides)}
      importing={importing}
      onImport={onImport}
      onDiscard={onDiscard}
    />
  );
  return { onImport, onDiscard };
}

describe("StatementExtractionReview", () => {
  it("says plainly that nothing has been imported yet", () => {
    renderReview();
    expect(screen.getByText(/nothing imported yet/i)).toBeInTheDocument();
  });

  it("confirms a reading that ties to the statement's own closing balance", () => {
    renderReview();
    expect(screen.getByText(/account for every dollar the statement moved/i)).toBeInTheDocument();
  });

  it("imports a balancing reading without further ceremony", () => {
    const { onImport } = renderReview();
    fireEvent.click(screen.getByRole("button", { name: /import 2 into Operating checking/i }));
    expect(onImport).toHaveBeenCalledTimes(1);
  });

  it("names the difference when the rows do not add up", () => {
    renderReview({
      rows_total: "1180.00",
      closing_balance: "2269.50",
      control_total_difference: "89.50",
      balances: false
    });
    expect(screen.getByText(/do not add up to what the statement says/i)).toBeInTheDocument();
    expect(screen.getByText(/89.50/)).toBeInTheDocument();
  });

  it("will not import a reading that lost something until someone says they looked", () => {
    const { onImport } = renderReview({
      control_total_difference: "-89.50",
      balances: false
    });

    const button = screen.getByRole("button", { name: /import 2 into Operating checking/i });
    expect(button).toBeDisabled();

    fireEvent.click(screen.getByRole("checkbox"));
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(onImport).toHaveBeenCalledTimes(1);
  });

  it("does not let an unchecked statement read as a verified one", () => {
    // No opening or closing balance means there was no total to test against.
    // Presenting that as success is the failure this guards.
    renderReview({
      opening_balance: undefined,
      closing_balance: undefined,
      control_total_difference: undefined,
      balances: false
    });

    expect(screen.getByText(/Nothing here has been checked/i)).toBeInTheDocument();
    expect(screen.queryByText(/account for every dollar/i)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /import 2 into/i })).toBeDisabled();
  });

  it("shows the lines it could not read rather than dropping them", () => {
    renderReview({
      rejected: [{ reason: "unreadable date", raw: { transaction_date: "last Tuesday", amount: "-12.00" } }]
    });
    expect(screen.getByText(/1 line was unreadable/i)).toBeInTheDocument();
    expect(screen.getByText(/last Tuesday/)).toBeInTheDocument();
  });

  it("asks the person to confirm the statement is for this account", () => {
    renderReview({ account_hint: "****5263" });
    expect(screen.getByText("****5263")).toBeInTheDocument();
  });

  it("records which model did the reading", () => {
    renderReview();
    expect(screen.getByText(/Read by claude-opus-5/i)).toBeInTheDocument();
  });

  it("offers a way out that is not importing", () => {
    const { onDiscard } = renderReview();
    fireEvent.click(screen.getByRole("button", { name: /discard and start over/i }));
    expect(onDiscard).toHaveBeenCalledTimes(1);
  });

  it("does not offer to import a PDF nothing could be read from", () => {
    renderReview({ rows: [], rows_total: "0", control_total_difference: "1000.00", balances: false });
    expect(screen.getByText(/No transaction could be read/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /import 0 into/i })).toBeDisabled();
  });
});
