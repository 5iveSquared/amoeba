import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ReviewQueue, type ReviewItem, type ReviewQueueProps } from "@/components/accounting/ReviewQueue";
import type { AgentProposal } from "@/components/accounting/ProposalCard";

const heldBill: ReviewItem = {
  id: "item-1",
  source_type: "vendor_bill",
  source_id: "11111111-2222-3333-4444-555566667777",
  reason_code: "no_tax_code",
  detail: "Bill BILL-1042 from Acme Supplies has no tax code on line 1, so tax could not be worked out.",
  status: "open",
  created_at: "2026-08-18T10:00:00Z"
};

const lockedBill: ReviewItem = {
  id: "item-2",
  source_type: "vendor_bill",
  source_id: "22222222-2222-3333-4444-555566667777",
  reason_code: "period_locked",
  detail: "Bill BILL-1009 is dated 2026-06-30, inside a locked tax period.",
  status: "open",
  created_at: "2026-08-19T10:00:00Z"
};

const misconfiguredBill: ReviewItem = {
  id: "item-3",
  source_type: "vendor_bill",
  source_id: "33333333-2222-3333-4444-555566667777",
  reason_code: "tax_inclusive_unsupported",
  detail: "Tax code VAT-20-INC is tax-inclusive, which posting does not support yet.",
  status: "open",
  created_at: "2026-08-20T10:00:00Z"
};

const taxCodeProposal: AgentProposal = {
  id: "proposal-1",
  review_item_id: "item-1",
  action: "assign_tax_code",
  parameters: { tax_code_id: "cccc1111-2222-3333-4444-555566667777" },
  rationale: "Acme Supplies has been coded VAT-20 on 3 posted bills.",
  preview: {
    tax_code: "VAT-20",
    rate: "0.2",
    taxable_amount: "1250.00",
    tax_amount: "250.00",
    journal_lines: [{ account_id: "aaaa1111-2222-3333-4444-555566667777", description: "Input tax recoverable", debit: "250.00" }],
    tax_transaction: {
      direction: "input",
      taxable_amount: "1250.00",
      tax_amount: "250.00",
      recoverable_amount: "250.00"
    }
  },
  confidence: "0.65",
  origin: "agent",
  status: "pending",
  expires_at: "2026-09-01T12:00:00Z",
  is_expired: false
};

function renderQueue(overrides: Partial<ReviewQueueProps> = {}) {
  const onRunAgent = vi.fn();
  const onApprove = vi.fn();
  const onReject = vi.fn();
  render(
    <ReviewQueue
      items={[heldBill]}
      proposals={[taxCodeProposal]}
      onRunAgent={onRunAgent}
      onApprove={onApprove}
      onReject={onReject}
      {...overrides}
    />
  );
  return { onRunAgent, onApprove, onReject };
}

