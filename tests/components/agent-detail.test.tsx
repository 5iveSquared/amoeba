import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AgentDetail } from "@/components/agents/AgentDetail";
import { ApiProblemError } from "@/lib/api";
import type { AgentDetail as AgentDetailRecord, AgentRunSummary, AgentsClient } from "@/lib/agents";

const BUSINESS = "11111111-2222-4333-8444-555555555555";
const AGENT_PATH = `/v1/businesses/${BUSINESS}/agents/accounting`;

function detail(overrides: Partial<AgentDetailRecord> = {}): AgentDetailRecord {
  return {
    agent_key: "accounting",
    name: "Accounting agent",
    description: "Proposes journal entries for review",
    status: "active",
    risk_ceiling: "medium",
    model_name: "claude-opus-5",
    version_number: 4,
    runs_30d: 9,
    failed_30d: 1,
    cost_30d: "2.500000",
    last_run_at: "2026-09-18T10:00:00Z",
    active_version: {
      version_number: 4,
      model_provider: "anthropic",
      model_name: "claude-opus-5",
      system_prompt: "You are the accounting agent. Propose, never post.",
      created_at: "2026-09-01T00:00:00Z"
    },
    grants: [
      { tool_key: "search.records", name: "Search records", risk_level: "low", max_risk_level: "low", enabled: true },
      { tool_key: "journal.propose", name: "Propose journal entry", risk_level: "medium", max_risk_level: "medium", enabled: true }
    ],
    available_tools: [
      { tool_key: "search.records", name: "Search records", risk_level: "low" },
      { tool_key: "journal.propose", name: "Propose journal entry", risk_level: "medium" },
      { tool_key: "email.send", name: "Send email", risk_level: "high" },
      { tool_key: "bank.transfer", name: "Transfer funds", risk_level: "prohibited" }
    ],
    ...overrides
  };
}

function run(id: string, overrides: Partial<AgentRunSummary> = {}): AgentRunSummary {
  return {
    id,
    agent_key: "accounting",
    status: "completed",
    trigger_type: "manual",
    started_at: "2026-09-18T10:00:00Z",
    completed_at: "2026-09-18T10:00:04Z",
    cost_amount: "0.031000",
    token_usage: { input_tokens: 1200, output_tokens: 300 },
    ...overrides
  };
}

function client({
  agent = detail(),
  runs = [run("run-1")],
  olderRuns = [] as AgentRunSummary[],
  nextBefore = null as string | null,
  patch = vi.fn().mockResolvedValue({ data: {} }),
  put = vi.fn().mockResolvedValue({ data: {} }),
  agentError
}: {
  agent?: AgentDetailRecord;
  runs?: AgentRunSummary[];
  olderRuns?: AgentRunSummary[];
  nextBefore?: string | null;
  patch?: ReturnType<typeof vi.fn>;
  put?: ReturnType<typeof vi.fn>;
  agentError?: unknown;
} = {}) {
  const get = vi.fn().mockImplementation((path: string) => {
    if (path === AGENT_PATH) return agentError ? Promise.reject(agentError) : Promise.resolve({ data: agent });
    if (path.startsWith(`${AGENT_PATH}/runs?`)) {
      if (path.includes("before=")) return Promise.resolve({ data: { items: olderRuns, next_before: null } });
      return Promise.resolve({ data: { items: runs, next_before: nextBefore } });
    }
    return Promise.reject(new Error(`unexpected ${path}`));
  });
  return { get, put, patch } satisfies AgentsClient;
}

function renderDetail(api = client()) {
  const navigate = vi.fn();
  render(
    <AgentDetail businessId={BUSINESS} businessLabel="First Business" agentKey="accounting" client={api} navigate={navigate} />
  );
  return { api, navigate };
}

function forbidden() {
  return new ApiProblemError({
    type: "about:blank",
    status: 403,
    title: "Forbidden",
    detail: "Missing permission agents.configure."
  });
}

