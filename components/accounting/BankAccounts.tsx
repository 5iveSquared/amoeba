"use client";

import { type FormEvent, useId, useState } from "react";
import { AlertTriangle, Archive, Info, Landmark, Link2 } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Field, FieldGrid, Input, Select } from "@/components/ui/Form";
import { Panel } from "@/components/ui/Panel";
import { Pill } from "@/components/ui/Pill";
import { Table, Td, Th } from "@/components/ui/Table";

/**
 * A ledger account offered as the pairing for a bank account.
 *
 * `account_type` is carried through and shown in the option text rather than
 * being used to filter: the backend is the authority on what counts as cash
 * (it answers `ledger-account-not-cash`), and a select that silently hides the
 * account someone is looking for reads as a missing account, not a rule.
 */
export type BankLedgerAccountOption = {
  id: string;
  account_code: string;
  name: string;
  account_type: string;
};

export type BankAccount = {
  id: string;
  account_name: string;
  bank_name?: string | null;
  /** Whatever the bank shows, e.g. `••••4471`. Never the full number. */
  masked_account_number?: string | null;
  currency: string;
  /** `active` or `archived`; anything else renders read-only. */
  status: string;
  ledger_account_id?: string | null;
  ledger_account_code?: string | null;
  ledger_account_name?: string | null;
  /** Statement rows imported against this account. Zero is meaningful. */
  transaction_count: number;
  created_at: string;
};

export type BankAccountCreatePayload = {
  account_name: string;
  bank_name?: string;
  masked_account_number?: string;
  currency: string;
  /** The ledger account this bank account reconciles against. Required. */
  ledger_account_id: string;
};

export type BankAccountsProps = {
  /** Rendered in the order given — the API's order is the screen's order. */
  accounts: BankAccount[];
  /** Chart-of-accounts rows offered in the create form's pairing select. */
  ledgerAccounts: BankLedgerAccountOption[];
  onCreate: (payload: BankAccountCreatePayload) => void;
  onArchive: (bankAccountId: string) => void;
  /** Id of the bank account whose archive is in flight, if any. */
  busyId?: string | null;
  /** Server error from the last create attempt. Rendered inside the form. */
  createError?: string;
};

const STAMP = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });

function stamp(value: string): string | null {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : STAMP.format(date);
}

