import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AgentRunTrace } from "@/components/agents/AgentRunTrace";
import type { AgentRunDetail, AgentsClient } from "@/lib/agents";

const BUSINESS = "11111111-2222-4333-8444-555555555555";
const RUN_ID = "7a0e0000-0000-0000-0000-000000000001";

function trace(overrides: Partial<AgentRunDetail> = {}): AgentRunDetail {
  return {
    id: RUN_ID,
    agent_key: "accounting",
    agent_name: "Accounting agent",
    version_number: 4,
    status: "awaiting_approval",
    trigger_type: "manual",
    started_at: "2026-09-18T10:00:00Z",
    completed_at: "2026-09-18T10:00:02.500Z",
    cost_amount: "0.042000",
    token_usage: { input_tokens: 2000, output_tokens: 500 },
    input: { question: "Reconcile August" },
    output: null,
    // Out of order on purpose: the trace must sort by step_number.
    steps: [
      {
        id: "s2",
        step_number: 2,
        step_type: "tool_call",
        status: "awaiting_approval",
        tool_key: "email.send",
        input: { to: "vendor@example.com", subject: "Payment" },
        output: null,
        approval_request_id: "ar-1"
      },
      {
        id: "s1",
        step_number: 1,
        step_type: "tool_call",
        status: "completed",
        tool_key: "search.records",
        input: { query: "August bills" },
        output: { count: 3 }
      },
      {
        id: "s3",
        step_number: 3,
        step_type: "model_call",
        status: "failed",
        error: { message: "Tool refused: above ceiling" }
      }
    ],
    ...overrides
  };
}

function client(result: AgentRunDetail | Error = trace()) {
  const get = vi.fn().mockImplementation((path: string) => {
    if (path === `/v1/businesses/${BUSINESS}/agent-runs/${RUN_ID}`) {
      return result instanceof Error ? Promise.reject(result) : Promise.resolve({ data: result });
    }
    return Promise.reject(new Error(`unexpected ${path}`));
  });
  return { get, put: vi.fn(), patch: vi.fn() } satisfies AgentsClient;
}

function renderTrace(api = client()) {
  const navigate = vi.fn();
  render(<AgentRunTrace businessId={BUSINESS} businessLabel="First Business" runId={RUN_ID} client={api} navigate={navigate} />);
  return { api, navigate };
}

describe("AgentRunTrace", () => {
  it("shows the run header from the API", async () => {
    renderTrace();

    expect(await screen.findByRole("heading", { level: 1, name: "Accounting agent run" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByText("manual")).toBeInTheDocument();
    expect(screen.getByText("2,500 (2,000 in · 500 out)")).toBeInTheDocument();
    expect(screen.getByText("$0.042")).toBeInTheDocument();
    expect(screen.getByText("2.5 s")).toBeInTheDocument();
  });

  it("lists steps in order with collapsible JSON and errors", async () => {
    renderTrace();

    const steps = await screen.findAllByRole("listitem");
    expect(steps).toHaveLength(3);
    expect(within(steps[0]).getByText("search.records")).toBeInTheDocument();
    expect(within(steps[1]).getByText("email.send")).toBeInTheDocument();
    expect(within(steps[2]).getByText("Tool refused: above ceiling")).toBeInTheDocument();

    const output = within(steps[0]).getByText("Output").closest("details");
    expect(output).not.toHaveAttribute("open");
    expect(output?.textContent).toContain('"count": 3');
  });

  it("links a step awaiting approval to the Approval Center", async () => {
    const { navigate } = renderTrace();

    const steps = await screen.findAllByRole("listitem");
    expect(within(steps[1]).getByText("awaiting approval")).toBeInTheDocument();
    expect(within(steps[0]).queryByRole("button", { name: /approval center/i })).not.toBeInTheDocument();

    fireEvent.click(within(steps[1]).getByRole("button", { name: "Review in Approval Center" }));
    expect(navigate).toHaveBeenCalledWith("/approvals/approval_request/ar-1", BUSINESS);
  });

  it("explains a run stopped by the AI budget", async () => {
    renderTrace(client(trace({ status: "budget_exceeded", steps: [] })));

    expect(await screen.findByText("budget exceeded")).toBeInTheDocument();
    expect(screen.getByText(/monthly AI budget/i)).toBeInTheDocument();
    expect(screen.getByText(/no steps were recorded/i)).toBeInTheDocument();
  });

  it("shows an error when the run cannot load", async () => {
    renderTrace(client(new Error("Run not found")));
    expect(await screen.findByText("Run not found")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /retry loading run/i })).toBeInTheDocument();
  });

  it("goes back to the agent that ran", async () => {
    const { navigate } = renderTrace();
    fireEvent.click(await screen.findByRole("button", { name: "Back to agent" }));
    expect(navigate).toHaveBeenCalledWith("/agents/accounting", BUSINESS);
  });
});
