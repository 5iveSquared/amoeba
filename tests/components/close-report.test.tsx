import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AgentRunTrace } from "@/components/agents/AgentRunTrace";
import { CloseReport, closeReportFrom, formatMoneyString, type CloseReportData } from "@/components/agents/CloseReport";
import type { AgentRunDetail, AgentsClient } from "@/lib/agents";

const BUSINESS = "11111111-2222-4333-8444-555555555555";
const RUN_ID = "7a0e0000-0000-0000-0000-0000000000c1";

function report(overrides: Partial<CloseReportData> = {}, checklistOverrides: Record<string, unknown> = {}): CloseReportData {
  return {
    kind: "month_end_close",
    period: { month: "2026-08", start: "2026-08-01", end: "2026-08-31" },
    clear: false,
    summary: "August is not ready to close: one bank account and two drafts need attention.",
    lock_requested: false,
    lock_approval_request_ids: [],
    checklist: {
      period: { month: "2026-08", start: "2026-08-01", end: "2026-08-31" },
      clear: false,
      blocking: ["unreconciled_bank_accounts", "held_review_items", "draft_documents"],
      already_locked: false,
      unreconciled_bank_accounts: {
        count: 1,
        accounts_checked: 2,
        accounts: [
          {
            bank_account_id: "ba-1",
            account_name: "Savings",
            ledger_account_code: "1200",
            reconciled_through: null,
            unmatched_lines_in_period: 2,
            unmatched_lines_through_period_end: 3
          }
        ]
      },
      held_review_items: { count: 1, by_reason: { no_tax_code: 1 } },
      draft_documents: {
        count: 2,
        complete: true,
        bills: { count: 1, totals_by_currency: { USD: "120.100000" } },
        invoices: { count: 1, totals_by_currency: { USD: "300.500000" } }
      },
      trial_balance: { balanced: true, difference: "0.000000", currency: "USD" },
      unusual_movements: {
        count: 1,
        rule: "This period's movement differs from the average of the prior 3 months' movements by at least 500 and by more than 50% of that average.",
        compared_months: ["2026-07", "2026-06", "2026-05"],
        accounts: [
          {
            account_code: "6100",
            account_name: "Supplies",
            movement: "2100.000000",
            prior_average: "100.00",
            difference_from_average: "2000.000000",
            new_activity: false
          }
        ]
      },
      profit_and_loss: {
        currency: "USD",
        income_total: "5000.000000",
        expense_total: "3100.000000",
        net_profit: "1900.000000"
      },
      ...checklistOverrides
    } as CloseReportData["checklist"],
    ...overrides
  };
}

function item(name: RegExp) {
  return screen.getByRole("listitem", { name });
}

describe("CloseReport", () => {
  it("shows each section with its count and the P&L totals", () => {
    render(<CloseReport report={report()} />);

    expect(screen.getByRole("heading", { level: 2, name: "Close report · August 2026" })).toBeInTheDocument();
    expect(screen.getByText("Not clear to close")).toBeInTheDocument();
    expect(screen.getByText(/one bank account and two drafts/)).toBeInTheDocument();

    const bank = item(/bank accounts not reconciled through 2026-08-31/i);
    expect(within(bank).getByTestId("checklist-count")).toHaveTextContent("1");
    expect(within(bank).getByText(/Savings/)).toBeInTheDocument();
    expect(bank).toHaveTextContent("never reconciled, 2 unmatched lines this period");

    const held = item(/held review items/i);
    expect(within(held).getByTestId("checklist-count")).toHaveTextContent("1");
    expect(held).toHaveTextContent("no tax code: 1");

    const drafts = item(/draft bills and invoices/i);
    expect(within(drafts).getByTestId("checklist-count")).toHaveTextContent("2");
    expect(drafts).toHaveTextContent("1 bill (120.10 USD) · 1 invoice (300.50 USD)");

    expect(within(item(/trial balance/i)).getByTestId("checklist-count")).toHaveTextContent("Balanced");

    const unusual = item(/unusual movements/i);
    expect(within(unusual).getByTestId("checklist-count")).toHaveTextContent("1");
    expect(unusual).toHaveTextContent("6100 Supplies: 2,100.00 this period vs 100.00 average");
    expect(unusual).toHaveTextContent("do not block the close");

    expect(screen.getByText("5,000.00")).toBeInTheDocument();
    expect(screen.getByText("3,100.00")).toBeInTheDocument();
    expect(screen.getByText("1,900.00")).toBeInTheDocument();
  });

  it("marks a clear period and a requested lock", () => {
    render(
      <CloseReport
        report={report(
          { clear: true, lock_requested: true, summary: "Ready." },
          {
            clear: true,
            blocking: [],
            unreconciled_bank_accounts: { count: 0, accounts_checked: 1, accounts: [] },
            held_review_items: { count: 0, by_reason: {} },
            draft_documents: {
              count: 0,
              bills: { count: 0, totals_by_currency: {} },
              invoices: { count: 0, totals_by_currency: {} }
            }
          }
        )}
      />
    );

    expect(screen.getByText("Clear to close")).toBeInTheDocument();
    expect(screen.queryByText("Not clear to close")).not.toBeInTheDocument();
    expect(screen.getByText(/lock requested/i)).toBeInTheDocument();
    expect(within(item(/held review items/i)).getByTestId("checklist-count")).toHaveTextContent("0");
  });

  it("says when the trial balance is out", () => {
    render(<CloseReport report={report({}, { trial_balance: { balanced: false, difference: "12.5", currency: "USD" } })} />);
    const tb = item(/trial balance/i);
    expect(tb).toHaveTextContent("Out of balance");
    expect(tb).toHaveTextContent("differ by 12.50 USD");
  });

  it("says an empty month with dead intake is held, and names the account with nothing in it", () => {
    render(
      <CloseReport
        report={report({}, {
          blocking: ["intake_not_running"],
          unreconciled_bank_accounts: {
            count: 0,
            accounts_checked: 0,
            accounts: [],
            accounts_without_data_count: 1,
            accounts_without_data: [{ bank_account_id: "ba-1", account_name: "Checking", ledger_account_code: "1100" }]
          },
          intake_health: {
            posted_entries_in_period: 0,
            bank_accounts_without_data: 1,
            period_looks_empty: true,
            problems: [
              { key: "job_never_run", title: "Gmail inbox sweep has never run", detail: "No run has ever been recorded.", href: "/agents/connections" }
            ],
            holds_close: true,
            warning: "2026-08 has no posted entries, and the intake that would have recorded it is not running."
          }
        })}
      />
    );

    expect(item(/bank accounts not reconciled/i)).toHaveTextContent("1 account with nothing to reconcile");
    expect(item(/bank accounts not reconciled/i)).toHaveTextContent("Checking");
    const intake = item(/intake/i);
    expect(within(intake).getByTestId("checklist-count")).toHaveTextContent("1 problem");
    expect(intake).toHaveTextContent("Gmail inbox sweep has never run");
    expect(intake).toHaveTextContent("intake that would have recorded it is not running");
    expect(intake).not.toHaveTextContent("do not block");
  });

  it("reports intake problems on a month with entries without holding it", () => {
    render(
      <CloseReport
        report={report({}, {
          intake_health: {
            posted_entries_in_period: 3,
            bank_accounts_without_data: 0,
            period_looks_empty: false,
            problems: [{ key: "job_never_run", title: "Agent task runner has never run", detail: "No run." }],
            holds_close: false,
            warning: null
          }
        })}
      />
    );

    expect(item(/intake/i)).toHaveTextContent("do not block the close");
  });

  it("leaves the intake section out of reports written before it existed", () => {
    render(<CloseReport report={report()} />);
    expect(screen.queryByRole("listitem", { name: /intake/i })).not.toBeInTheDocument();
  });
});

