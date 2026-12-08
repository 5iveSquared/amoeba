import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ProposalCard, type AgentProposal } from "@/components/accounting/ProposalCard";

const TAX_PREVIEW = {
  tax_code: "VAT-20",
  rate: "0.2",
  taxable_amount: "1250.00",
  tax_amount: "250.00",
  journal_lines: [
    { account_id: "aaaa1111-2222-3333-4444-555566667777", description: "Input tax recoverable", debit: "200.00" },
    { account_id: "bbbb1111-2222-3333-4444-555566667777", description: "Irrecoverable tax (to cost)", debit: "50.00" }
  ],
  tax_transaction: {
    direction: "input",
    taxable_amount: "1250.00",
    tax_amount: "250.00",
    recoverable_amount: "200.00"
  }
};

function proposal(overrides: Partial<AgentProposal> = {}): AgentProposal {
  return {
    id: "proposal-1",
    review_item_id: "item-1",
    action: "assign_tax_code",
    parameters: { tax_code_id: "cccc1111-2222-3333-4444-555566667777" },
    rationale: "Acme Supplies has been coded VAT-20 on 3 posted bills.",
    preview: TAX_PREVIEW,
    confidence: "0.65",
    origin: "agent",
    status: "pending",
    expires_at: "2026-09-01T12:00:00Z",
    is_expired: false,
    ...overrides
  };
}

function renderCard(overrides: Partial<AgentProposal> = {}, props: { busy?: boolean } = {}) {
  const onApprove = vi.fn();
  const onReject = vi.fn();
  render(<ProposalCard proposal={proposal(overrides)} onApprove={onApprove} onReject={onReject} busy={props.busy} />);
  return { onApprove, onReject };
}

