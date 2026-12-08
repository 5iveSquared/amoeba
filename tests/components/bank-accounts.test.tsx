import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
  BankAccounts,
  type BankAccount,
  type BankLedgerAccountOption
} from "@/components/accounting/BankAccounts";

const CHECKING_ID = "60000000-0000-0000-0000-000000000001";
const SAVINGS_ID = "60000000-0000-0000-0000-000000000002";
const CASH_LEDGER_ID = "70000000-0000-0000-0000-000000000001";
const SAVINGS_LEDGER_ID = "70000000-0000-0000-0000-000000000002";

function account(overrides: Partial<BankAccount> = {}): BankAccount {
  return {
    id: CHECKING_ID,
    account_name: "Operating checking",
    bank_name: "First National",
    masked_account_number: "••••4471",
    currency: "USD",
    status: "active",
    ledger_account_id: CASH_LEDGER_ID,
    ledger_account_code: "1010",
    ledger_account_name: "Cash — Operating",
    transaction_count: 1240,
    created_at: "2026-03-01T12:00:00Z",
    ...overrides
  };
}

const LEDGER_ACCOUNTS: BankLedgerAccountOption[] = [
  { id: CASH_LEDGER_ID, account_code: "1010", name: "Cash — Operating", account_type: "asset" },
  { id: SAVINGS_LEDGER_ID, account_code: "1020", name: "Cash — Savings", account_type: "asset" }
];

function renderAccounts(
  accounts: BankAccount[],
  options: { busyId?: string | null; createError?: string } = {}
) {
  const onCreate = vi.fn();
  const onArchive = vi.fn();
  render(
    <BankAccounts
      accounts={accounts}
      ledgerAccounts={LEDGER_ACCOUNTS}
      onCreate={onCreate}
      onArchive={onArchive}
      busyId={options.busyId ?? null}
      createError={options.createError}
    />
  );
  return { onCreate, onArchive };
}

describe("BankAccounts", () => {
  it("shows the ledger account pairing by code and name on the row", () => {
    renderAccounts([account()]);

    const row = screen.getByText("Operating checking").closest("tr") as HTMLElement;
    expect(within(row).getByText("1010")).toBeInTheDocument();
    expect(within(row).getByText("Cash — Operating")).toBeInTheDocument();
  });

  it("flags a bank account with no ledger pairing as unreconcilable", () => {
    renderAccounts([
      account({ ledger_account_id: null, ledger_account_code: null, ledger_account_name: null })
    ]);

    expect(screen.getByText(/Not paired/i)).toBeInTheDocument();
  });

  it("distinguishes an account with no imported statement from one with rows", () => {
    renderAccounts([
      account(),
      account({ id: SAVINGS_ID, account_name: "Savings", transaction_count: 0 })
    ]);

    const empty = screen.getByText("Savings").closest("tr") as HTMLElement;
    expect(within(empty).getByText("No statement imported yet")).toBeInTheDocument();

    const stocked = screen.getByText("Operating checking").closest("tr") as HTMLElement;
    expect(within(stocked).getByText("1,240")).toBeInTheDocument();
    expect(within(stocked).queryByText("No statement imported yet")).not.toBeInTheDocument();
  });

  it("archives the account its button belongs to", () => {
    const { onArchive } = renderAccounts([
      account(),
      account({ id: SAVINGS_ID, account_name: "Savings" })
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Archive Savings" }));

    expect(onArchive).toHaveBeenCalledWith(SAVINGS_ID);
    expect(onArchive).toHaveBeenCalledTimes(1);
  });

  it("frames archiving as what frees the ledger account for a correct pairing", () => {
    renderAccounts([account()]);

    expect(screen.getByText(/releases the ledger account/i)).toBeInTheDocument();
  });

  it("disables only the account whose archive is in flight", () => {
    renderAccounts([account(), account({ id: SAVINGS_ID, account_name: "Savings" })], {
      busyId: CHECKING_ID
    });

    expect(screen.getByRole("button", { name: "Archive Operating checking" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Archive Savings" })).toBeEnabled();
    expect(screen.getByText("Archiving…")).toBeInTheDocument();
  });

  it("offers no archive for an already archived account", () => {
    renderAccounts([account({ status: "archived" })]);

    expect(screen.queryByRole("button", { name: /^Archive / })).not.toBeInTheDocument();
    expect(screen.getByText(/its ledger account is free again/i)).toBeInTheDocument();
  });

  it("renders ledger-account-already-mapped inline in the create form", () => {
    renderAccounts([account()], { createError: "ledger-account-already-mapped" });

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(/already paired with that ledger account/i);
    // Inside the form, next to the select it is about — not floated away.
    expect(alert.closest("form")).not.toBeNull();
    expect(
      within(alert.closest("form") as HTMLElement).getByLabelText(/Ledger account this reconciles against/i)
    ).toBeInTheDocument();
  });

  it("renders ledger-account-not-cash inline and marks the select invalid", () => {
    renderAccounts([account()], { createError: "ledger-account-not-cash" });

    expect(screen.getByRole("alert")).toHaveTextContent(/not a cash account/i);
    expect(screen.getByLabelText(/Ledger account this reconciles against/i)).toHaveAttribute(
      "aria-invalid",
      "true"
    );
  });

  it("passes an unrecognised server error through verbatim", () => {
    renderAccounts([account()], { createError: "workspace-not-found" });

    expect(screen.getByRole("alert")).toHaveTextContent("workspace-not-found");
  });

  it("creates a bank account with the ledger account chosen in the form", () => {
    const { onCreate } = renderAccounts([account()]);

    fireEvent.change(screen.getByLabelText(/Account name/i), { target: { value: "Payroll checking" } });
    fireEvent.change(screen.getByLabelText("Bank"), { target: { value: "Second National" } });
    fireEvent.change(screen.getByLabelText(/Last digits/i), { target: { value: "9902" } });
    fireEvent.change(screen.getByLabelText(/Ledger account this reconciles against/i), {
      target: { value: SAVINGS_LEDGER_ID }
    });
    fireEvent.click(screen.getByRole("button", { name: "Add bank account" }));

    expect(onCreate).toHaveBeenCalledWith({
      account_name: "Payroll checking",
      bank_name: "Second National",
      masked_account_number: "9902",
      currency: "USD",
      ledger_account_id: SAVINGS_LEDGER_ID
    });
  });

  it("will not submit without a ledger account, because the pairing is the point", () => {
    const { onCreate } = renderAccounts([]);

    fireEvent.change(screen.getByLabelText(/Account name/i), { target: { value: "Payroll checking" } });

    expect(screen.getByRole("button", { name: "Add bank account" })).toBeDisabled();
    expect(onCreate).not.toHaveBeenCalled();
  });

  it("says why the pairing matters before it is chosen", () => {
    renderAccounts([]);

    expect(screen.getByText(/reconciled against this account’s balance/i)).toBeInTheDocument();
  });

  it("points at the create form when there are no bank accounts", () => {
    renderAccounts([]);

    expect(screen.getByText("No bank accounts yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add bank account" })).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});
