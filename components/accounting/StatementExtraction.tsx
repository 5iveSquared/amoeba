"use client";

import { useState } from "react";
import { AlertTriangle, CheckCircle2, FileText, ScanLine } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { AmountCell, day, money } from "@/components/accounting/StatementImport";
import type { StatementExtraction } from "@/lib/banking";

export type StatementExtractionReviewProps = {
  accountName: string;
  extraction: StatementExtraction;
  importing: boolean;
  onImport: () => void;
  onDiscard: () => void;
};

/**
 * What a model read off a statement PDF, put in front of a person before it
 * becomes ledger data.
 *
 * The rows are secondary here. The primary content is whether the reading can be
 * shown to be complete: a statement prints its own opening and closing balance,
 * so `opening + rows = closing` either holds or it does not, and that arithmetic
 * catches exactly the failure a PDF reader makes — a dropped row, a duplicated
 * one, a sign read backwards — which is otherwise invisible because the output
 * looks perfectly reasonable either way.
 */
export function StatementExtractionReview({
  accountName,
  extraction,
  importing,
  onImport,
  onDiscard
}: StatementExtractionReviewProps) {
  const [acknowledged, setAcknowledged] = useState(false);
  const difference = extraction.control_total_difference;
  const unchecked = difference === undefined || difference === null;
  const balances = extraction.balances;
  // An unverified or failing reading is not refused — the person may know the
  // statement omits a balance, or that the gap is a line the bank prints oddly.
  // It just cannot be waved through without them saying they looked.
  const needsAcknowledgement = !balances;
  const canImport = extraction.rows.length > 0 && (!needsAcknowledgement || acknowledged);

  return (
    <div className="grid gap-4">
      <Panel className="grid gap-3">
        <div className="flex items-start gap-2">
          <ScanLine className="mt-0.5 h-4 w-4 shrink-0 text-teal" aria-hidden />
          <div>
            <h3 className="m-0 text-sm">Read from the PDF — nothing imported yet</h3>
            <p className="m-0 mt-1 text-muted text-xs leading-normal">
              A model read this statement, so check it before it becomes part of your books.
              {extraction.account_hint ? (
                <>
                  {" "}
                  The statement identifies itself as{" "}
                  <strong className="text-text">{extraction.account_hint}</strong> — confirm that is{" "}
                  <strong className="text-text">{accountName}</strong>.
                </>
              ) : null}
            </p>
          </div>
        </div>

        {balances ? (
          <div className="flex items-start gap-2 rounded border border-green/30 bg-green/5 p-3">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-green" aria-hidden />
            <div className="text-xs leading-normal">
              <p className="m-0 text-text">These rows account for every dollar the statement moved.</p>
              <p className="m-0 mt-1 text-muted">
                Opening {money(extraction.opening_balance ?? "0")} plus {money(extraction.rows_total)} in{" "}
                {extraction.rows.length === 1 ? "transaction" : "transactions"} gives{" "}
                {money(extraction.closing_balance ?? "0")}, which is the closing balance the statement
                prints. No row was missed, doubled, or read with the wrong sign.
              </p>
            </div>
          </div>
        ) : unchecked ? (
          <div className="flex items-start gap-2 rounded border border-amber/30 bg-amber/5 p-3">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber" aria-hidden />
            <div className="text-xs leading-normal">
              <p className="m-0 text-text">Nothing here has been checked.</p>
              <p className="m-0 mt-1 text-muted">
                This statement did not print an opening and closing balance, so there is no total to
                test the reading against. Compare these {extraction.rows.length}{" "}
                {extraction.rows.length === 1 ? "row" : "rows"} to the PDF yourself — a missed line
                looks exactly like a statement that had one fewer transaction.
              </p>
            </div>
          </div>
        ) : (
          <div className="flex items-start gap-2 rounded border border-red/30 bg-red/5 p-3">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
            <div className="text-xs leading-normal">
              <p className="m-0 text-text">These rows do not add up to what the statement says.</p>
              <p className="m-0 mt-1 text-muted">
                Opening {money(extraction.opening_balance ?? "0")} plus {money(extraction.rows_total)}{" "}
                gives {money(extraction.closing_balance ?? "0")} short by{" "}
                <strong className="text-text">{money(difference ?? "0")}</strong>. Something was missed,
                counted twice, or read with the wrong sign. Find it against the PDF before importing —
                importing now puts a known-wrong figure into your books.
              </p>
            </div>
          </div>
        )}

        {extraction.rejected.length > 0 ? (
          <div className="grid gap-2 rounded border border-line p-3">
            <p className="m-0 text-xs text-text">
              {extraction.rejected.length}{" "}
              {extraction.rejected.length === 1 ? "line was" : "lines were"} unreadable and left out
            </p>
            <ul className="m-0 grid list-none gap-1 p-0">
              {extraction.rejected.map((row, index) => (
                <li key={index} className="text-muted text-xs">
                  <span className="text-faint">{row.reason}</span> —{" "}
                  {Object.values(row.raw)
                    .filter((value): value is string => Boolean(value))
                    .join(" · ") || "blank line"}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </Panel>

      <Panel className="grid gap-3">
        <div>
          <h3 className="m-0 text-sm">
            {extraction.rows.length} {extraction.rows.length === 1 ? "transaction" : "transactions"}
            {extraction.period_start && extraction.period_end ? (
              <span className="text-muted font-normal">
                {" "}
                · {day(extraction.period_start)} to {day(extraction.period_end)}
              </span>
            ) : null}
          </h3>
          <p className="m-0 mt-1 text-muted text-xs leading-normal">
            <strong className="text-text">out</strong> is money leaving the account.
          </p>
        </div>

        <div className="max-h-96 overflow-auto">
          <Table>
            <thead>
              <tr>
                <Th scope="col">Date</Th>
                <Th scope="col">Description</Th>
                <Th scope="col" className="text-right">
                  Amount
                </Th>
              </tr>
            </thead>
            <tbody>
              {extraction.rows.map((row, index) => (
                <tr key={index}>
                  <Td className="whitespace-nowrap">{day(row.transaction_date)}</Td>
                  <Td className="text-muted">{row.description ?? "—"}</Td>
                  <Td className="text-right">
                    <AmountCell amount={row.amount} />
                  </Td>
                </tr>
              ))}
              {extraction.rows.length === 0 ? (
                <tr>
                  <Td colSpan={3} className="text-center text-muted">
                    No transaction could be read from this PDF. If it is a scan of a paper statement,
                    the CSV export from your bank will import cleanly.
                  </Td>
                </tr>
              ) : null}
            </tbody>
          </Table>
        </div>

        {needsAcknowledgement && extraction.rows.length > 0 ? (
          <label className="flex items-start gap-2 text-xs text-muted leading-normal">
            <input
              type="checkbox"
              checked={acknowledged}
              onChange={(event) => setAcknowledged(event.target.checked)}
              className="mt-0.5 accent-teal"
            />
            <span>
              I compared these rows to the PDF and want to import them{" "}
              {unchecked ? "without a balance to check against" : "despite the difference"}.
            </span>
          </label>
        ) : null}

        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" onClick={onImport} disabled={!canImport || importing}>
            {importing
              ? "Importing…"
              : `Import ${extraction.rows.length} into ${accountName}`}
          </Button>
          <button
            type="button"
            onClick={onDiscard}
            className="h-8 px-3 rounded border border-line text-sm text-[#bfd0d1] hover:border-teal/30 hover:text-text"
          >
            Discard and start over
          </button>
        </div>

        <p className="m-0 flex items-center gap-1.5 text-faint text-[11px]">
          <FileText className="h-3 w-3" aria-hidden />
          Read by {extraction.model}. Nothing is written until you import.
        </p>
      </Panel>
    </div>
  );
}
