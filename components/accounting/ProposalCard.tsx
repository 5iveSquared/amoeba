"use client";

import { useId, useState } from "react";
import { Bot, ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Field, Textarea } from "@/components/ui/Form";
import { Pill } from "@/components/ui/Pill";
import { Table, Td, Th } from "@/components/ui/Table";

/**
 * One line of the journal this proposal would write. `account_id` is what the
 * server sends; `account_code`/`account_name` are accepted so a caller that has
 * already resolved the chart of accounts can show something friendlier than a
 * uuid.
 *
 * Every amount on this screen is a decimal *string*, because that is what the
 * server sends: the columns are Decimal, and turning one into a float to print
 * it would put rounding error into a figure someone is about to post. The
 * strings are rendered as they arrive; `Number` appears only where a total or a
 * percentage genuinely has to be computed.
 *
 * These routes use `response_model_exclude_none=True`, so a field that has no
 * value is absent from the JSON rather than `null` — hence `?:` throughout and
 * no `| null`.
 */
export type ProposalJournalLine = {
  account_id?: string;
  account_code?: string;
  account_name?: string;
  description?: string;
  debit?: string;
  credit?: string;
};

export type ProposalTaxTransaction = {
  direction?: string;
  taxable_amount?: string;
  tax_amount?: string;
  recoverable_amount?: string;
};

/**
 * The concrete outcome of applying the proposal. `assign_tax_code` fills in the
 * tax fields and journal lines; other actions may carry only a `note`.
 */
export type ProposalPreview = {
  tax_code?: string;
  /** The multiplier tax was computed with, e.g. `"0.2"` for 20%. */
  rate?: string;
  taxable_amount?: string;
  tax_amount?: string;
  journal_lines?: ProposalJournalLine[];
  tax_transaction?: ProposalTaxTransaction;
  note?: string;
};

export type AgentProposal = {
  id: string;
  /** Ties the proposal to the held document it answers. */
  review_item_id?: string;
  action: string;
  parameters?: Record<string, unknown>;
  /** The evidence, in language an approver can check. Always shown first. */
  rationale: string;
  preview?: ProposalPreview;
  /** A decimal string in 0–1. Absent when there is no measurable evidence. */
  confidence?: string;
  /** `agent` when the model drafted it, `rule` when a promoted rule did. */
  origin: string;
  status: string;
  expires_at?: string;
  is_expired?: boolean;
  decided_at?: string;
  decision_note?: string;
};

export type ProposalCardProps = {
  proposal: AgentProposal;
  /** Fires with the proposal id and the note, if the approver typed one. */
  onApprove: (proposalId: string, note?: string) => void;
  onReject: (proposalId: string, note?: string) => void;
  /** A decision on this proposal is in flight. */
  busy?: boolean;
};

const actionLabels: Record<string, string> = {
  assign_tax_code: "Assign a tax code",
  unlock_period: "Unlock the period, then post",
  set_tax_account: "Set the tax account"
};

const statusLabels: Record<string, string> = {
  pending: "Waiting on you",
  approved: "Approved",
  applied: "Applied",
  rejected: "Rejected",
  expired: "Expired",
  superseded: "Superseded"
};

const directionLabels: Record<string, string> = {
  input: "Input tax (money you can reclaim)",
  output: "Output tax (money you owe)"
};

