import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AgentRules, type AgentRule, type AgentRuleCandidate } from "@/components/accounting/AgentRules";

const VENDOR_PATTERN = "no_tax_code:vendor_bill:3f2a1c4e-0000-0000-0000-00000000abcd";
const RULE_ID = "60000000-0000-0000-0000-000000000001";
const REVOKED_RULE_ID = "60000000-0000-0000-0000-000000000002";

function candidate(overrides: Partial<AgentRuleCandidate> = {}): AgentRuleCandidate {
  return {
    pattern_key: VENDOR_PATTERN,
    approvals: 5,
    action: "assign_tax_code",
    parameters: { tax_code_id: "70000000-0000-0000-0000-000000000001" },
    example_rationale: "Northwind Supply has been coded VAT-20 on 9 posted bills.",
    ...overrides
  };
}

function rule(overrides: Partial<AgentRule> = {}): AgentRule {
  return {
    id: RULE_ID,
    pattern_key: VENDOR_PATTERN,
    reason_code: "no_tax_code",
    action: "assign_tax_code",
    parameters: { tax_code_id: "70000000-0000-0000-0000-000000000001" },
    approvals_observed: 5,
    promoted_at: "2026-07-01T12:00:00Z",
    active: true,
    revoked_at: null,
    applications_count: 12,
    last_applied_at: "2026-08-20T12:00:00Z",
    created_at: "2026-07-01T12:00:00Z",
    ...overrides
  };
}

function renderRules(
  candidates: AgentRuleCandidate[],
  rules: AgentRule[],
  busyKey: string | null = null
) {
  const onPromote = vi.fn();
  const onRevoke = vi.fn();
  render(
    <AgentRules
      candidates={candidates}
      rules={rules}
      onPromote={onPromote}
      onRevoke={onRevoke}
      busyKey={busyKey}
    />
  );
  return { onPromote, onRevoke };
}

describe("AgentRules candidates", () => {
  it("asks a question backed by the approval count, and promotes by pattern key", () => {
    const { onPromote } = renderRules([candidate()], []);

    expect(screen.getByText(/You’ve approved this 5 times\. Want me to handle it from now on\?/)).toBeInTheDocument();
    expect(screen.getByText("Approvals so far")).toBeInTheDocument();
    expect(
      screen.getByText("Northwind Supply has been coded VAT-20 on 9 posted bills.")
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Yes, handle this automatically/ }));

    expect(onPromote).toHaveBeenCalledWith(VENDOR_PATTERN);
    expect(onPromote).toHaveBeenCalledTimes(1);
  });

  it("decodes the pattern key instead of dumping it as the label", () => {
    renderRules([candidate()], []);

    const card = screen.getByRole("listitem");
    expect(within(card).getByText("Missing tax code · vendor bills · one specific vendor")).toBeInTheDocument();
    // The raw key stays reachable for support, but only as secondary detail.
    expect(within(card).getByText(VENDOR_PATTERN)).toBeInTheDocument();
    expect(within(card).getByText(VENDOR_PATTERN).tagName).toBe("CODE");
  });

  it("names the un-narrowed scope rather than leaving 'any' on screen", () => {
    renderRules([candidate({ pattern_key: "period_locked:vendor_bill:any", action: "unlock_period" })], []);

    expect(screen.getByText("Posted into a locked period · all vendor bills")).toBeInTheDocument();
    expect(screen.queryByText(/· any$/)).not.toBeInTheDocument();
  });

  it("treats an empty candidate list as normal, not as an error", () => {
    renderRules([], [rule()]);

    expect(screen.getByText("Nothing to decide right now")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("disables the promote button while that promotion is in flight", () => {
    renderRules([candidate()], [], VENDOR_PATTERN);

    expect(screen.getByRole("button", { name: /Yes, handle this automatically/ })).toBeDisabled();
    expect(screen.getByText("Promoting…")).toBeInTheDocument();
  });
});

describe("AgentRules granted rules", () => {
  it("shows how often an active rule has acted on its own", () => {
    renderRules([], [rule()]);

    expect(screen.getByText("Handled on its own")).toBeInTheDocument();
    expect(screen.getByText("12 times")).toBeInTheDocument();
    expect(screen.getByText("Active")).toBeInTheDocument();
  });

  it("revokes by rule id from a button that is always on the card", () => {
    const { onRevoke, onPromote } = renderRules([], [rule()]);

    const revoke = screen.getByRole("button", { name: `Revoke: Missing tax code · vendor bills · one specific vendor` });
    fireEvent.click(revoke);

    expect(onRevoke).toHaveBeenCalledWith(RULE_ID);
    expect(onRevoke).toHaveBeenCalledTimes(1);
    expect(onPromote).not.toHaveBeenCalled();
  });

  it("keeps a revoked rule visible as history, inactive and without a revoke control", () => {
    renderRules(
      [],
      [
        rule({
          id: REVOKED_RULE_ID,
          active: false,
          revoked_at: "2026-08-10T12:00:00Z",
          applications_count: 4,
          last_applied_at: "2026-08-09T12:00:00Z"
        })
      ]
    );

    const card = screen.getByRole("listitem");
    expect(within(card).getByText("Revoked")).toBeInTheDocument();
    expect(within(card).getByText("Missing tax code · vendor bills · one specific vendor")).toBeInTheDocument();
    expect(within(card).getByText("Handled before revoke")).toBeInTheDocument();
    expect(within(card).getByText("4 times")).toBeInTheDocument();
    expect(within(card).queryByRole("button")).not.toBeInTheDocument();
  });

  it("revokes the rule that was clicked when several are active", () => {
    const { onRevoke } = renderRules(
      [],
      [
        rule(),
        rule({
          id: REVOKED_RULE_ID,
          pattern_key: "period_locked:vendor_bill:any",
          reason_code: "period_locked",
          action: "unlock_period",
          applications_count: 1
        })
      ]
    );

    fireEvent.click(screen.getByRole("button", { name: "Revoke: Posted into a locked period · all vendor bills" }));

    expect(onRevoke).toHaveBeenCalledWith(REVOKED_RULE_ID);
  });

  it("disables only the revoke that is in flight", () => {
    renderRules([], [rule(), rule({ id: REVOKED_RULE_ID, pattern_key: "period_locked:vendor_bill:any" })], RULE_ID);

    expect(
      screen.getByRole("button", { name: "Revoke: Missing tax code · vendor bills · one specific vendor" })
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Revoke: Posted into a locked period · all vendor bills" })
    ).toBeEnabled();
    expect(screen.getByText("Revoking…")).toBeInTheDocument();
  });

  it("says nothing is delegated when no rules exist", () => {
    renderRules([], []);

    expect(screen.getByText("No rules granted yet")).toBeInTheDocument();
    expect(screen.getByText("Nothing is delegated. Every fix still comes to you.")).toBeInTheDocument();
  });
});