describe("AgentDetail", () => {
  it("shows the active version, grants and recent runs from the API", async () => {
    renderDetail();

    expect(await screen.findByRole("heading", { level: 1, name: "Accounting agent" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByText("anthropic · claude-opus-5")).toBeInTheDocument();
    expect(screen.getByText("v4")).toBeInTheDocument();
    // The prompt is read-only and collapsed behind a disclosure.
    const prompt = screen.getByText("You are the accounting agent. Propose, never post.");
    expect(prompt.closest("details")).not.toHaveAttribute("open");
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();

    expect(screen.getByText("Search records")).toBeInTheDocument();
    expect(screen.getByText("Propose journal entry")).toBeInTheDocument();

    expect(await screen.findByText("1,500")).toBeInTheDocument();
    expect(screen.getByText("$0.031")).toBeInTheDocument();
    expect(screen.getByText("4.0 s")).toBeInTheDocument();
  });

  it("says when the agent has never run", async () => {
    renderDetail(client({ runs: [] }));
    expect(await screen.findByText(/has not run yet/i)).toBeInTheDocument();
  });

  it("shows an error when the agent cannot load", async () => {
    renderDetail(client({ agentError: { detail: "No agent with that key." } }));
    expect(await screen.findByText("No agent with that key.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /retry loading agent/i })).toBeInTheDocument();
  });

  it("pauses the agent with a PATCH", async () => {
    const patch = vi.fn().mockResolvedValue({ data: { status: "paused" } });
    renderDetail(client({ patch }));

    fireEvent.click(await screen.findByRole("button", { name: "Pause agent" }));

    await waitFor(() => expect(patch).toHaveBeenCalledTimes(1));
    expect(patch).toHaveBeenCalledWith(AGENT_PATH, { status: "paused" });
    expect(await screen.findByRole("button", { name: "Resume agent" })).toBeInTheDocument();
  });

  it("changes the risk ceiling with a PATCH", async () => {
    const patch = vi.fn().mockResolvedValue({ data: { risk_ceiling: "low" } });
    renderDetail(client({ patch }));

    fireEvent.change(await screen.findByLabelText("Risk ceiling"), { target: { value: "low" } });
    fireEvent.click(screen.getByRole("button", { name: "Save risk ceiling" }));

    await waitFor(() => expect(patch).toHaveBeenCalledWith(AGENT_PATH, { risk_ceiling: "low" }));
  });

  it("sends the full declarative set of grants on save", async () => {
    const put = vi.fn().mockResolvedValue({ data: {} });
    const api = client({ put });
    renderDetail(api);

    fireEvent.click(await screen.findByRole("button", { name: "Edit grants" }));
    // Add one, drop one: the request must carry every grant that should exist.
    fireEvent.click(screen.getByRole("checkbox", { name: "Grant Send email" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Grant Search records" }));
    fireEvent.click(screen.getByRole("button", { name: "Save grants" }));

    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    expect(put.mock.calls[0][0]).toBe(`${AGENT_PATH}/grants`);
    const body = put.mock.calls[0][1] as { grants: { tool_key: string; max_risk_level: string }[] };
    expect([...body.grants].sort((a, b) => a.tool_key.localeCompare(b.tool_key))).toEqual([
      { tool_key: "email.send", max_risk_level: "high" },
      { tool_key: "journal.propose", max_risk_level: "medium" }
    ]);
    // Reloads what the server now holds.
    await waitFor(() => expect(api.get.mock.calls.filter(([p]) => p === AGENT_PATH).length).toBe(2));
  });

  it("will not let a prohibited tool be granted", async () => {
    renderDetail();
    fireEvent.click(await screen.findByRole("button", { name: "Edit grants" }));
    expect(screen.getByRole("checkbox", { name: "Grant Transfer funds" })).toBeDisabled();
  });

  it("turns read-only with the server's words on a 403", async () => {
    const patch = vi.fn().mockRejectedValue(forbidden());
    renderDetail(client({ patch }));

    fireEvent.click(await screen.findByRole("button", { name: "Pause agent" }));

    expect(await screen.findAllByText("Missing permission agents.configure.")).not.toHaveLength(0);
    expect(screen.getByText(/this screen is read-only for you/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pause agent" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit grants" })).not.toBeInTheDocument();
  });

  it("hides configuration when the server says the caller cannot configure", async () => {
    renderDetail(client({ agent: detail({ can_configure: false }) }));
    await screen.findByRole("heading", { level: 1, name: "Accounting agent" });
    expect(screen.queryByRole("button", { name: "Pause agent" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit grants" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Risk ceiling")).not.toBeInTheDocument();
  });

  it("pages to older runs with `before`", async () => {
    const api = client({
      runs: [run("run-2", { started_at: "2026-09-18T12:00:00Z", completed_at: null })],
      nextBefore: "2026-09-18T12:00:00Z",
      olderRuns: [run("run-1", { status: "failed", trigger_type: "schedule" })]
    });
    renderDetail(api);

    fireEvent.click(await screen.findByRole("button", { name: "Load older runs" }));

    expect(await screen.findByText("schedule")).toBeInTheDocument();
    const olderCall = api.get.mock.calls.map(([p]) => String(p)).find((p) => p.includes("before="));
    expect(olderCall).toContain(`before=${encodeURIComponent("2026-09-18T12:00:00Z")}`);
    expect(screen.queryByRole("button", { name: "Load older runs" })).not.toBeInTheDocument();
  });

  it("opens a run's trace", async () => {
    const { navigate } = renderDetail();
    const openButtons = await screen.findAllByRole("button", { name: /open run from/i });
    fireEvent.click(openButtons[0]);
    expect(navigate).toHaveBeenCalledWith("/agents/runs/run-1", BUSINESS);
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });
});