describe("formatMoneyString", () => {
  it("regroups without rounding or floats", () => {
    expect(formatMoneyString("1234567.890000")).toBe("1,234,567.89");
    expect(formatMoneyString("0.123400")).toBe("0.1234");
    expect(formatMoneyString("-1000")).toBe("-1,000.00");
    expect(formatMoneyString("100.33")).toBe("100.33");
    expect(formatMoneyString(null)).toBe("—");
  });
});

describe("closeReportFrom", () => {
  it("finds the report in a run's output and ignores anything else", () => {
    expect(closeReportFrom({ text: "hi", close_report: report() })?.period.month).toBe("2026-08");
    expect(closeReportFrom({ text: "hi" })).toBeNull();
    expect(closeReportFrom({ close_report: { kind: "something_else" } })).toBeNull();
    expect(closeReportFrom({ close_report: { kind: "month_end_close", checklist: { clear: true } } })).toBeNull();
    expect(closeReportFrom(null)).toBeNull();
  });
});

describe("AgentRunTrace with a close report", () => {
  function run(overrides: Partial<AgentRunDetail> = {}): AgentRunDetail {
    return {
      id: RUN_ID,
      agent_key: "month_end_close",
      agent_name: "Month-end close",
      version_number: 1,
      status: "completed",
      trigger_type: "task",
      started_at: "2026-09-01T10:00:00Z",
      completed_at: "2026-09-01T10:00:05Z",
      cost_amount: "0.100000",
      token_usage: { input_tokens: 1000, output_tokens: 100 },
      input: { request: { month: "2026-08" } },
      output: { text: "Not ready.", close_report: report() },
      steps: [
        {
          id: "s1",
          step_number: 1,
          step_type: "tool_call",
          status: "completed",
          tool_key: "close.checklist",
          input: {},
          output: { clear: false }
        }
      ],
      ...overrides
    };
  }

  function renderRun(detail: AgentRunDetail) {
    const get = vi.fn().mockResolvedValue({ data: detail });
    const api = { get, put: vi.fn(), patch: vi.fn() } satisfies AgentsClient;
    render(<AgentRunTrace businessId={BUSINESS} businessLabel="First Business" runId={RUN_ID} client={api} navigate={vi.fn()} />);
  }

  it("renders the checklist above the raw steps", async () => {
    renderRun(run());

    const closeHeading = await screen.findByRole("heading", { level: 2, name: "Close report · August 2026" });
    const stepsHeading = screen.getByRole("heading", { level: 2, name: "Steps" });
    expect(closeHeading.compareDocumentPosition(stepsHeading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByText("close.checklist")).toBeInTheDocument();
  });

  it("shows no close report for other agents or runs without one", async () => {
    renderRun(run({ agent_key: "accounting", agent_name: "Accounting agent" }));
    expect(await screen.findByRole("heading", { level: 2, name: "Steps" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /close report/i })).not.toBeInTheDocument();
  });

  it("shows no close report when the output has none", async () => {
    renderRun(run({ output: { text: "The model failed." } }));
    expect(await screen.findByRole("heading", { level: 2, name: "Steps" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /close report/i })).not.toBeInTheDocument();
  });
});
