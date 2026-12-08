import { render, screen } from "@testing-library/react";
import type { ComponentType } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AmoebaApp from "@/components/AmoebaApp";
import { SessionProvider } from "@/components/SessionProvider";

// Routing only: AmoebaApp must send /agents, /agents/roster, /agents/<key> and
// /agents/runs/<id> to the real agent screens (the Approval Center links to
// the last). The screens themselves are covered in their own test files.

let pathname = "/agents";

vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(window.location.search)
}));

const BUSINESS = "10000000-0000-0000-0000-000000000001";
const RUN_ID = "7a0e0000-0000-0000-0000-000000000001";

const business = {
  id: BUSINESS,
  legal_name: "First Business LLC",
  display_name: "First Business",
  slug: "first-business",
  country_code: "US",
  timezone: "America/New_York",
  base_currency: "USD",
  status: "active"
};

const summary = {
  agent_key: "accounting",
  name: "Accounting agent",
  description: null,
  status: "active",
  risk_ceiling: "medium",
  model_name: "claude-opus-5",
  version_number: 1,
  runs_30d: 0,
  failed_30d: 0,
  cost_30d: "0",
  last_run_at: null
};

function apiClient() {
  return {
    get: vi.fn(async (path: string) => {
      if (path === "/v1/me") return { data: { id: "p-1", display_name: "Owner" } };
      if (path === "/v1/me/businesses") return { data: [{ membership_id: "m-1", business }] };
      if (path.startsWith("/v1/workspace/home")) {
        return {
          data: {
            scope: { business_id: BUSINESS, business_count: 1 },
            businesses: [business],
            metrics: { products: 0, orders: 0, open_invoices: 0, pending_approvals: 0 },
            recent_orders: [],
            pending_approvals: [],
            recent_activity: []
          }
        };
      }
      if (path === `/v1/businesses/${BUSINESS}/agents`) return { data: [summary] };
      if (path === `/v1/businesses/${BUSINESS}/ai-budget`) return { data: { monthly_cap: "50.00", spent_this_month: "0.00" } };
      if (path === `/v1/businesses/${BUSINESS}/agents/accounting`) {
        return { data: { ...summary, active_version: null, grants: [] } };
      }
      if (path.startsWith(`/v1/businesses/${BUSINESS}/agents/accounting/runs?`)) return { data: [] };
      if (path === `/v1/businesses/${BUSINESS}/agent-runs/${RUN_ID}`) {
        return {
          data: {
            id: RUN_ID,
            agent_key: "accounting",
            agent_name: "Accounting agent",
            status: "completed",
            trigger_type: "manual",
            steps: []
          }
        };
      }
      if (path.startsWith(`/v1/businesses/${BUSINESS}/agent-tasks?`)) {
        return { data: { items: [], next_before: null, can_cancel: true } };
      }
      if (path === "/v1/setup") {
        return { data: [{ key: "anthropic_api_key", source: "environment", configured: true, hint: null, secret: true }] };
      }
      throw new Error(`Unexpected path: ${path}`);
    })
  };
}

function sessionClient() {
  return {
    auth: {
      getSession: async () => ({ data: { session: { access_token: "t", user: { id: "u" } } } }),
      onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
      signOut: async () => ({ error: null })
    }
  };
}

const App = AmoebaApp as unknown as ComponentType<{ initialView: string; apiClient: ReturnType<typeof apiClient> }>;

function renderAt(path: string) {
  pathname = path;
  window.history.replaceState({}, "", `${path}?business_id=${BUSINESS}`);
  render(
    <SessionProvider client={sessionClient() as never}>
      <App initialView="agents" apiClient={apiClient()} />
    </SessionProvider>
  );
}

describe("agent routes", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/");
  });

  it.each(["/agents", "/agents/roster"])("%s renders the real roster, not a preview", async (path) => {
    renderAt(path);
    expect(await screen.findByRole("heading", { level: 1, name: "Agent Roster" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Accounting agent" })).toBeInTheDocument();
    expect(screen.queryByText("Preview · Read-only")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run agent" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("/agents/<agent_key> renders the agent's detail", async () => {
    renderAt("/agents/accounting");
    expect(await screen.findByRole("heading", { level: 1, name: "Accounting agent" })).toBeInTheDocument();
    expect(await screen.findByText(/has not run yet/i)).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("/agents/tasks renders the task queue", async () => {
    renderAt("/agents/tasks");
    expect(await screen.findByRole("heading", { level: 1, name: "Agent Tasks" })).toBeInTheDocument();
    expect(await screen.findByText("No agent tasks yet")).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("/agents/runs/<run_id> renders the run trace", async () => {
    renderAt(`/agents/runs/${RUN_ID}`);
    expect(await screen.findByRole("heading", { level: 1, name: "Accounting agent run" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("/agents/keys reads the key's status from Setup and shows no key or form", async () => {
    renderAt("/agents/keys");
    expect(await screen.findByRole("heading", { level: 1, name: "API Keys" })).toBeInTheDocument();
    expect(await screen.findByText("Set in environment")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open Setup" })).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/sk-ant|••••/);
    expect(screen.queryByText("OpenAI")).not.toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/sk-/)).not.toBeInTheDocument();
  });
});