describe("ProposalCard", () => {
  it("leads with the rationale and names the action in plain language", () => {
    renderCard();

    expect(screen.getByText("Acme Supplies has been coded VAT-20 on 3 posted bills.")).toBeInTheDocument();
    expect(screen.getByText("Assign a tax code")).toBeInTheDocument();
    expect(screen.queryByText("assign_tax_code")).not.toBeInTheDocument();
  });

  it("renders the preview as a journal with the real amounts", () => {
    renderCard();

    const journal = screen.getByRole("table", { name: "Journal lines this proposal would post" });
    expect(within(journal).getByText("Input tax recoverable")).toBeInTheDocument();
    expect(within(journal).getByText("Irrecoverable tax (to cost)")).toBeInTheDocument();
    expect(within(journal).getByText("200.00")).toBeInTheDocument();
    expect(within(journal).getByText("50.00")).toBeInTheDocument();
    // Debits total, so an approver can see the journal balances to the tax.
    expect(within(journal).getByText("250.00")).toBeInTheDocument();

    // Headline figures: the taxable base, the rate that produced the tax, and
    // the code being applied.
    expect(screen.getByText("1,250.00")).toBeInTheDocument();
    expect(screen.getByText("20%")).toBeInTheDocument();
    expect(screen.getByText("VAT-20")).toBeInTheDocument();
  });

  it("describes the tax transaction direction in words", () => {
    renderCard();

    expect(screen.getByText("Input tax (money you can reclaim)")).toBeInTheDocument();
    expect(screen.queryByText("input")).not.toBeInTheDocument();
  });

  it("distinguishes a rule-produced proposal from an agent draft", () => {
    const { rerender } = render(
      <ProposalCard proposal={proposal({ origin: "agent" })} onApprove={vi.fn()} onReject={vi.fn()} />
    );
    expect(screen.getByText("Agent draft")).toBeInTheDocument();
    expect(screen.queryByText("Approved rule")).not.toBeInTheDocument();

    rerender(<ProposalCard proposal={proposal({ origin: "rule" })} onApprove={vi.fn()} onReject={vi.fn()} />);
    expect(screen.getByText("Approved rule")).toBeInTheDocument();
    expect(screen.queryByText("Agent draft")).not.toBeInTheDocument();
  });

  it("approves and rejects with the proposal id", () => {
    const { onApprove, onReject } = renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Approve and post" }));
    expect(onApprove).toHaveBeenCalledWith("proposal-1", undefined);

    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(onReject).toHaveBeenCalledWith("proposal-1", undefined);
  });

  it("passes the decision note along when one is typed", () => {
    const { onApprove } = renderCard();

    fireEvent.change(screen.getByLabelText("Note (optional)"), { target: { value: "  Checked against the PO.  " } });
    fireEvent.click(screen.getByRole("button", { name: "Approve and post" }));

    expect(onApprove).toHaveBeenCalledWith("proposal-1", "Checked against the PO.");
  });

  it("closes the decision on an expired proposal and says why", () => {
    const { onApprove } = renderCard({ is_expired: true });

    const approve = screen.getByRole("button", { name: "Approve and post" });
    const reject = screen.getByRole("button", { name: "Reject" });
    expect(approve).toBeDisabled();
    expect(reject).toBeDisabled();

    const explanation = screen.getByText(/expired on Sep 1, 2026/);
    expect(explanation).toBeInTheDocument();
    expect(approve).toHaveAttribute("aria-describedby", explanation.id);

    fireEvent.click(approve);
    expect(onApprove).not.toHaveBeenCalled();
  });

  it("closes the decision on a proposal that was already decided", () => {
    renderCard({ status: "approved", decided_at: "2026-08-20T09:00:00Z", decision_note: "Matches the contract." });

    expect(screen.getByRole("button", { name: "Approve and post" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
    expect(screen.getByText(/Already approved on Aug 20, 2026/)).toBeInTheDocument();
    expect(screen.getByText("Matches the contract.")).toBeInTheDocument();
    expect(screen.queryByLabelText("Note (optional)")).not.toBeInTheDocument();
  });

  it("disables both decisions while one is in flight", () => {
    renderCard({}, { busy: true });

    expect(screen.getByRole("button", { name: "Working…" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
  });

  it("falls back to the preview note when an action has no journal lines", () => {
    renderCard({
      action: "unlock_period",
      preview: { note: "Unlocks the tax period, then posts the bill." },
      confidence: undefined
    });

    expect(screen.getByText("Unlock the period, then post")).toBeInTheDocument();
    expect(screen.getByText("Unlocks the tax period, then posts the bill.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});


// ---------------------------------------------------------------------------
// "Recoverable" is a VAT idea, and these are US businesses
// ---------------------------------------------------------------------------
//
// Under VAT, tax paid on a purchase is reclaimable, so how much of it you can
// reclaim is worth stating. US sales tax is never reclaimable — the figure is
// always 0.00 — and a permanently-zero field trains people to ignore the row
// it sits in.

describe("the recoverable figure", () => {
  it("is shown when some of the tax can actually be reclaimed", () => {
    render(<ProposalCard proposal={proposal()} onApprove={vi.fn()} onReject={vi.fn()} />);
    expect(screen.getByText("Recoverable")).toBeInTheDocument();
  });

  it("is hidden when none of it is — the US sales tax case", () => {
    render(
      <ProposalCard
        proposal={proposal({
          preview: {
            ...TAX_PREVIEW,
            tax_transaction: { ...TAX_PREVIEW.tax_transaction, recoverable_amount: "0.00" }
          }
        })}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    );
    expect(screen.queryByText("Recoverable")).not.toBeInTheDocument();
  });

  it("still shows the tax that was recorded when nothing is reclaimable", () => {
    // Hiding the reclaimable share must not hide the tax itself.
    render(
      <ProposalCard
        proposal={proposal({
          preview: {
            ...TAX_PREVIEW,
            tax_transaction: { ...TAX_PREVIEW.tax_transaction, recoverable_amount: "0.00" }
          }
        })}
        onApprove={vi.fn()}
        onReject={vi.fn()}
      />
    );
    expect(screen.getByText("Tax recorded")).toBeInTheDocument();
  });
});