/** Thousands separators without going through `Number`. */
function count(value: number): string {
  return String(value).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/**
 * The two failures the create endpoint returns, said as a person would.
 *
 * Both are about the pairing, and both are fixable without support — so each
 * one names the fix rather than restating the code. Anything unrecognised is
 * passed through verbatim; a raw server string beats a wrong guess.
 */
const CREATE_ERRORS: Record<string, string> = {
  "ledger-account-already-mapped":
    "Another bank account is already paired with that ledger account. One ledger account backs exactly one bank account, or the balance stops meaning anything. Pick a different account, or archive the bank account that holds it.",
  "ledger-account-not-cash":
    "That ledger account is not a cash account. A bank account has to sit against a cash account, so that its ledger balance is the same kind of number a statement shows. Pick a cash account from the chart of accounts — the code usually starts 10."
};

export function describeCreateError(code: string): string {
  return CREATE_ERRORS[code] ?? code;
}

/**
 * The pairing, shown as a pairing.
 *
 * Code and name together, on the row, in the column that is second from the
 * left. A bank account mapped to the wrong ledger account reconciles against
 * the wrong balance for as long as it exists, and nobody catches that from a
 * screen where the mapping is a detail you open a drawer to see.
 */
function LedgerPairing({ account }: { account: BankAccount }) {
  if (!account.ledger_account_code && !account.ledger_account_name) {
    return (
      <span className="inline-flex items-center gap-1.5 text-amber text-xs">
        <AlertTriangle size={13} aria-hidden="true" />
        Not paired — this account cannot be reconciled
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-2 min-w-0">
      <Link2 size={13} aria-hidden="true" className="shrink-0 text-teal" />
      <span className="min-w-0">
        <span className="font-mono text-teal text-[13px] tabular-nums">{account.ledger_account_code}</span>{" "}
        <span className="text-text text-[13px]">{account.ledger_account_name}</span>
      </span>
    </span>
  );
}

/**
 * Zero is not the same shape of fact as 412.
 *
 * A count of zero means no statement has ever been imported — which is the
 * thing someone is usually trying to find out — so it is said in words rather
 * than left as a digit that reads like a rounding artefact.
 */
function StatementRows({ account }: { account: BankAccount }) {
  if (account.transaction_count === 0) {
    return <span className="text-muted text-xs">No statement imported yet</span>;
  }
  return (
    <span className="text-[13px]">
      <span className="tabular-nums">{count(account.transaction_count)}</span>{" "}
      <span className="text-muted text-xs">rows</span>
    </span>
  );
}

function AccountRow({
  account,
  busy,
  onArchive
}: {
  account: BankAccount;
  busy: boolean;
  onArchive: (bankAccountId: string) => void;
}) {
  const archived = account.status === "archived";
  const created = stamp(account.created_at);

  return (
    <tr>
      <Td>
        <span className="flex items-start gap-2.5 min-w-0">
          <span className="grid place-items-center w-7 h-7 shrink-0 rounded-[6px] bg-[#1a3040] text-teal">
            <Landmark size={14} aria-hidden="true" />
          </span>
          <span className="min-w-0">
            <strong className="block text-sm">{account.account_name}</strong>
            <span className="block mt-0.5 text-muted text-xs">
              {[account.bank_name, account.masked_account_number].filter(Boolean).join(" · ") || "No bank on file"}
            </span>
            {created ? <span className="block mt-0.5 text-faint text-[11px]">Added {created}</span> : null}
          </span>
        </span>
      </Td>
      <Td>
        <LedgerPairing account={account} />
      </Td>
      <Td>
        <Pill>{account.currency}</Pill>
      </Td>
      <Td className="text-right">
        <StatementRows account={account} />
      </Td>
      <Td className="text-right">
        {archived ? (
          <span className="text-faint text-xs">
            Archived — its ledger account is free again
          </span>
        ) : (
          <span className="inline-flex items-center gap-2">
            {busy ? (
              <span aria-live="polite" className="text-muted text-xs">
                Archiving…
              </span>
            ) : null}
            <Button
              variant="ghost"
              type="button"
              className="min-h-8 px-2.5 text-xs"
              aria-label={`Archive ${account.account_name}`}
              aria-busy={busy}
              disabled={busy}
              onClick={() => onArchive(account.id)}
            >
              <Archive size={13} aria-hidden="true" /> Archive
            </Button>
          </span>
        )}
      </Td>
    </tr>
  );
}

function CreateForm({
  ledgerAccounts,
  onCreate,
  createError
}: {
  ledgerAccounts: BankLedgerAccountOption[];
  onCreate: (payload: BankAccountCreatePayload) => void;
  createError?: string;
}) {
  const uid = useId();
  const nameId = `${uid}-name`;
  const bankId = `${uid}-bank`;
  const maskedId = `${uid}-masked`;
  const currencyId = `${uid}-currency`;
  const ledgerId = `${uid}-ledger`;

  const [accountName, setAccountName] = useState("");
  const [bankName, setBankName] = useState("");
  const [masked, setMasked] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [ledgerAccountId, setLedgerAccountId] = useState("");

  const ready = accountName.trim().length > 0 && ledgerAccountId.length > 0;
  // Both server errors are about the pairing, so the select carries the
  // invalid state as well as the message above it.
  const pairingFailed =
    createError === "ledger-account-already-mapped" || createError === "ledger-account-not-cash";

  // `Panel as="form"` types its handlers against HTMLElement; nothing here
  // reads `currentTarget`, so the wider element type costs nothing.
  function submit(event: FormEvent<HTMLElement>) {
    event.preventDefault();
    if (!ready) return;
    const payload: BankAccountCreatePayload = {
      account_name: accountName.trim(),
      currency: currency.trim() || "USD",
      ledger_account_id: ledgerAccountId
    };
    if (bankName.trim()) payload.bank_name = bankName.trim();
    if (masked.trim()) payload.masked_account_number = masked.trim();
    onCreate(payload);
  }

  return (
    <Panel as="form" onSubmit={submit} className="grid gap-3.5">
      <div>
        <h3 className="m-0 text-sm">Add a bank account</h3>
        <p className="m-0 mt-1 text-muted text-xs leading-normal">
          Two things: what the account is called, and which ledger account it stands for.
        </p>
      </div>

      {/* Inline, above the fields it is about — the pairing is chosen here, and
          a message that floats away as a toast takes the fix with it. */}
      {createError ? (
        <div
          role="alert"
          className="flex gap-2.5 p-3 rounded border border-red/[0.38] bg-red/[0.12]"
        >
          <AlertTriangle size={15} aria-hidden="true" className="shrink-0 mt-px text-red" />
          <p className="m-0 text-[#ffe9e8] text-xs leading-normal">{describeCreateError(createError)}</p>
        </div>
      ) : null}

      <FieldGrid>
        <Field htmlFor={nameId} label="Account name" required>
          <Input
            id={nameId}
            value={accountName}
            onChange={(event) => setAccountName(event.target.value)}
            placeholder="Operating checking"
          />
        </Field>
        <Field htmlFor={bankId} label="Bank">
          <Input
            id={bankId}
            value={bankName}
            onChange={(event) => setBankName(event.target.value)}
            placeholder="First National"
          />
        </Field>
        <Field htmlFor={maskedId} label="Last digits">
          <Input
            id={maskedId}
            value={masked}
            onChange={(event) => setMasked(event.target.value)}
            placeholder="••••4471"
          />
        </Field>
        <Field htmlFor={currencyId} label="Currency">
          <Input
            id={currencyId}
            value={currency}
            onChange={(event) => setCurrency(event.target.value.toUpperCase())}
            placeholder="USD"
          />
        </Field>

        <Field
          wide
          htmlFor={ledgerId}
          label="Ledger account this reconciles against"
          required
          error={pairingFailed ? "Pick a different ledger account." : undefined}
        >
          <Select
            id={ledgerId}
            value={ledgerAccountId}
            aria-invalid={pairingFailed}
            aria-describedby={`${ledgerId}-why`}
            onChange={(event) => setLedgerAccountId(event.target.value)}
          >
            <option value="">Choose a cash account…</option>
            {ledgerAccounts.map((option) => (
              <option key={option.id} value={option.id}>
                {option.account_code} · {option.name} ({option.account_type})
              </option>
            ))}
          </Select>
          <p id={`${ledgerId}-why`} className="m-0 text-faint text-[11px] leading-normal">
            Every imported statement row is reconciled against this account’s balance. Pair it with the wrong one
            and the account ties out against the wrong figure for as long as it exists — and it cannot be
            re-pointed later, only archived and added again.
          </p>
        </Field>
      </FieldGrid>

      <div className="flex items-center gap-2.5">
        <Button variant="primary" type="submit" disabled={!ready}>
          Add bank account
        </Button>
        {!ready ? (
          <span className="text-faint text-xs">A name and a ledger account are both required.</span>
        ) : null}
      </div>
    </Panel>
  );
}

/**
 * Bank accounts and the ledger accounts they stand for.
 *
 * Presentational: rows come in through `accounts`, the create form reports a
 * payload, archive reports an id. Nothing here fetches.
 *
 * The screen is built around one fact — a bank account is only as useful as
 * its ledger pairing. So the pairing is a column rather than a detail, the
 * create form spends a line explaining the choice before anyone makes it, and
 * archiving is framed as what it actually is: the way a wrong pairing gets
 * corrected.
 */
export function BankAccounts({
  accounts,
  ledgerAccounts,
  onCreate,
  onArchive,
  busyId,
  createError
}: BankAccountsProps) {
  return (
    <section aria-labelledby="bank-accounts-heading" className="grid gap-3.5">
      <header>
        <div className="text-teal text-xs font-bold uppercase tracking-[0.07em]">Accounting</div>
        <h2 id="bank-accounts-heading" className="mb-1">
          Bank Accounts
        </h2>
        <p className="m-0 text-muted text-sm leading-normal">
          Each bank account stands for one cash account in the ledger. That pairing is what a statement
          reconciles against, so it is the one thing on this screen worth checking twice.
        </p>
      </header>

      {accounts.length === 0 ? (
        <Panel>
          <div className="p-4 rounded border border-dashed border-teal/[0.16] text-center">
            <strong className="text-sm">No bank accounts yet</strong>
            <p className="m-0 mt-1 text-muted text-xs leading-normal">
              Add one below to start importing statements. Nothing can be reconciled until a bank account exists
              and is paired with a cash account.
            </p>
          </div>
        </Panel>
      ) : (
        <Panel>
          <div className="overflow-x-auto">
            <Table>
              <thead>
                <tr>
                  <Th scope="col">Bank account</Th>
                  <Th scope="col">Ledger account</Th>
                  <Th scope="col">Currency</Th>
                  <Th scope="col" className="text-right">
                    Statement rows
                  </Th>
                  <Th scope="col" className="text-right">
                    <span className="sr-only">Actions</span>
                  </Th>
                </tr>
              </thead>
              <tbody>
                {accounts.map((account) => (
                  <AccountRow
                    key={account.id}
                    account={account}
                    busy={busyId === account.id}
                    onArchive={onArchive}
                  />
                ))}
              </tbody>
            </Table>
          </div>

          {/* Sits with the archive buttons, because that is where the word
              "archive" reads as destructive and needs contradicting. */}
          <div className="flex gap-2.5 p-3 mt-3.5 rounded border border-teal/[0.16] bg-teal/[0.06]">
            <Info size={15} aria-hidden="true" className="shrink-0 mt-px text-teal" />
            <p className="m-0 text-muted text-xs leading-normal">
              Archiving is how a wrong pairing gets fixed.{" "}
              <strong className="text-text font-semibold">
                It releases the ledger account so another bank account can claim it
              </strong>
              , and everything already imported stays where it is.
            </p>
          </div>
        </Panel>
      )}

      <CreateForm ledgerAccounts={ledgerAccounts} onCreate={onCreate} createError={createError} />
    </section>
  );
}

export default BankAccounts;
