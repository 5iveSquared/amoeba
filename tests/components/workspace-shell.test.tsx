import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ComponentType } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { STORAGE_KEY } from "@/lib/nav-order";
import AmoebaApp from "@/components/AmoebaApp";
import { SessionProvider } from "@/components/SessionProvider";
import { ApiProblemError } from "@/lib/api";

const replace = vi.fn();
const push = vi.fn();
let pathname = "/";

vi.mock("next/navigation", async () => {
  const React = await import("react");
  return {
    usePathname: () => pathname,
    useRouter: () => ({ push, replace }),
    useSearchParams: () => {
      const search = React.useSyncExternalStore(
        (notify) => {
          window.addEventListener("popstate", notify);
          return () => window.removeEventListener("popstate", notify);
        },
        () => window.location.search,
        () => ""
      );
      return new URLSearchParams(search);
    }
  };
});

const FIRST_ID = "10000000-0000-0000-0000-000000000001";
const SECOND_ID = "20000000-0000-0000-0000-000000000002";

const firstBusiness = {
  id: FIRST_ID,
  legal_name: "First Business LLC",
  display_name: "First Business",
  slug: "first-business",
  business_type: "services",
  country_code: "US",
  timezone: "America/New_York",
  base_currency: "USD",
  status: "active"
};

const secondBusiness = {
  id: SECOND_ID,
  legal_name: "Second Business LLC",
  display_name: "Second Business",
  slug: "second-business",
  business_type: "retail",
  country_code: "US",
  timezone: "America/Chicago",
  base_currency: "USD",
  status: "active"
};

const memberships = [
  { membership_id: "11000000-0000-0000-0000-000000000001", business: firstBusiness },
  { membership_id: "22000000-0000-0000-0000-000000000002", business: secondBusiness }
];

function workspaceHome(businessId: "all" | string = "all") {
  const businesses = businessId === SECOND_ID ? [secondBusiness] : businessId === FIRST_ID ? [firstBusiness] : [firstBusiness, secondBusiness];
  return {
    scope: { business_id: businessId, business_count: businesses.length },
    businesses,
    metrics: { products: 7, orders: 3, open_invoices: 2, pending_approvals: 1 },
    recent_orders: [
      {
        id: "12000000-0000-0000-0000-000000000001",
        business_id: businesses[0].id,
        order_number: "ORD-REAL-100",
        status: "draft",
        order_date: "2026-07-31T12:00:00Z",
        currency: "USD",
        total: "125.50"
      }
    ],
    pending_approvals: [
      {
        id: "13000000-0000-0000-0000-000000000001",
        business_id: businesses[0].id,
        resource_type: "invoice",
        action_key: "send",
        risk_level: "medium",
        created_at: "2026-07-31T12:00:00Z"
      }
    ],
    recent_activity: [
      {
        id: "14000000-0000-0000-0000-000000000001",
        business_id: businesses[0].id,
        occurred_at: "2026-07-31T12:00:00Z",
        actor_type: "user",
        action_key: "order.created",
        resource_type: "order",
        risk_level: "low"
      }
    ]
  };
}

