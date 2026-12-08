import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { TaxPeriods, type TaxPeriod } from "@/components/accounting/TaxPeriods";

const MARCH_ID = "50000000-0000-0000-0000-000000000001";
const FEBRUARY_ID = "50000000-0000-0000-0000-000000000002";

function period(overrides: Partial<TaxPeriod> = {}): TaxPeriod {
  return {
    id: MARCH_ID,
    period_code: "2026-03",
    tax_year: 2026,
    starts_on: "2026-03-01",
    ends_on: "2026-03-31",
    status: "open",
    basis: "accrual",
    jurisdiction: null,
    locked_at: null,
    created_at: "2026-03-01T12:00:00Z",
    ...overrides
  };
}

function renderPeriods(periods: TaxPeriod[], busyPeriodId: string | null = null) {
  const onLock = vi.fn();
  const onUnlock = vi.fn();
  render(<TaxPeriods periods={periods} onLock={onLock} onUnlock={onUnlock} busyPeriodId={busyPeriodId} />);
  return { onLock, onUnlock };
}

describe("TaxPeriods", () => {
  it("locks the period the button belongs to", () => {
    const { onLock, onUnlock } = renderPeriods([
      period(),
      period({ id: FEBRUARY_ID, period_code: "2026-02", starts_on: "2026-02-01", ends_on: "2026-02-28" })
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Lock February 2026" }));

    expect(onLock).toHaveBeenCalledWith(FEBRUARY_ID);
    expect(onLock).toHaveBeenCalledTimes(1);
    expect(onUnlock).not.toHaveBeenCalled();
  });

  it("unlocks a locked period and never offers it a second lock", () => {
    const { onLock, onUnlock } = renderPeriods([period({ status: "locked", locked_at: "2026-04-02T12:00:00Z" })]);

    expect(screen.queryByRole("button", { name: "Lock March 2026" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Unlock March 2026" }));

    expect(onUnlock).toHaveBeenCalledWith(MARCH_ID);
    expect(onLock).not.toHaveBeenCalled();
  });

  it.each(["under_review", "frozen", "filed"])(
    "offers no lock or unlock for a %s period, which the backend would refuse",
    (status) => {
      renderPeriods([period({ status })]);

      expect(screen.queryByRole("button")).not.toBeInTheDocument();
      expect(screen.getByText("Tax Prep controls this")).toBeInTheDocument();
    }
  );

  it("explains that locking holds documents rather than rejecting them", () => {
    renderPeriods([period()]);

    expect(screen.getByText(/held for review/i)).toBeInTheDocument();
    expect(screen.getByText(/releases whatever piled up/i)).toBeInTheDocument();
  });

  it("names the period readably while keeping the exact dates on screen", () => {
    renderPeriods([period()]);

    expect(screen.getByText("March 2026")).toBeInTheDocument();
    expect(screen.getByText(/Mar 1 – Mar 31, 2026/)).toBeInTheDocument();
    expect(screen.getByText(/2026-03/)).toBeInTheDocument();
  });

  it("keeps the order the API returned rather than re-sorting", () => {
    renderPeriods([
      period(),
      period({ id: FEBRUARY_ID, period_code: "2026-02", starts_on: "2026-02-01", ends_on: "2026-02-28" })
    ]);

    const rows = screen.getAllByRole("listitem");
    expect(within(rows[0]).getByText("March 2026")).toBeInTheDocument();
    expect(within(rows[1]).getByText("February 2026")).toBeInTheDocument();
  });

  it("disables only the period whose toggle is in flight", () => {
    renderPeriods(
      [
        period(),
        period({ id: FEBRUARY_ID, period_code: "2026-02", starts_on: "2026-02-01", ends_on: "2026-02-28" })
      ],
      MARCH_ID
    );

    expect(screen.getByRole("button", { name: "Lock March 2026" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Lock February 2026" })).toBeEnabled();
    expect(screen.getByText("Locking…")).toBeInTheDocument();
  });

  it("says periods create themselves when there are none", () => {
    renderPeriods([]);

    expect(screen.getByText("No tax periods yet")).toBeInTheDocument();
    expect(screen.getByText(/Nothing to create here/i)).toBeInTheDocument();
  });
});
