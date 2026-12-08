import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AgentRoster } from "@/components/agents/AgentRoster";
import type { AgentsClient, AgentSummary, AiBudget } from "@/lib/agents";

const BUSINESS = "11111111-2222-4333-8444-555555555555";

function agent(overrides: Partial<AgentSummary> = {}): AgentSummary {
  return {
    agent_key: "gmail_classifier",
    name: "Gmail classifier",
    description: "Sorts inbound mail into bills and receipts",
    status: "active",
    risk_ceiling: "medium",
    model_name: "claude-haiku-4-5",
    version_number: 3,
    runs_30d: 12,
    failed_30d: 2,
    cost_30d: "0.184200",
    last_run_at: "2026-09-18T14:05:00Z",
    ...overrides
  };
}

const BUDGET: AiBudget = { monthly_cap: "50.00", spent_this_month: "12.50", currency: "USD" };

function client({
  agents = [agent()],
  budget = BUDGET,
  agentsError,
  budgetError
}: {
  agents?: AgentSummary[];
  budget?: AiBudget;
  agentsError?: unknown;
  budgetError?: unknown;
} = {}) {
  const get = vi.fn().mockImplementation((path: string) => {
    if (path.endsWith("/ai-budget")) return budgetError ? Promise.reject(budgetError) : Promise.resolve({ data: budget });
    if (path.endsWith("/agents")) return agentsError ? Promise.reject(agentsError) : Promise.resolve({ data: agents });
    return Promise.reject(new Error(`unexpected ${path}`));
  });
  return { get, put: vi.fn(), patch: vi.fn() } satisfies AgentsClient;
}

function renderRoster(api = client(), businessId = BUSINESS) {
  const navigate = vi.fn();
  render(<AgentRoster businessId={businessId} businessLabel="First Business" client={api} navigate={navigate} />);
  return { api, navigate };
}

describe("AgentRoster", () => {
  it("renders each agent from the API with its real numbers", async () => {
    const { api } = renderRoster();

    expect(await screen.findByRole("heading", { name: "Gmail classifier" })).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith(`/v1/businesses/${BUSINESS}/agents`);
    expect(screen.getByText("Sorts inbound mail into bills and receipts")).toBeInTheDocument();
    expect(screen.getByText("claude-haiku-4-5")).toBeInTheDocument();
    expect(screen.getByText(/v3/)).toBeInTheDocument();
    expect(screen.getByText("active")).toBeInTheDocument();
    expect(screen.getByText("medium")).toBeInTheDocument();
    expect(screen.getByText("12")).toBeInTheDocument();
    expect(screen.getByText("2")).toBeInTheDocument();
    expect(screen.getByText("$0.1842")).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("invents nothing — the old mockup's numbers are gone and a never-run agent says so", async () => {
    renderRoster(client({ agents: [agent({ runs_30d: 0, failed_30d: 0, cost_30d: "0", last_run_at: null })] }));

    expect(await screen.findByText("Never run")).toBeInTheDocument();
    expect(screen.queryByText("47")).not.toBeInTheDocument();
    expect(screen.queryByText("2h ago")).not.toBeInTheDocument();
    expect(screen.queryByText("claude-sonnet-4")).not.toBeInTheDocument();
    expect(screen.queryByText(/Gmail Bill Classifier/)).not.toBeInTheDocument();
  });

  it("shows paused agents as paused", async () => {
    renderRoster(client({ agents: [agent({ status: "paused" })] }));
    expect(await screen.findByText("paused")).toBeInTheDocument();
  });

  it("shows an empty state when the business has no agents", async () => {
    renderRoster(client({ agents: [] }));
    expect(await screen.findByText(/no agents in this business yet/i)).toBeInTheDocument();
  });

  it("shows the server's error and retries", async () => {
    const api = client({ agentsError: { detail: "The agents service is down." } });
    renderRoster(api);

    expect(await screen.findByText("The agents service is down.")).toBeInTheDocument();
    const calls = api.get.mock.calls.filter(([path]) => String(path).endsWith("/agents")).length;
    fireEvent.click(screen.getByRole("button", { name: /retry loading agents/i }));
    await waitFor(() =>
      expect(api.get.mock.calls.filter(([path]) => String(path).endsWith("/agents")).length).toBe(calls + 1)
    );
  });

  it("shows this month's AI spend against the cap", async () => {
    renderRoster();
    const budget = await screen.findByRole("region", { name: "AI budget" });
    expect(await within(budget).findByText("$12.50")).toBeInTheDocument();
    expect(within(budget).getByText(/of \$50\.00 cap/)).toBeInTheDocument();
    expect(within(budget).getByRole("progressbar", { name: /AI spend/i })).toHaveAttribute("value", "25");
  });

  it("says when the cap has been reached", async () => {
    renderRoster(client({ budget: { monthly_cap: "50.00", spent_this_month: "50.00" } }));
    expect(await screen.findByText(/the cap is reached/i)).toBeInTheDocument();
  });

  it("keeps the roster usable when the budget cannot load", async () => {
    renderRoster(client({ budgetError: { detail: "Budget unavailable" } }));
    expect(await screen.findByText(/could not load the ai budget: budget unavailable/i)).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Gmail classifier" })).toBeInTheDocument();
  });

  it("opens an agent's detail page", async () => {
    const { navigate } = renderRoster();
    fireEvent.click(await screen.findByRole("button", { name: "Open Gmail classifier" }));
    expect(navigate).toHaveBeenCalledWith("/agents/gmail_classifier", BUSINESS);
  });

  it("asks for one business instead of fetching across all", () => {
    const api = client();
    renderRoster(api, "all");
    expect(screen.getByRole("heading", { level: 1, name: "Agent Roster" })).toBeInTheDocument();
    expect(screen.getByText(/choose one business/i)).toBeInTheDocument();
    expect(api.get).not.toHaveBeenCalled();
  });
});