/** What `GET /v1/workspace/briefing` answers: the body of the home screen. */
function workspaceBriefing(businessId: "all" | string = "all") {
  const businesses =
    businessId === SECOND_ID
      ? [secondBusiness]
      : businessId === FIRST_ID
        ? [firstBusiness]
        : [firstBusiness, secondBusiness];
  const business = businesses[0];
  return {
    scope: { business_id: businessId, business_count: businesses.length },
    businesses,
    generated_at: "2026-07-31T12:00:00Z",
    needs_you: {
      items: [
        {
          key: "invoices_overdue",
          business_id: business.id,
          business_name: business.display_name,
          title: "1 overdue invoice",
          detail: "Issued, past its due date, and still owed to you.",
          count: 1,
          amounts: [{ currency: "USD", amount: "100.000000", count: 1 }],
          oldest_at: null,
          oldest_on: "2026-06-30",
          severity: "high",
          href: "/invoices",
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
}

function workspaceInvoices(businessId: "all" | string = "all") {
  const business = businessId === SECOND_ID ? secondBusiness : firstBusiness;
  return [
    {
      id: "15000000-0000-0000-0000-000000000001",
      business_id: business.id,
      business_name: business.display_name,
      invoice_number: "INV-REAL-100",
      customer_name: "Acme Corp",
      status: "posted",
      issue_date: "2026-07-31",
      due_date: "2026-08-30",
      currency: "USD",
      total: "125.50",
      amount_paid: "25.50",
      amount_due: "100.00"
    }
  ];
}

function workspaceOrders(businessId: "all" | string = "all") {
  const business = businessId === SECOND_ID ? secondBusiness : firstBusiness;
  return [
    {
      id: "12000000-0000-0000-0000-000000000001",
      business_id: business.id,
      business_name: business.display_name,
      order_number: "ORD-REAL-100",
      customer_name: "Acme Corp",
      status: "draft",
      order_date: "2026-07-31T12:00:00Z",
      currency: "USD",
      total: "125.50"
    }
  ];
}

function invoiceDetail(businessId: string) {
  return {
    id: "invoice-123",
    business_id: businessId,
    invoice_number: "INV-REAL-100",
    customer_name: "Acme Corp",
    status: "posted",
    issue_date: "2026-07-31",
    due_date: "2026-08-30",
    currency: "USD",
    subtotal: "125.50",
    discount_total: "0.00",
    tax_total: "0.00",
    total: "125.50",
    amount_paid: "25.50",
    amount_due: "100.00",
    lines: [],
    version: 1
  };
}

function profitAndLoss() {
  return {
    business_id: FIRST_ID,
    date_from: "2026-01-01",
    date_to: "2026-12-31",
    currency: "USD",
    income: {
      total: "1000.00",
      lines: [{ account_code: "4000", name: "Product Sales", amount: "1000.00" }]
    },
    expenses: {
      total: "400.00",
      lines: [{ account_code: "5000", name: "Cost of Goods Sold", amount: "400.00" }]
    },
    net_profit: "600.00"
  };
}

type GetResult = { data: unknown };
type ApiClient = { get: (path: string) => Promise<GetResult> };
const AppUnderTest = AmoebaApp as ComponentType<{ initialView: string; apiClient: ApiClient }>;

// Settings → Account reads `useSession()` for its sign-out control (PRD:130),
// so the shell must be mounted inside a SessionProvider or the /settings route
// throws instead of rendering.
const signOut = vi.fn(async () => ({ error: null }));

function sessionClient() {
  return {
    auth: {
      getSession: async () => ({
        data: { session: { access_token: "supabase-access-token", user: { id: "user-1" } } }
      }),
      onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
      signOut
    }
  };
}

function TestApp(props: { initialView: string; apiClient: ApiClient }) {
  return (
    <SessionProvider client={sessionClient()}>
      <AppUnderTest {...props} />
    </SessionProvider>
  );
}

function successClient() {
  return {
    get: vi.fn(async (path: string) => {
      if (path === "/v1/me") {
        return {
          data: {
            id: "00000000-0000-0000-0000-000000000001",
            email: "owner@example.com",
            display_name: "Server Owner"
          }
        };
      }
      if (path === "/v1/me/businesses") return { data: memberships };
      if (path === "/v1/workspace/home?business_id=all") return { data: workspaceHome() };
      if (path === `/v1/workspace/home?business_id=${FIRST_ID}`) {
        return { data: workspaceHome(FIRST_ID) };
      }
      if (path === `/v1/workspace/home?business_id=${SECOND_ID}`) {
        return { data: workspaceHome(SECOND_ID) };
      }
      if (path === "/v1/workspace/briefing?business_id=all") {
        return { data: workspaceBriefing() };
      }
      if (path === `/v1/workspace/briefing?business_id=${FIRST_ID}`) {
        return { data: workspaceBriefing(FIRST_ID) };
      }
      if (path === `/v1/workspace/briefing?business_id=${SECOND_ID}`) {
        return { data: workspaceBriefing(SECOND_ID) };
      }
      if (path === "/v1/workspace/invoices?business_id=all") {
        return { data: workspaceInvoices() };
      }
      if (path === `/v1/workspace/invoices?business_id=${FIRST_ID}`) {
        return { data: workspaceInvoices(FIRST_ID) };
      }
      if (path === `/v1/workspace/invoices?business_id=${SECOND_ID}`) {
        return { data: workspaceInvoices(SECOND_ID) };
      }
      // The list endpoints cap at limit<=100 server-side; OrderList requests
      // exactly that.
      if (path.startsWith("/v1/workspace/orders?business_id=all")) {
        return { data: workspaceOrders() };
      }
      if (path.startsWith(`/v1/workspace/orders?business_id=${FIRST_ID}`)) {
        return { data: workspaceOrders(FIRST_ID) };
      }
      if (path.startsWith(`/v1/workspace/orders?business_id=${SECOND_ID}`)) {
        return { data: workspaceOrders(SECOND_ID) };
      }
      if (path === `/v1/businesses/${FIRST_ID}/invoices/invoice-123`) {
        return { data: invoiceDetail(FIRST_ID) };
      }
      if (path.includes("/accounting/profit-loss")) return { data: profitAndLoss() };
      if (path.includes("/accounting/trial-balance")) {
        return {
          data: {
            business_id: FIRST_ID,
            as_of: "2026-12-31",
            currency: "USD",
            accounts: [],
            total_debit: "0.00",
            total_credit: "0.00",
            balanced: true
          }
        };
      }
      if (path.includes("/accounting/chart-of-accounts")) return { data: [] };
      throw new Error(`Unexpected path: ${path}`);
    })
  };
}

describe("authenticated workspace shell", () => {
  beforeEach(() => {
    pathname = "/";
    replace.mockReset();
    push.mockReset();
    window.history.replaceState({}, "", "/");
    window.localStorage.clear();
    replace.mockImplementation((url: string) => {
      window.history.replaceState({}, "", url);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    push.mockImplementation((url: string) => {
      window.history.pushState({}, "", url);
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
  });

  it("shows loading before rendering API-backed Home data and profile", async () => {
    let resolveMe!: (value: GetResult) => void;
    const me = new Promise<GetResult>((resolve) => {
      resolveMe = resolve;
    });
    const client = successClient();
    client.get.mockImplementationOnce(() => me as never);

    render(<TestApp initialView="home" apiClient={client} />);

    expect(screen.getByText("Loading your workspace…")).toBeInTheDocument();
    resolveMe({
      data: {
        id: "00000000-0000-0000-0000-000000000001",
        email: "owner@example.com",
        display_name: "Server Owner"
      }
    });

    expect(await screen.findByText("Server Owner")).toBeInTheDocument();
    expect(await screen.findByText("1 overdue invoice")).toBeInTheDocument();
    expect(screen.queryByText("Furniture Making Business")).not.toBeInTheDocument();
  });

  it("renders a useful empty state when the user has no business memberships", async () => {
    const client = {
      get: vi.fn(async (path: string) => {
        if (path === "/v1/me") {
          return { data: { id: "profile-1", email: "owner@example.com", display_name: "Server Owner" } };
        }
        if (path === "/v1/me/businesses") return { data: [] };
        throw new Error(`Workspace home must not be queried without a business membership: ${path}`);
      })
    };

    render(<TestApp initialView="home" apiClient={client} />);

    expect(await screen.findByText("No business workspaces yet")).toBeInTheDocument();
    expect(screen.getByText(/ask an administrator to add you/i)).toBeInTheDocument();
    expect(client.get).toHaveBeenCalledTimes(2);
  });

  it.each([
    [401, "Your session has expired"],
    [403, "You do not have access to this workspace"]
  ])("renders the dedicated %i state", async (status, message) => {
    const client = {
      get: vi.fn(async () => {
        throw new ApiProblemError({
          type: `https://api.amoeba.test/problems/${status}`,
          title: "Request rejected",
          status,
          detail: "Request rejected"
        });
      })
    };

    render(<TestApp initialView="home" apiClient={client} />);

    expect(await screen.findByRole("alert")).toHaveTextContent(message);
  });

  it("retries a retryable workspace error", async () => {
    const client = successClient();
    client.get.mockRejectedValueOnce(new Error("temporary outage"));

    render(<TestApp initialView="home" apiClient={client} />);

    expect(await screen.findByText("We couldn’t load your workspace.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry workspace" }));

    expect(await screen.findByText("1 overdue invoice")).toBeInTheDocument();
    expect(client.get).toHaveBeenCalledWith("/v1/me");
  });

  it("switches the authorized home query and writes business_id to the URL", async () => {
    const client = successClient();
    render(<TestApp initialView="home" apiClient={client} />);
    const switcher = await screen.findByRole("combobox", { name: "Business switcher" });

    fireEvent.change(switcher, { target: { value: SECOND_ID } });

    await waitFor(() => {
      expect(client.get).toHaveBeenCalledWith(`/v1/workspace/home?business_id=${SECOND_ID}`);
    });
    expect(replace).toHaveBeenCalledWith(`/?business_id=${SECOND_ID}`);
    expect(switcher).toHaveValue(SECOND_ID);
    expect((await screen.findAllByText("Second Business")).length).toBeGreaterThan(1);
  });

  it("normalizes a missing business_id query to the authorized rollup", async () => {
    render(<TestApp initialView="home" apiClient={successClient()} />);

    expect(await screen.findByText("1 overdue invoice")).toBeInTheDocument();
    expect(replace).toHaveBeenCalledWith("/?business_id=all");
  });

  // These two assert URL normalization, not the detail body. They used to wait
  // on a heading named "Invoice record unavailable" purely as a render anchor;
  // that placeholder shell is gone (the route renders the real InvoiceDetail
  // now), so they anchor on the always-present business switcher instead. The
  // normalization assertions are unchanged.
  it("preserves an invoice detail pathname while normalizing a missing business_id", async () => {
    pathname = "/invoices/invoice-123";
    window.history.replaceState({}, "", "/invoices/invoice-123");

    render(<TestApp initialView="invoices" apiClient={successClient()} />);

    await screen.findByRole("combobox", { name: "Business switcher" });
    await waitFor(() => expect(window.location.href).toContain("/invoices/invoice-123?business_id=all"));
  });

  it("preserves an invoice detail pathname while normalizing an unauthorized business_id", async () => {
    pathname = "/invoices/invoice-123";
    window.history.replaceState({}, "", "/invoices/invoice-123?business_id=not-authorized");

    render(<TestApp initialView="invoices" apiClient={successClient()} />);

    await screen.findByRole("combobox", { name: "Business switcher" });
    await waitFor(() => expect(window.location.href).toContain("/invoices/invoice-123?business_id=all"));
  });

  it("returns to the invoice list root when switching business from an invoice detail", async () => {
    pathname = "/invoices/invoice-123";
    window.history.replaceState({}, "", `/invoices/invoice-123?business_id=${FIRST_ID}`);
    const client = successClient();
    render(<TestApp initialView="invoices" apiClient={client} />);
    const switcher = await screen.findByRole("combobox", { name: "Business switcher" });

    fireEvent.change(switcher, { target: { value: SECOND_ID } });

    await waitFor(() => expect(window.location.pathname).toBe("/invoices"));
    expect(window.location.search).toBe(`?business_id=${SECOND_ID}`);
    expect(client.get).toHaveBeenCalledWith(`/v1/workspace/home?business_id=${SECOND_ID}`);
  });

  it("reacts to a browser-history business_id change after mount", async () => {
    window.history.replaceState({}, "", `/?business_id=${SECOND_ID}`);
    const client = successClient();
    render(<TestApp initialView="home" apiClient={client} />);
    const switcher = await screen.findByRole("combobox", { name: "Business switcher" });
    expect(switcher).toHaveValue(SECOND_ID);

    window.history.pushState({}, "", `/?business_id=${FIRST_ID}`);
    window.dispatchEvent(new PopStateEvent("popstate"));

    await waitFor(() => expect(switcher).toHaveValue(FIRST_ID));
    expect(client.get).toHaveBeenCalledWith(`/v1/workspace/home?business_id=${FIRST_ID}`);
    expect((await screen.findAllByText("First Business")).length).toBeGreaterThan(1);
  });

  it("loads Dashboard metrics from the workspace endpoint selected by URL state", async () => {
    pathname = "/dashboard";
    window.history.replaceState({}, "", `/dashboard?business_id=${SECOND_ID}`);
    const client = successClient();

    render(<TestApp initialView="dashboard" apiClient={client} />);

    expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeInTheDocument();
    expect(screen.getByText("7")).toBeInTheDocument();
    expect(screen.getByText("ORD-REAL-100")).toBeInTheDocument();
    expect(client.get).toHaveBeenCalledWith(`/v1/workspace/home?business_id=${SECOND_ID}`);
  });

  it("loads and renders invoice records for the selected workspace scope", async () => {
    pathname = "/invoices";
    window.history.replaceState({}, "", "/invoices?business_id=all");
    const client = successClient();

    render(<TestApp initialView="invoices" apiClient={client} />);

    expect(await screen.findByText("INV-REAL-100")).toBeInTheDocument();
    expect(screen.getByText("Acme Corp")).toBeInTheDocument();
    expect(screen.getByText("$125.50")).toBeInTheDocument();
    expect(screen.getByText("$100.00")).toBeInTheDocument();
    expect(screen.queryByText("No invoice list endpoint is integrated.")).not.toBeInTheDocument();
    expect(client.get).toHaveBeenCalledWith("/v1/workspace/invoices?business_id=all");
  });

  it("does not read or write a localStorage workspace snapshot", async () => {
    window.localStorage.setItem(
      "amoeba.actual.v1",
      JSON.stringify({ businesses: [{ id: "fake", name: "Fabricated Browser Business" }] })
    );
    const getItem = vi.spyOn(Storage.prototype, "getItem");
    const setItem = vi.spyOn(Storage.prototype, "setItem");

    render(<TestApp initialView="home" apiClient={successClient()} />);

    expect(await screen.findByText("1 overdue invoice")).toBeInTheDocument();
    expect(screen.queryByText("Fabricated Browser Business")).not.toBeInTheDocument();

    // Workspace data must never be hydrated from the browser — that is what
    // this test exists to prevent, and the planted business above is the
    // thing it must never render.
    //
    // A purely personal UI preference is a different matter: the sidebar
    // arrangement is not business data, it is not authoritative, and putting
    // it behind an API would mean a round trip before the sidebar could draw.
    // So the rule is stated by key rather than by banning storage outright,
    // which keeps the guard meaningful instead of merely strict.
    const touchedKeys = [
      ...getItem.mock.calls.map(([key]) => String(key)),
      ...setItem.mock.calls.map(([key]) => String(key))
    ];
    const allowed = new Set([STORAGE_KEY]);
    expect(touchedKeys.filter((key) => !allowed.has(key))).toEqual([]);

    getItem.mockRestore();
    setItem.mockRestore();
  });

  it("keeps unsupported modules visible and prevents fabricated mutations", async () => {
    pathname = "/businesses";
    const setItem = vi.spyOn(Storage.prototype, "setItem");

    render(<TestApp initialView="businesses" apiClient={successClient()} />);

    await screen.findByText("Preview · Read-only");
    const preview = screen.getByRole("main");
    expect(within(preview).getByText("Preview · Read-only")).toBeInTheDocument();
    expect(within(preview).getByRole("button", { name: "Create workspace" })).toBeDisabled();
    expect(screen.queryByRole("textbox", { name: /business name/i })).not.toBeInTheDocument();
    expect(setItem).not.toHaveBeenCalled();

    setItem.mockRestore();
  });

  it("does not offer Websites in navigation", async () => {
    render(<TestApp initialView="home" apiClient={successClient()} />);

    const nav = await screen.findByRole("navigation");
    expect(within(nav).queryByRole("link", { name: /websites/i })).not.toBeInTheDocument();
    expect(within(nav).queryByRole("button", { name: /websites/i })).not.toBeInTheDocument();
  });

  // /orders, /invoices, /accounting, /tax-prep and /automations are no longer
  // read-only previews — they route to the real OrderList, InvoiceList,
  // FinanceView, TaxPrep and Automations. They are covered by the dedicated
  // tests below, and by tax-prep.test.tsx and automations.test.tsx, instead of
  // by this preview table.
  it.each([
    ["/websites", "Website System", "Website Preview", "Publish website"],
    ["/documents", "Documents", "Document Vault", "Upload document"],
    ["/settings", "Settings", "Workspace Settings", "Save settings"]
  ])("restores the recognizable read-only surface for %s", async (path, title, section, action) => {
    pathname = path;
    window.history.replaceState({}, "", `${path}?business_id=all`);
    render(<TestApp initialView={path.slice(1)} apiClient={successClient()} />);

    expect(await screen.findByRole("heading", { name: title })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: section })).toBeInTheDocument();
    expect(screen.getByText("Preview · Read-only")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: action })).toBeDisabled();
  });

  // /automations graduated from a read-only preview — a fake "Automation
  // Library" with a disabled "Run automation" button — to the real Automations
  // screen (covered by automations.test.tsx). Mailboxes, queued work and
  // standing permissions all belong to one set of books, so the all-companies
  // scope asks for one business rather than merging them.
  it("asks for one business before reporting on automations", async () => {
    pathname = "/automations";
    window.history.replaceState({}, "", "/automations?business_id=all");
    render(<TestApp initialView="automations" apiClient={successClient()} />);

    expect(
      await screen.findByText(/automation is reported per business/i)
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Automations" })).toBeInTheDocument();
    expect(screen.queryByText("Preview · Read-only")).not.toBeInTheDocument();
    expect(screen.queryByText("Automation Library")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run automation" })).not.toBeInTheDocument();
  });

  // /tax-prep graduated from a read-only preview to the real Tax Prep screen
  // (covered by tax-prep.test.tsx). A period's tax is one ledger's, so the
  // all-companies scope asks for one rather than adding them together.
  it("asks for one business before opening Tax Prep", async () => {
    pathname = "/tax-prep";
    window.history.replaceState({}, "", "/tax-prep?business_id=all");
    render(<TestApp initialView="tax-prep" apiClient={successClient()} />);

    expect(await screen.findByText(/tax prep belongs to a single business/i)).toBeInTheDocument();
    expect(screen.queryByText("Preview · Read-only")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Export tax package" })).not.toBeInTheDocument();
  });

  // /approvals graduated from a read-only preview to the Approval Center
  // (covered by approval-center.test.tsx). Decisions are per business, so the
  // all-companies scope asks for one rather than guessing.
  it("asks for one business before opening the Approval Center", async () => {
    pathname = "/approvals";
    window.history.replaceState({}, "", "/approvals?business_id=all");
    render(<TestApp initialView="approvals" apiClient={successClient()} />);

    expect(await screen.findByText(/the approvals belongs to a single business/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve request" })).not.toBeInTheDocument();
  });

  it("renders the real Approval Center for a concrete business", async () => {
    pathname = "/approvals";
    window.history.replaceState({}, "", `/approvals?business_id=${FIRST_ID}`);
    const client = successClient();
    render(<TestApp initialView="approvals" apiClient={client} />);

    expect(await screen.findByRole("heading", { name: "Approval Center" })).toBeInTheDocument();
    await waitFor(() =>
      expect(client.get).toHaveBeenCalledWith(`/v1/businesses/${FIRST_ID}/approvals?status=pending&limit=50`)
    );
  });

  it("renders the real Orders view for a concrete business", async () => {
    pathname = "/orders";
    window.history.replaceState({}, "", `/orders?business_id=${FIRST_ID}`);
    const client = successClient();

    render(<TestApp initialView="orders" apiClient={client} />);

    expect(await screen.findByRole("heading", { name: "Orders" })).toBeInTheDocument();
    expect(await screen.findByText("ORD-REAL-100")).toBeInTheDocument();
    expect(client.get).toHaveBeenCalledWith(
      `/v1/workspace/orders?business_id=${FIRST_ID}&limit=100`
    );
  });

  it("renders the real Invoices view for a concrete business", async () => {
    pathname = "/invoices";
    window.history.replaceState({}, "", `/invoices?business_id=${FIRST_ID}`);

    render(<TestApp initialView="invoices" apiClient={successClient()} />);

    expect(await screen.findByRole("heading", { name: "Invoices" })).toBeInTheDocument();
    expect(await screen.findByText("INV-REAL-100")).toBeInTheDocument();
  });

  it("renders the real Finance view for a concrete business", async () => {
    pathname = "/accounting";
    window.history.replaceState({}, "", `/accounting?business_id=${FIRST_ID}`);

    render(<TestApp initialView="accounting" apiClient={successClient()} />);

    expect(await screen.findByRole("heading", { name: "Finance" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Profit & Loss" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Trial Balance" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Chart of Accounts" })).toBeInTheDocument();
  });

  it("renders the real Audit Logs view for a concrete business", async () => {
    // /audit-logs used to be a read-only preview of home.recent_activity; it
    // now browses the business's trail. Its behaviour is covered in
    // audit-log.test.tsx — this only pins the routing.
    pathname = "/audit-logs";
    window.history.replaceState({}, "", `/audit-logs?business_id=${FIRST_ID}`);
    const client = successClient();
    const fallback = client.get.getMockImplementation()!;
    client.get.mockImplementation(async (path: string) =>
      path.startsWith(`/v1/businesses/${FIRST_ID}/audit-events`)
        ? ({ data: { events: [], next_cursor: null, limit: 50, filters: {}, can_export: false } } as never)
        : fallback(path)
    );

    render(<TestApp initialView="audit-logs" apiClient={client} />);

    expect(await screen.findByRole("heading", { level: 1, name: "Audit Logs" })).toBeInTheDocument();
    expect(await screen.findByText("No audit events match these filters.")).toBeInTheDocument();
  });

  it("asks for one business before showing the audit log", async () => {
    pathname = "/audit-logs";
    window.history.replaceState({}, "", "/audit-logs?business_id=all");

    render(<TestApp initialView="audit-logs" apiClient={successClient()} />);

    expect(await screen.findByText(/audit log belongs to a single business/i)).toBeInTheDocument();
  });

  it("offers no API key creation in Settings", async () => {
    // Settings used to show an "API access" panel with a made-up active key and
    // a form that stored nothing. Public API keys are deferred.
    pathname = "/settings";
    window.history.replaceState({}, "", "/settings?business_id=all");

    render(<TestApp initialView="settings" apiClient={successClient()} />);

    expect(await screen.findByRole("heading", { name: "Workspace Settings" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "API access" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /add key/i })).not.toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/secret key/i)).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/amoeba_live_|••••/);
  });

  it("signs out from Settings → Account exactly once", async () => {
    // Sign-out moved out of AuthGate into Settings → Account (PRD:130); this is
    // where the "signs out an admitted user once" coverage now lives.
    pathname = "/settings";
    window.history.replaceState({}, "", "/settings?business_id=all");
    signOut.mockClear();

    render(<TestApp initialView="settings" apiClient={successClient()} />);

    fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));

    await waitFor(() => expect(signOut).toHaveBeenCalledTimes(1));
  });

  it("keeps Vendors available in the workspace navigation", async () => {
    render(<TestApp initialView="home" apiClient={successClient()} />);

    expect(await screen.findByRole("button", { name: "Vendors" })).toBeInTheDocument();
  });

  // The placeholder "Invoice record unavailable" shell is gone: /invoices/:id
  // renders the real InvoiceDetail. The invariant worth keeping is that the
  // detail route is still route-specific (it has its own back control) and that
  // an unloadable record says so rather than fabricating one.
  it("renders a route-specific invoice detail with a back control", async () => {
    pathname = "/invoices/invoice-123";
    window.history.replaceState({}, "", `/invoices/invoice-123?business_id=${FIRST_ID}`);
    render(<TestApp initialView="invoices" apiClient={successClient()} />);

    expect(await screen.findByRole("button", { name: /back to invoices/i })).toBeInTheDocument();
    expect(await screen.findByText("INV-REAL-100")).toBeInTheDocument();
  });

  it("reports an invoice it cannot load instead of inventing one", async () => {
    pathname = "/invoices/invoice-unknown";
    window.history.replaceState({}, "", `/invoices/invoice-unknown?business_id=${FIRST_ID}`);
    // successClient() only knows invoice-123, so this detail read rejects.
    render(<TestApp initialView="invoices" apiClient={successClient()} />);

    expect(await screen.findByText(/failed to load invoice/i)).toBeInTheDocument();
    expect(screen.queryByText("INV-REAL-100")).not.toBeInTheDocument();
  });

  // Dropped from this table: /orders "Generate invoice" and /invoices
  // "Create payment link" / "Mark paid". Those were disabled preview buttons;
  // the routes now render OrderList/InvoiceList, which have real server-backed
  // actions instead, covered by order-workflows.test.tsx.
  it.each([
    ["/websites", "Publish website"]
  ])("prevents the unsupported %s action from fabricating side effects", async (path, action) => {
    pathname = path;
    window.history.replaceState({}, "", `${path}?business_id=all`);
    const client = successClient();
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    render(<TestApp initialView={path.slice(1)} apiClient={client} />);
    const button = await screen.findByRole("button", { name: action });
    const callsBeforeClick = client.get.mock.calls.length;

    expect(button).toBeDisabled();
    fireEvent.click(button);

    expect(client.get).toHaveBeenCalledTimes(callsBeforeClick);
    expect(setItem).not.toHaveBeenCalled();
    expect(screen.queryByText(/created successfully|payment recorded|approved successfully|published successfully/i)).not.toBeInTheDocument();
    setItem.mockRestore();
  });

  it("groups non-Home workspace controls into the three-column topbar", async () => {
    pathname = "/products";
    window.history.replaceState({}, "", "/products?business_id=all");
    render(<TestApp initialView="products" apiClient={successClient()} />);

    await screen.findByRole("heading", { name: "Products and Services" });
    const topbar = screen.getByLabelText("Workspace toolbar");
    expect(topbar.children).toHaveLength(3);
    expect(within(screen.getByLabelText("Workspace controls")).getByRole("button", { name: "Open approvals" })).toBeInTheDocument();
  });

  // Replaces "distinguishes live accounting counts from metrics that require an
  // endpoint". The AccountingPreview that mixed live counts with
  // "Source endpoint required" placeholders is gone — /accounting renders
  // FinanceView, which reads real reports. The surviving invariant is that the
  // numbers come from the server rather than being invented client-side.
  it("reads accounting figures from the server rather than inventing them", async () => {
    pathname = "/accounting";
    window.history.replaceState({}, "", `/accounting?business_id=${FIRST_ID}`);
    const client = successClient();

    render(<TestApp initialView="accounting" apiClient={client} />);

    await screen.findByRole("heading", { name: "Finance" });
    await waitFor(() =>
      expect(client.get).toHaveBeenCalledWith(
        expect.stringContaining(`/v1/businesses/${FIRST_ID}/accounting/profit-loss`)
      )
    );
    // The income total appears both as a summary card and as its single line.
    expect((await screen.findAllByText("$1,000.00")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("$600.00").length).toBeGreaterThan(0);
  });

  it("surfaces an accounting report failure instead of showing zeroes", async () => {
    pathname = "/accounting";
    window.history.replaceState({}, "", `/accounting?business_id=${FIRST_ID}`);
    const client = successClient();
    client.get.mockImplementation(async (path: string) => {
      if (path.includes("/accounting/")) throw new Error("report unavailable");
      if (path === "/v1/me") {
        return { data: { id: "profile-1", email: "owner@example.com", display_name: "Server Owner" } };
      }
      if (path === "/v1/me/businesses") return { data: memberships };
      if (path.startsWith("/v1/workspace/home")) return { data: workspaceHome(FIRST_ID) };
      throw new Error(`Unexpected path: ${path}`);
    });

    render(<TestApp initialView="accounting" apiClient={client} />);

    await screen.findByRole("heading", { name: "Finance" });
    expect(screen.queryAllByText("$1,000.00")).toHaveLength(0);
  });
});