describe("ReviewQueue", () => {
  it("names every reason in plain language and never shows the raw slug", () => {
    renderQueue({ items: [heldBill, lockedBill, misconfiguredBill], proposals: [] });

    expect(screen.getByRole("heading", { name: "No tax code" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Period locked" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Tax-inclusive rate not supported" })).toBeInTheDocument();

    for (const slug of ["no_tax_code", "period_locked", "tax_inclusive_unsupported"]) {
      expect(screen.queryByText(slug)).not.toBeInTheDocument();
    }
    expect(screen.queryByText("vendor_bill")).not.toBeInTheDocument();
    expect(screen.getAllByText("Vendor bill")).toHaveLength(3);
  });

  it("falls back to a readable label for a reason code it has never seen", () => {
    renderQueue({
      items: [{ ...heldBill, reason_code: "fx_rate_missing" }],
      proposals: []
    });

    expect(screen.getByRole("heading", { name: "Fx rate missing" })).toBeInTheDocument();
    expect(screen.queryByText("fx_rate_missing")).not.toBeInTheDocument();
  });

  it("always shows the human-written detail for the held document", () => {
    renderQueue();

    expect(screen.getByText(heldBill.detail)).toBeInTheDocument();
  });

  it("renders a proposal card, with its journal preview, for an item that has one", () => {
    renderQueue();

    expect(screen.getByRole("group", { name: "Proposal: Assign a tax code" })).toBeInTheDocument();
    expect(screen.getByText("Acme Supplies has been coded VAT-20 on 3 posted bills.")).toBeInTheDocument();

    const journal = screen.getByRole("table", { name: "Journal lines this proposal would post" });
    expect(within(journal).getByText("Input tax recoverable")).toBeInTheDocument();
    expect(within(journal).getAllByText("250.00").length).toBeGreaterThan(0);
    expect(screen.getByText("1,250.00")).toBeInTheDocument();
  });

  it("says calmly that the agent had nothing to suggest, without raising an alarm", () => {
    renderQueue({ items: [misconfiguredBill], proposals: [] });

    expect(screen.getByText("No suggestion from the agent")).toBeInTheDocument();
    expect(screen.getByText(/Tax setup is outside what an agent may change/)).toBeInTheDocument();
    // Not a failure state: no alert, and nothing to approve.
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve and post" })).not.toBeInTheDocument();
  });

  it("treats an empty queue as good news", () => {
    renderQueue({ items: [], proposals: [] });

    expect(screen.getByRole("heading", { name: "Nothing is held" })).toBeInTheDocument();
    expect(screen.getByText(/Every document posted cleanly/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(/documents are waiting/)).not.toBeInTheDocument();
  });

  it("runs the agent on request and reports while it is working", () => {
    const { onRunAgent } = renderQueue();

    fireEvent.click(screen.getByRole("button", { name: "Ask the agent for fixes" }));
    expect(onRunAgent).toHaveBeenCalledTimes(1);
  });

  it("disables the agent button while a run is in flight", () => {
    renderQueue({ isRunningAgent: true });

    expect(screen.getByRole("button", { name: "Looking for fixes…" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Ask the agent for fixes" })).not.toBeInTheDocument();
  });

  it("passes approve and reject through with the proposal id", () => {
    const { onApprove, onReject } = renderQueue();

    fireEvent.click(screen.getByRole("button", { name: "Approve and post" }));
    expect(onApprove).toHaveBeenCalledWith("proposal-1", undefined);

    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(onReject).toHaveBeenCalledWith("proposal-1", undefined);
  });

  it("marks the proposal whose decision is in flight as busy", () => {
    renderQueue({ busyProposalId: "proposal-1" });

    expect(screen.getByRole("button", { name: "Working…" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
  });

  it("keeps an expired proposal from being approved", () => {
    const { onApprove } = renderQueue({
      proposals: [{ ...taxCodeProposal, is_expired: true }]
    });

    const approve = screen.getByRole("button", { name: "Approve and post" });
    expect(approve).toBeDisabled();
    expect(screen.getByText(/no longer be approved/)).toBeInTheDocument();

    fireEvent.click(approve);
    expect(onApprove).not.toHaveBeenCalled();
  });

  it("shows a rule-produced proposal as a rule, not as a model draft", () => {
    renderQueue({ proposals: [{ ...taxCodeProposal, origin: "rule", confidence: undefined }] });

    expect(screen.getByText("Approved rule")).toBeInTheDocument();
    expect(screen.queryByText("Agent draft")).not.toBeInTheDocument();
  });

  it("attaches each proposal to its own held document", () => {
    renderQueue({
      items: [heldBill, lockedBill],
      proposals: [
        taxCodeProposal,
        {
          ...taxCodeProposal,
          id: "proposal-2",
          review_item_id: "item-2",
          action: "unlock_period",
          rationale: "Bill BILL-1009 is dated inside a locked period.",
          preview: { note: "Unlocks the tax period, then posts the bill." },
          confidence: undefined
        }
      ]
    });

    const [taxCodeItem, lockedItem] = screen.getAllByRole("article", { name: "Vendor bill held for review" });
    expect(within(taxCodeItem).getByText("Assign a tax code")).toBeInTheDocument();
    expect(within(lockedItem).getByText("Unlock the period, then post")).toBeInTheDocument();
    expect(within(lockedItem).queryByText("Assign a tax code")).not.toBeInTheDocument();
  });
});
