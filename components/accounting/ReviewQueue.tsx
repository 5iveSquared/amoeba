"use client";

import { useId } from "react";
import { Bot, CheckCircle2, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { ProposalCard, type AgentProposal } from "@/components/accounting/ProposalCard";

/** The reasons a document can be held. Anything else still renders readably. */
export type ReviewReasonCode =
  | "period_locked"
  | "no_tax_code"
  | "no_effective_rate"
  | "ambiguous_rate"
  | "tax_inclusive_unsupported"
  | "no_tax_account";

export type ReviewItem = {
  id: string;
  source_type: string;
  source_id: string;
  reason_code: ReviewReasonCode | (string & {});
  /** Written for a person; explains this document's specific problem. */
  detail: string;
  status: string;
  created_at?: string;
};

export type ReviewQueueProps = {
  items: ReviewItem[];
  /** Every proposal on the queue; matched to items by `review_item_id`. */
  proposals: AgentProposal[];
  onRunAgent: () => void;
  onApprove: (proposalId: string, note?: string) => void;
  onReject: (proposalId: string, note?: string) => void;
  isRunningAgent?: boolean;
  /** The proposal whose decision is in flight, if any. */
  busyProposalId?: string | null;
};

const reasonLabels: Record<string, string> = {
  period_locked: "Period locked",
  no_tax_code: "No tax code",
  no_effective_rate: "No rate in effect",
  ambiguous_rate: "Overlapping tax rates",
  tax_inclusive_unsupported: "Tax-inclusive rate not supported",
  no_tax_account: "No tax account"
};

/**
 * Read order for the groups: the reasons a person can clear from this screen
 * come before the ones that need a change in tax settings.
 */
const reasonOrder: string[] = [
  "no_tax_code",
  "period_locked",
  "no_effective_rate",
  "ambiguous_rate",
  "tax_inclusive_unsupported",
  "no_tax_account"
];

/**
 * Why the agent may have nothing to say, per reason. Tax *configuration* is
 * outside what an agent is allowed to change, so silence there is the designed
 * behaviour rather than a gap.
 */
const quietHints: Record<string, string> = {
  no_effective_rate:
    "Tax setup is outside what an agent may change, so it stayed quiet. Adding a rate that covers this date in tax settings will let the document post.",
  ambiguous_rate:
    "Tax setup is outside what an agent may change, so it stayed quiet. Narrowing the overlapping rates in tax settings will let the document post.",
  tax_inclusive_unsupported:
    "Tax setup is outside what an agent may change, so it stayed quiet. This rate needs to be re-entered as tax-exclusive before the document can post.",
  no_tax_account:
    "Tax setup is outside what an agent may change, so it stayed quiet. Pointing this tax code at a ledger account will let the document post."
};

const sourceLabels: Record<string, string> = {
  vendor_bill: "Vendor bill",
  customer_invoice: "Customer invoice",
  invoice: "Invoice",
  journal_entry: "Journal entry"
};

const itemStatusLabels: Record<string, string> = {
  open: "Held",
  resolved: "Resolved",
  dismissed: "Dismissed"
};

function humanize(slug: string) {
  const words = slug.replace(/[_-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function labelFor(map: Record<string, string>, slug: string) {
  return map[slug] ?? humanize(slug);
}

function formatDate(value?: string) {
  if (!value) return null;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return null;
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(parsed);
}

const statusToneClass: Record<string, string> = {
  open: "text-amber",
  resolved: "text-green",
  dismissed: "text-muted"
};

/** The workspace status pill, in the two tones this queue can be in. */
function Status({ status }: { status: string }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 min-h-6 px-2 rounded-full text-xs bg-white/[0.06] before:content-[''] before:w-[7px] before:h-[7px] before:rounded-full before:bg-current before:shadow-[0_0_12px_currentColor] ${
        statusToneClass[status] ?? "text-teal"
      }`}
    >
      {labelFor(itemStatusLabels, status)}
    </span>
  );
}

/**
 * The agent had nothing to suggest. That is a common, correct outcome — it
 * proposes only what the evidence supports — so this reads as information, not
 * as a failure. No alert role, no red, no retry button.
 */
function NoProposal({ reasonCode }: { reasonCode: string }) {
  return (
    <div className="flex items-start gap-2.5 p-3 border border-dashed border-line rounded bg-white/[0.02]">
      <Bot className="w-4 h-4 mt-0.5 shrink-0 text-muted" aria-hidden="true" />
      <div className="grid gap-1 min-w-0">
        <span className="text-[13px]">No suggestion from the agent</span>
        <p className="m-0 text-muted text-xs leading-normal">
          {quietHints[reasonCode] ??
            "It proposes a fix only when the history backs one up, and stayed quiet rather than guess. You can still resolve this on the document itself."}
        </p>
      </div>
    </div>
  );
}

/**
 * The accounting review queue: every document that could not post cleanly,
 * grouped by why, each with whatever fix the agent drafted for it.
 *
 * Presentational. It takes the queue as props and reports what the person wants
 * done; fetching, posting and refreshing belong to the caller.
 */
export function ReviewQueue({
  items,
  proposals,
  onRunAgent,
  onApprove,
  onReject,
  isRunningAgent = false,
  busyProposalId = null
}: ReviewQueueProps) {
  const baseId = useId();

  if (items.length === 0) {
    return (
      <Panel className="grid gap-2 justify-items-center py-9 text-center">
        <CheckCircle2 className="w-7 h-7 text-teal" aria-hidden="true" />
        <h2 className="m-0">Nothing is held</h2>
        <p className="m-0 max-w-[52ch] text-muted leading-normal">
          Every document posted cleanly. If one ever can&rsquo;t, it waits here with a plain-language reason and a suggested
          fix — never rejected, never lost.
        </p>
      </Panel>
    );
  }

  const proposalsByItem = new Map<string, AgentProposal[]>();
  for (const proposal of proposals) {
    const key = proposal.review_item_id;
    if (!key) continue;
    const bucket = proposalsByItem.get(key);
    if (bucket) bucket.push(proposal);
    else proposalsByItem.set(key, [proposal]);
  }

  const groups = new Map<string, ReviewItem[]>();
  for (const item of items) {
    const bucket = groups.get(item.reason_code);
    if (bucket) bucket.push(item);
    else groups.set(item.reason_code, [item]);
  }
  const orderedGroups = [...groups.entries()].sort(([a], [b]) => {
    const aRank = reasonOrder.indexOf(a);
    const bRank = reasonOrder.indexOf(b);
    return (aRank === -1 ? reasonOrder.length : aRank) - (bRank === -1 ? reasonOrder.length : bRank);
  });

  return (
    <section aria-label="Accounting review queue" className="grid gap-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-1 min-w-0">
          <h2 className="m-0">Held for review</h2>
          <p className="m-0 max-w-[62ch] text-muted text-[13px] leading-normal">
            {items.length === 1 ? "One document is" : `${items.length} documents are`} waiting. Nothing was rejected — each
            one is held with the reason it could not post, and can post as soon as that is settled.
          </p>
        </div>
        <Button type="button" onClick={onRunAgent} disabled={isRunningAgent} aria-busy={isRunningAgent || undefined}>
          <Sparkles className={`w-4 h-4 shrink-0 ${isRunningAgent ? "animate-pulse" : ""}`} aria-hidden="true" />
          {isRunningAgent ? "Looking for fixes…" : "Ask the agent for fixes"}
        </Button>
      </header>

      {orderedGroups.map(([reasonCode, groupItems]) => {
        const headingId = `${baseId}-${reasonCode}`;
        return (
          <section key={reasonCode} aria-labelledby={headingId} className="grid gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <h3 id={headingId} className="m-0">
                {labelFor(reasonLabels, reasonCode)}
              </h3>
              <span className="text-muted text-xs">
                {groupItems.length} {groupItems.length === 1 ? "document" : "documents"}
              </span>
            </div>

            {groupItems.map((item) => {
              const itemProposals = proposalsByItem.get(item.id) ?? [];
              const heldOn = formatDate(item.created_at);
              return (
                <Panel
                  key={item.id}
                  as="article"
                  aria-label={`${labelFor(sourceLabels, item.source_type)} held for review`}
                  className="grid gap-3"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="grid gap-1 min-w-0">
                      <p className="m-0">
                        <strong>{labelFor(sourceLabels, item.source_type)}</strong>{" "}
                        <span className="font-mono text-muted text-xs" title={item.source_id}>
                          {item.source_id.slice(0, 8)}…
                        </span>
                      </p>
                      {heldOn ? <p className="m-0 text-muted text-xs">Held since {heldOn}</p> : null}
                    </div>
                    <Status status={item.status} />
                  </div>

                  {/* Written for a person. It is the whole explanation, so it is
                      never collapsed behind a disclosure. */}
                  <p className="m-0 leading-normal">{item.detail}</p>

                  {itemProposals.length > 0 ? (
                    itemProposals.map((proposal) => (
                      <ProposalCard
                        key={proposal.id}
                        proposal={proposal}
                        onApprove={onApprove}
                        onReject={onReject}
                        busy={busyProposalId === proposal.id}
                      />
                    ))
                  ) : (
                    <NoProposal reasonCode={item.reason_code} />
                  )}
                </Panel>
              );
            })}
          </section>
        );
      })}
    </section>
  );
}

export default ReviewQueue;
