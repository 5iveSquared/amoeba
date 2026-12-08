import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Briefing } from "@/components/home/Briefing";
import type {
  AttentionItem,
  Briefing as BriefingData,
  BriefingApproval,
  BriefingClient,
  BriefingEvent,
  MoneyForBusiness
} from "@/lib/briefing";

const BUSINESS = "12000000-0000-0000-0000-0000000000a1";
const OTHER = "12000000-0000-0000-0000-0000000000a2";
const APPROVAL = "82000000-0000-0000-0000-0000000000f3";

function item(overrides: Partial<AttentionItem> = {}): AttentionItem {
  return {
    key: "invoices_overdue",
    business_id: BUSINESS,
    business_name: "Brief Co",
    title: "2 overdue invoices",
    detail: "Issued, past its due date, and still owed to you.",
    count: 2,
    amounts: [
      { currency: "USD", amount: "500.000000", count: 1 },
      { currency: "EUR", amount: "300.000000", count: 1 }
    ],
    oldest_at: null,
    oldest_on: "2026-09-05",
    severity: "high",
    href: "/invoices",
    actionable: true,
    blocked_reason: null,
    ...overrides
  };
}

function approval(overrides: Partial<BriefingApproval> = {}): BriefingApproval {
  return {
    kind: "approval_request",
    id: APPROVAL,
    business_id: BUSINESS,
    business_name: "Brief Co",
    title: "Send an invoice",
    summary: "Email INV-1 to Good Customer",
    risk_level: "high",
    created_at: "2026-10-14T09:00:00Z",
    expires_at: "2026-10-17T09:00:00Z",
    can_decide: true,
    blocked_reason: null,
    href: `/approvals/approval_request/${APPROVAL}`,
    ...overrides
  };
}

function event(overrides: Partial<BriefingEvent> = {}): BriefingEvent {
  return {
    key: "agent_runs",
    business_id: BUSINESS,
    business_name: "Brief Co",
    title: "2 agent runs",
    detail: "1 of them failed.",
    count: 2,
    amounts: [],
    at: "2026-10-15T08:30:00Z",
    href: "/agents/roster",
    ...overrides
  };
}

function money(overrides: Partial<MoneyForBusiness> = {}): MoneyForBusiness {
  return {
    business_id: BUSINESS,
    business_name: "Brief Co",
    base_currency: "USD",
    cash: {
      amounts: [{ currency: "USD", amount: "1200.000000", count: 1 }],
      available: true,
      unavailable_reason: null
    },
    cash_accounts: [
      {
        bank_account_id: "62000000-0000-0000-0000-0000000000c5",
        account_name: "Operating",
        bank_name: "Big Bank",
        currency: "USD",
        ledger_balance: "1200.000000",
        ledger_account_code: "1000",
        has_statement_data: true,
        ties: false
      }
    ],
    receivable_outstanding: {
      amounts: [
        { currency: "USD", amount: "600.000000", count: 2 },
        { currency: "EUR", amount: "300.000000", count: 1 }
      ],
      available: true,
      unavailable_reason: null
    },
    receivable_overdue: {
      amounts: [{ currency: "USD", amount: "500.000000", count: 1 }],
      available: true,
      unavailable_reason: null
    },
    payable_outstanding: {
      amounts: [{ currency: "USD", amount: "250.000000", count: 2 }],
      available: true,
      unavailable_reason: null
    },
    payable_overdue: {
      amounts: [{ currency: "USD", amount: "200.000000", count: 1 }],
      available: true,
      unavailable_reason: null
    },
    months: [
      {
        currency: "USD",
        this_month: {
          date_from: "2026-10-01",
          date_to: "2026-10-15",
          income: "1100.000000",
          expenses: "400.000000",
          net_profit: "700.000000",
          posted_lines: 2
        },
        last_month: {
          date_from: "2026-09-01",
          date_to: "2026-09-30",
          income: "600.000000",
          expenses: "100.000000",
          net_profit: "500.000000",
          posted_lines: 2
        }
      }
    ],
    ...overrides
  };
}

function briefing(overrides: Partial<BriefingData> = {}): BriefingData {
  return {
    scope: { business_id: BUSINESS, business_count: 1 },
    businesses: [{ id: BUSINESS, display_name: "Brief Co" }],
    generated_at: "2026-10-15T12:00:00Z",
    needs_you: {
      items: [item()],
      total: 1,
      actionable: 1,
      approvals: [approval()]
    },
    since_last_seen: {
      first_visit: false,
      window_start: "2026-10-13T12:00:00Z",
      window_end: "2026-10-15T12:00:00Z",
      quiet: false,
      events: [event()]
    },
    money: [money()],
    ...overrides
  };
}