/** Turns any unmapped server slug into something a person can read. */
function humanize(slug: string) {
  const words = slug.replace(/[_-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function labelFor(map: Record<string, string>, slug: string) {
  return map[slug] ?? humanize(slug);
}

/**
 * Groups a decimal *string* for reading without going through a float, so the
 * digits printed are exactly the digits the ledger will hold. Numbers are
 * accepted only for totals this file computes itself, and are rounded to the
 * minor unit first. Anything that is not a plain decimal is shown verbatim
 * rather than as `NaN`.
 */
function money(value?: string | number) {
  if (value == null || value === "") return null;
  const raw = typeof value === "number" ? (Number.isFinite(value) ? value.toFixed(2) : String(value)) : value.trim();
  const parts = /^(-?)(\d+)(?:\.(\d+))?$/.exec(raw);
  if (!parts) return raw;
  const [, sign, whole, fraction = ""] = parts;
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${sign}${grouped}.${fraction.length >= 2 ? fraction : fraction.padEnd(2, "0")}`;
}

/** Rates are the multiplier used to compute tax, so `"0.2"` reads 20%. */
function ratePercent(value?: string) {
  if (value == null || value === "") return null;
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return value;
  return `${(parsed * 100).toLocaleString("en-US", { maximumFractionDigits: 3 })}%`;
}

function confidencePercent(value?: string) {
  if (value == null || value === "") return null;
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return null;
  return `${Math.round(parsed * 100)}%`;
}

function formatDate(value?: string) {
  if (!value) return null;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return null;
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(parsed);
}

/** Account uuids are unreadable in full; the head is enough to recognise one. */
function accountLabel(line: ProposalJournalLine) {
  if (line.account_name) return line.account_name;
  if (line.account_code) return line.account_code;
  if (line.account_id) return `${line.account_id.slice(0, 8)}…`;
  return "Unassigned";
}

/**
 * Total for one side of the journal, or null when no line carries that side —
 * `assign_tax_code` writes debits only, and a "0.00" under Credit would read as
 * an unbalanced journal rather than an absent one.
 */
function sideTotal(lines: ProposalJournalLine[], side: "debit" | "credit") {
  const values = lines.map((line) => line[side]).filter((value): value is string => value != null && value !== "");
  if (values.length === 0) return null;
  return values.reduce((total, value) => {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? total + parsed : total;
  }, 0);
}

/** Bordered figure with a big, aligned number. The point of the whole card. */
function Figure({ label, value }: { label: string; value: string }) {
  return (
    <div className="grid gap-0.5 min-w-0">
      <span className="text-muted text-xs">{label}</span>
      <strong className="text-[17px] tabular-nums wrap-anywhere">{value}</strong>
    </div>
  );
}

/**
 * A rule-produced proposal is a standing authorisation a person already
 * granted, replayed. That is a different kind of trust from a fresh model
 * draft, so it never wears the same badge.
 */
function OriginBadge({ origin }: { origin: string }) {
  if (origin === "rule") {
    return (
      <span className="inline-flex items-center gap-1.5 min-h-6 px-2 rounded-full border border-cyan/40 text-cyan text-xs bg-cyan/10">
        <ShieldCheck className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
        Approved rule
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5 min-h-6 px-2 rounded-full border border-violet/40 text-violet text-xs bg-violet/10">
      <Bot className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      Agent draft
    </span>
  );
}

/**
 * One agent proposal, with the journal it would write and the two decisions a
 * person can take on it. Presentational: it never fetches, and it reports the
 * decision upward rather than applying it.
 */
export function ProposalCard({ proposal, onApprove, onReject, busy = false }: ProposalCardProps) {
  const [note, setNote] = useState("");
  const baseId = useId();
  const noteId = `${baseId}-note`;
  const blockedId = `${baseId}-blocked`;

  const action = labelFor(actionLabels, proposal.action);
  const preview = proposal.preview ?? {};
  const lines = preview.journal_lines ?? [];
  const tax = preview.tax_transaction ?? null;
  const reclaimable = Number(tax?.recoverable_amount ?? 0) !== 0;
  const confidence = confidencePercent(proposal.confidence);
  const expiresOn = formatDate(proposal.expires_at);
  const decidedOn = formatDate(proposal.decided_at);

  const decided = proposal.status !== "pending";
  const expired = Boolean(proposal.is_expired);
  // Expired reasoning is stale reasoning: it was computed against the document
  // as it stood, and the document may have moved since. Approving it would post
  // numbers nobody has checked, so the decision closes rather than warns.
  const blockedReason = expired
    ? `This proposal expired${expiresOn ? ` on ${expiresOn}` : ""}. It was worked out from the document as it stood then, so it can no longer be approved — run the agent again for a fresh look.`
    : decided
      ? `Already ${labelFor(statusLabels, proposal.status).toLowerCase()}${decidedOn ? ` on ${decidedOn}` : ""}.`
      : null;
  const locked = Boolean(blockedReason);
  const disabled = locked || busy;
  const describedBy = blockedReason ? blockedId : undefined;

  const trimmedNote = note.trim();
  const decisionNote = trimmedNote === "" ? undefined : trimmedNote;

  return (
    <div
      role="group"
      aria-label={`Proposal: ${action}`}
      aria-busy={busy || undefined}
      className="grid gap-3.5 p-3.5 border border-line rounded bg-[rgba(16,27,32,0.72)]"
    >
      <div className="flex flex-wrap items-center gap-2">
        <strong className="text-teal">{action}</strong>
        <OriginBadge origin={proposal.origin} />
        {confidence ? <Pill>Confidence {confidence}</Pill> : null}
        {locked ? <Pill className="text-muted">{labelFor(statusLabels, expired ? "expired" : proposal.status)}</Pill> : null}
      </div>

      {/* The evidence leads. Everything below it is the arithmetic that follows. */}
      <p className="m-0 leading-normal">{proposal.rationale}</p>

      {lines.length > 0 || preview.taxable_amount !== undefined || preview.tax_amount !== undefined ? (
        <div className="grid gap-3 p-3 border border-[rgba(117,205,197,0.14)] rounded bg-[rgba(5,9,11,0.45)]">
          <h4 className="m-0 text-muted text-xs font-bold tracking-[0.08em] uppercase">Journal preview</h4>

          <div className="flex flex-wrap gap-x-8 gap-y-3">
            {preview.tax_code ? <Figure label="Tax code" value={preview.tax_code} /> : null}
            {ratePercent(preview.rate) ? <Figure label="Rate" value={ratePercent(preview.rate) as string} /> : null}
            {money(preview.taxable_amount) ? (
              <Figure label="Taxable amount" value={money(preview.taxable_amount) as string} />
            ) : null}
            {money(preview.tax_amount) ? <Figure label="Tax" value={money(preview.tax_amount) as string} /> : null}
          </div>

          {lines.length > 0 ? (
            <div className="overflow-x-auto">
              <Table aria-label="Journal lines this proposal would post">
                <thead>
                  <tr>
                    <Th>Account</Th>
                    <Th>Description</Th>
                    <Th className="text-right">Debit</Th>
                    <Th className="text-right">Credit</Th>
                  </tr>
                </thead>
                <tbody>
                  {lines.map((line, index) => (
                    <tr key={`${line.account_id ?? "line"}-${index}`}>
                      <Td className="font-mono text-xs" title={line.account_id}>
                        {accountLabel(line)}
                      </Td>
                      <Td>{line.description ?? "—"}</Td>
                      <Td className="text-right tabular-nums">{money(line.debit) ?? "—"}</Td>
                      <Td className="text-right tabular-nums">{money(line.credit) ?? "—"}</Td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr>
                    <Td className="text-muted text-xs font-[650]" colSpan={2}>
                      Total
                    </Td>
                    <Td className="text-right tabular-nums font-[650]">{money(sideTotal(lines, "debit") ?? undefined) ?? "—"}</Td>
                    <Td className="text-right tabular-nums font-[650]">{money(sideTotal(lines, "credit") ?? undefined) ?? "—"}</Td>
                  </tr>
                </tfoot>
              </Table>
            </div>
          ) : null}

          {tax ? (
            <dl className={`grid gap-3 m-0 max-[560px]:grid-cols-1 ${reclaimable ? "grid-cols-3" : "grid-cols-2"}`}>
              <div className="grid gap-0.5 min-w-0">
                <dt className="text-muted text-xs">Direction</dt>
                <dd className="m-0">{tax.direction ? labelFor(directionLabels, tax.direction) : "—"}</dd>
              </div>
              <div className="grid gap-0.5 min-w-0">
                <dt className="text-muted text-xs">Tax recorded</dt>
                <dd className="m-0 tabular-nums">{money(tax.tax_amount) ?? "—"}</dd>
              </div>
              {/* How much of the tax is reclaimable is a VAT question. US
                  sales tax is never reclaimable, so this would read 0.00
                  forever — and a field that never changes teaches people to
                  stop reading the row it lives in. */}
              {reclaimable ? (
                <div className="grid gap-0.5 min-w-0">
                  <dt className="text-muted text-xs">Recoverable</dt>
                  <dd className="m-0 tabular-nums">{money(tax.recoverable_amount)}</dd>
                </div>
              ) : null}
            </dl>
          ) : null}
        </div>
      ) : preview.note ? (
        <div className="p-3 border border-[rgba(117,205,197,0.14)] rounded bg-[rgba(5,9,11,0.45)]">
          <h4 className="m-0 mb-1.5 text-muted text-xs font-bold tracking-[0.08em] uppercase">What this would do</h4>
          <p className="m-0 text-[13px] leading-normal">{preview.note}</p>
        </div>
      ) : null}

      {proposal.decision_note ? (
        <p className="m-0 text-muted text-[13px] leading-normal">
          Note on the decision: <span className="text-text">{proposal.decision_note}</span>
        </p>
      ) : null}

      {blockedReason ? (
        <p id={blockedId} className={`m-0 text-[13px] leading-normal ${expired ? "text-amber" : "text-muted"}`}>
          {blockedReason}
        </p>
      ) : (
        <>
          <Field label="Note (optional)" htmlFor={noteId}>
            <Textarea
              id={noteId}
              value={note}
              onChange={(event) => setNote(event.target.value)}
              disabled={busy}
              placeholder="Anything the next person should know about this decision."
              className="min-h-[64px]"
            />
          </Field>
          <p className="m-0 text-muted text-xs leading-normal">
            Approving applies this fix and posts the document to the ledger. Rejecting leaves it held, so it stays on this
            queue for someone to resolve by hand.
          </p>
        </>
      )}

      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="primary"
          disabled={disabled}
          aria-describedby={describedBy}
          onClick={() => onApprove(proposal.id, decisionNote)}
        >
          {busy ? "Working…" : "Approve and post"}
        </Button>
        <Button
          type="button"
          variant="ghost"
          disabled={disabled}
          aria-describedby={describedBy}
          onClick={() => onReject(proposal.id, decisionNote)}
        >
          Reject
        </Button>
      </div>
    </div>
  );
}

export default ProposalCard;
