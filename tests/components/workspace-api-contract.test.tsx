import { render, screen } from "@testing-library/react";
import type { ComponentType } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import AmoebaApp from "@/components/AmoebaApp";
import { ApiClientProvider } from "@/components/ApiClientProvider";
import { createApiClient } from "@/lib/api";

const replace = vi.fn();
const push = vi.fn();

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({ push, replace }),
  useSearchParams: () => new URLSearchParams("business_id=all")
}));

const business = {
  id: "10000000-0000-0000-0000-000000000001",
  legal_name: "Contract Business LLC",
  display_name: "Contract Business",
  slug: "contract-business",
  business_type: "services",
  country_code: "US",
  timezone: "America/New_York",
  base_currency: "USD",
  status: "active"
};

const workspace = {
  scope: { business_id: "all", business_count: 1 },
  businesses: [business],
  metrics: { products: 7, orders: 3, open_invoices: 2, pending_approvals: 1 },
  recent_orders: [
    {
      id: "12000000-0000-0000-0000-000000000001",
      business_id: business.id,
      order_number: "ORD-CONTRACT-100",
      status: "draft",
      order_date: "2026-07-31T12:00:00Z",
      currency: "USD",
      total: "125.50"
    }
  ],
  pending_approvals: [],
  recent_activity: []
};

/** The home screen's own payload, which is the briefing rather than the rollup. */
const briefing = {
  scope: { business_id: "all", business_count: 1 },
  businesses: [business],
  generated_at: "2026-07-31T12:00:00Z",
  needs_you: {
    items: [
      {
        key: "bills_overdue",
        business_id: business.id,
        business_name: business.display_name,
        title: "1 overdue bill",
        detail: "Past the date you agreed to pay it.",
        count: 1,
        amounts: [{ currency: "USD", amount: "125.500000", count: 1 }],
        oldest_at: null,
        oldest_on: "2026-06-30",
        severity: "high",
        href: "/bills",
        actionable: true,
        blocked_reason: null
      }
    ],
    total: 1,
    actionable: 1,
    approvals: []
  },
  since_last_seen: {
    first_visit: true,
    window_start: null,
    window_end: "2026-07-31T12:00:00Z",
    quiet: false,
    events: []
  },
  money: []
};

const TestApp = AmoebaApp as ComponentType<{ initialView: string }>;

describe("workspace API HTTP contract", () => {
  beforeEach(() => {
    replace.mockReset();
    push.mockReset();
    window.history.replaceState({}, "", "/?business_id=all");
  });

  it("renders server data returned through intercepted authenticated API requests", async () => {
    const requests: Request[] = [];
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = new Request(input, init);
      requests.push(request);
      const path = new URL(request.url).pathname + new URL(request.url).search;
      const bodies: Record<string, unknown> = {
        "/v1/me": {
          data: {
            id: "00000000-0000-0000-0000-000000000001",
            display_name: "Contract Owner"
          }
        },
        "/v1/me/businesses": {
          data: [{ membership_id: "11000000-0000-0000-0000-000000000001", business }]
        },
        "/v1/workspace/home?business_id=all": { data: workspace },
        "/v1/workspace/briefing?business_id=all": { data: briefing }
      };
      return new Response(JSON.stringify(bodies[path]), {
        status: bodies[path] ? 200 : 404,
        headers: { "content-type": "application/json" }
      });
    });
    const apiClient = createApiClient({
      apiUrl: "https://api.example.test",
      getSession: async () => ({ access_token: "test-access-token" }),
      fetcher,
      createRequestId: () => "req_contract_123"
    });

    render(
      <ApiClientProvider client={apiClient}>
        <TestApp initialView="home" />
      </ApiClientProvider>
    );

    expect(await screen.findByText("Contract Owner")).toBeInTheDocument();
    expect(await screen.findByText("1 overdue bill")).toBeInTheDocument();
    // Sorted, not in order: the briefing is fetched by the home screen itself
    // and the rollup by the shell around it, so which of the two reaches the
    // network first is a React effect-ordering detail and not a contract.
    // Sorting still fails on an extra request, which is what this asserts.
    expect(
      requests
        .map((request) => new URL(request.url).pathname + new URL(request.url).search)
        .sort()
    ).toEqual([
      "/v1/me",
      "/v1/me/businesses",
      "/v1/workspace/briefing?business_id=all",
      "/v1/workspace/home?business_id=all"
    ]);
    for (const request of requests) {
      expect(request.headers.get("authorization")).toBe("Bearer test-access-token");
      expect(request.headers.get("x-request-id")).toBe("req_contract_123");
    }
  });
});