function client({
  data = briefing(),
  error
}: { data?: BriefingData; error?: unknown } = {}) {
  const get = vi.fn().mockImplementation((path: string) => {
    if (path.startsWith("/v1/workspace/briefing")) {
      return error ? Promise.reject(error) : Promise.resolve({ data });
    }
    return Promise.reject(new Error(`unexpected ${path}`));
  });
  return { get } satisfies BriefingClient;
}

function renderBriefing(api = client(), businessId = BUSINESS) {
  const navigate = vi.fn();
  render(
    <Briefing
      businessId={businessId}
      businessLabel="Brief Co"
      client={api}
      navigate={navigate}
    />
  );
  return { api, navigate };
}

describe("Briefing", () => {
  it("renders the three sections from the server's payload", async () => {
    const { api } = renderBriefing();

    expect(
      await screen.findByRole("heading", { level: 1, name: /captain's briefing/i })
    ).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith(
      `/v1/workspace/briefing?business_id=${BUSINESS}`
    );
    expect(screen.getByText("1 thing needs you")).toBeInTheDocument();
    expect(screen.getByText("2 overdue invoices")).toBeInTheDocument();
    expect(
      await screen.findByRole("heading", { name: /since you last looked/i })
    ).toBeInTheDocument();
    expect(screen.getByText("2 agent runs")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: /where the money stands/i })
    ).toBeInTheDocument();
    // Exactly one `<h1>` on the screen.
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("formats money from the digits, per currency, never summed", async () => {
    renderBriefing();

    const attention = await screen.findByRole("button", {
      name: /2 overdue invoices — Brief Co/
    });
    expect(within(attention).getByText("$500.00")).toBeInTheDocument();
    expect(within(attention).getByText("€300.00")).toBeInTheDocument();
    // 500 + 300 is not a number this screen is allowed to produce.
    expect(screen.queryByText("$800.00")).not.toBeInTheDocument();
  });

  it("sends every attention line to the screen that resolves it", async () => {
    const { navigate } = renderBriefing();

    fireEvent.click(
      await screen.findByRole("button", { name: /2 overdue invoices — Brief Co/ })
    );
    expect(navigate).toHaveBeenCalledWith("/invoices", BUSINESS);
  });

  it("shows an approval's risk level in the workspace status treatment", async () => {
    renderBriefing();

    const row = await screen.findByRole("button", {
      name: /Open Send an invoice in Brief Co/
    });
    expect(within(row).getByText("high")).toBeInTheDocument();
  });

  it("opens a named approval on its own record", async () => {
    const { navigate } = renderBriefing();

    fireEvent.click(
      await screen.findByRole("button", { name: /Open Send an invoice in Brief Co/ })
    );
    expect(navigate).toHaveBeenCalledWith(
      `/approvals/approval_request/${APPROVAL}`,
      BUSINESS
    );
  });

  it("sends a since-last-looked line to what produced it", async () => {
    const { navigate } = renderBriefing();

    fireEvent.click(await screen.findByRole("button", { name: /2 agent runs — Brief Co/ }));
    expect(navigate).toHaveBeenCalledWith("/agents/roster", BUSINESS);
  });

  it("says who else an approval is waiting on rather than offering it", async () => {
    renderBriefing(
      client({
        data: briefing({
          needs_you: {
            items: [
              item({
                key: "approvals_others",
                title: "1 approval waiting on someone else",
                amounts: [],
                severity: "low",
                actionable: false,
                blocked_reason: "Deciding this needs the 'invoices.send' permission.",
                href: "/approvals"
              })
            ],
            total: 1,
            actionable: 0,
            approvals: [
              approval({
                can_decide: false,
                blocked_reason: "You asked for this, so someone else has to approve it."
              })
            ]
          }
        })
      })
    );

    expect(await screen.findByText("Nothing here is yours to decide")).toBeInTheDocument();
    expect(
      screen.getByText("Deciding this needs the 'invoices.send' permission.")
    ).toBeInTheDocument();
    expect(
      screen.getByText("You asked for this, so someone else has to approve it.")
    ).toBeInTheDocument();
    expect(screen.queryByText(/Yours to decide ·/)).not.toBeInTheDocument();
  });

  it("says a figure was not computed instead of showing zero", async () => {
    renderBriefing(
      client({
        data: briefing({
          money: [
            money({
              cash: {
                amounts: [],
                available: false,
                unavailable_reason:
                  "No bank account is mapped to a ledger account yet, so there is no cash balance to report."
              },
              cash_accounts: []
            })
          ]
        })
      })
    );

    expect(await screen.findByText(/No bank account is mapped/)).toBeInTheDocument();
    expect(screen.queryByText("$0.00")).not.toBeInTheDocument();
  });

  it("says nothing was posted rather than comparing two zeroes", async () => {
    renderBriefing(
      client({
        data: briefing({
          money: [
            money({
              months: [
                {
                  currency: "USD",
                  this_month: {
                    date_from: "2026-10-01",
                    date_to: "2026-10-15",
                    income: "0",
                    expenses: "0",
                    net_profit: "0",
                    posted_lines: 0
                  },
                  last_month: {
                    date_from: "2026-09-01",
                    date_to: "2026-09-30",
                    income: "0",
                    expenses: "0",
                    net_profit: "0",
                    posted_lines: 0
                  }
                }
              ]
            })
          ]
        })
      })
    );

    expect(
      await screen.findByText(/Nothing has been posted in USD in either month/)
    ).toBeInTheDocument();
  });

  it("shows this month against last from the server's own figures", async () => {
    renderBriefing();

    const books = await screen.findByRole("button", { name: /Open the books for USD/ });
    expect(within(books).getByText("$1,100.00")).toBeInTheDocument();
    expect(within(books).getByText("was $600.00")).toBeInTheDocument();
    expect(within(books).getByText("$700.00")).toBeInTheDocument();
    expect(within(books).getByText("was $500.00")).toBeInTheDocument();
  });

  it("says a first visit has no window rather than inventing one", async () => {
    renderBriefing(
      client({
        data: briefing({
          since_last_seen: {
            first_visit: true,
            window_start: null,
            window_end: "2026-10-15T12:00:00Z",
            quiet: false,
            events: []
          }
        })
      })
    );

    expect(
      await screen.findByText("This is the first briefing you have read.")
    ).toBeInTheDocument();
    expect(screen.getByText(/nothing to report as new/i)).toBeInTheDocument();
  });

  it("says the business was quiet for an empty window, and pads nothing", async () => {
    renderBriefing(
      client({
        data: briefing({
          since_last_seen: {
            first_visit: false,
            window_start: "2026-10-15T10:00:00Z",
            window_end: "2026-10-15T12:00:00Z",
            quiet: true,
            events: []
          }
        })
      })
    );

    expect(await screen.findByText("The business was quiet.")).toBeInTheDocument();
    expect(screen.getByText(/the last 2 hours/)).toBeInTheDocument();
    expect(screen.queryByText(/agent runs/i)).not.toBeInTheDocument();
  });

  it("says plainly when nothing needs you", async () => {
    renderBriefing(
      client({
        data: briefing({
          needs_you: { items: [], total: 0, actionable: 0, approvals: [] }
        })
      })
    );

    expect(await screen.findByText("Nothing is waiting on you.")).toBeInTheDocument();
    expect(
      screen.getByText(/Nothing is waiting for a decision in this scope/)
    ).toBeInTheDocument();
  });

  it("invents none of the counters the old home screen showed", async () => {
    renderBriefing();

    await screen.findByText("2 overdue invoices");
    expect(screen.queryByText(/orders are in the current scope/)).not.toBeInTheDocument();
    expect(screen.queryByText(/invoices remain open/)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/active products and services/)
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/live workspace rollup is ready for review/)
    ).not.toBeInTheDocument();
  });

  it("shows a loading state while the briefing is being read", () => {
    renderBriefing();
    expect(screen.getByText(/Reading your workspace/)).toBeInTheDocument();
  });

  it("shows the server's error and retries", async () => {
    const api = client({ error: { detail: "The briefing service is down." } });
    renderBriefing(api);

    expect(await screen.findByText("The briefing service is down.")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toBeInTheDocument();
    const calls = api.get.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: /retry briefing/i }));
    await waitFor(() => expect(api.get.mock.calls.length).toBe(calls + 1));
  });

  it("re-reads the briefing when the business changes", async () => {
    const api = client();
    const { rerender } = render(
      <Briefing
        businessId={BUSINESS}
        businessLabel="Brief Co"
        client={api}
        navigate={vi.fn()}
      />
    );
    await screen.findByText("2 overdue invoices");

    rerender(
      <Briefing
        businessId="all"
        businessLabel="All Companies"
        client={api}
        navigate={vi.fn()}
      />
    );
    await waitFor(() =>
      expect(api.get).toHaveBeenCalledWith("/v1/workspace/briefing?business_id=all")
    );
  });

  it("names the business on every line of the all-businesses rollup", async () => {
    renderBriefing(
      client({
        data: briefing({
          scope: { business_id: "all", business_count: 2 },
          needs_you: {
            items: [
              item(),
              item({ business_id: OTHER, business_name: "Elsewhere Co", href: "/bills" })
            ],
            total: 2,
            actionable: 2,
            approvals: []
          },
          money: [
            money(),
            money({ business_id: OTHER, business_name: "Elsewhere Co" })
          ]
        })
      }),
      "all"
    );

    expect(
      await screen.findByRole("button", { name: /2 overdue invoices — Elsewhere Co/ })
    ).toBeInTheDocument();
    expect(screen.getByRole("article", { name: "Money · Brief Co" })).toBeInTheDocument();
    expect(
      screen.getByRole("article", { name: "Money · Elsewhere Co" })
    ).toBeInTheDocument();
  });
});
