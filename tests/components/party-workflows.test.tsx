import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { PartyDetail } from "@/components/commerce/PartyDetail";
import { PartyForm } from "@/components/commerce/PartyForm";
import { PartyList } from "@/components/commerce/PartyList";
import { ApiProblemError } from "@/lib/api";
import {
  commerceNavigation,
  renderCommerceRoute,
  resetCommerceNavigation
} from "@/tests/components/commerce-test-utils";

const UAT_ID = "10000000-0000-0000-0000-000000000001";
const OTHER_ID = "20000000-0000-0000-0000-000000000002";
const VENDOR_ID = "30000000-0000-0000-0000-000000000003";

const memberships = [{
  membership_id: "membership-1",
  business: {
    id: UAT_ID,
    legal_name: "Amoeba UAT LLC",
    display_name: "Amoeba UAT",
    slug: "amoeba-uat",
    country_code: "US",
    timezone: "America/New_York",
    base_currency: "USD",
    status: "active"
  }
}];

const workspaceHome = {
  scope: { business_id: "all", business_count: 1 },
  businesses: memberships.map(({ business }) => business),
  metrics: { products: 0, orders: 0, open_invoices: 0, pending_approvals: 0 },
  recent_orders: [],
  pending_approvals: [],
  recent_activity: []
};

function party(overrides: Record<string, unknown> = {}) {
  return {
    id: VENDOR_ID,
    party_type: "organization" as const,
    display_name: "UAT Supply",
    legal_name: null,
    roles: ["vendor"] as Array<"vendor">,
    version: 1,
    is_imported: false,
    can_edit: true,
    ...overrides
  };
}

function clientWith(overrides: Partial<Record<keyof AmoebaApiClient, unknown>> = {}): AmoebaApiClient {
  return {
    get: vi.fn(async (path: string) => {
      if (path === "/v1/me") return { data: { id: "operator-1", display_name: "UAT Operator" } };
      if (path === "/v1/me/businesses") return { data: memberships };
      if (path === "/v1/workspace/home?business_id=all") return { data: workspaceHome };
      if (path === `/v1/workspace/home?business_id=${UAT_ID}`) return { data: { ...workspaceHome, scope: { business_id: UAT_ID, business_count: 1 } } };
      if (path === `/v1/workspace/vendors?business_id=all&limit=50`) return { data: [party({ business_id: UAT_ID, business_name: "Amoeba UAT" })] };
      if (path === `/v1/businesses/${UAT_ID}/vendors/${VENDOR_ID}`) return { data: { ...party(), contacts: [], address: null, notes: null } };
      throw new Error(`Unexpected path: ${path}`);
    }),
    post: vi.fn(async () => ({ data: { ...party(), contacts: [], address: null, notes: null } })),
    patch: vi.fn(async () => ({ data: { ...party({ version: 2 }), contacts: [], address: null, notes: null } })),
    ...overrides
  } as AmoebaApiClient;
}

describe("party workflows", () => {
  beforeEach(() => {
    resetCommerceNavigation();
  });

  it("creates a vendor only for a concrete business", async () => {
    const client = clientWith();
    renderCommerceRoute("/vendors/new", `business_id=${UAT_ID}`, client);

    fireEvent.change(await screen.findByLabelText("Display name"), { target: { value: "UAT Supply" } });
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "supplier@uat.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Create vendor" }));

    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith(
        `/v1/businesses/${UAT_ID}/vendors`,
        expect.objectContaining({ party_type: "organization", display_name: "UAT Supply", email: "supplier@uat.test" }),
        expect.objectContaining({ idempotencyKey: expect.any(String) })
      );
    });
    expect(commerceNavigation.replace).toHaveBeenCalledWith(`/vendors/${VENDOR_ID}?business_id=${UAT_ID}`);
  });

  it("requires an email before creating a vendor", async () => {
    const client = clientWith();
    renderCommerceRoute("/vendors/new", `business_id=${UAT_ID}`, client);

    fireEvent.change(await screen.findByLabelText("Display name"), { target: { value: "No Email Supply" } });
    fireEvent.click(screen.getByRole("button", { name: "Create vendor" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Email is required for vendors.");
    expect(client.post).not.toHaveBeenCalled();
  });

  it("does not require an email to create a customer", async () => {
    const client = clientWith();
    renderCommerceRoute("/customers/new", `business_id=${UAT_ID}`, client);

    fireEvent.change(await screen.findByLabelText("Display name"), { target: { value: "No Email Customer" } });
    fireEvent.click(screen.getByRole("button", { name: "Create customer" }));

    await waitFor(() => expect(client.post).toHaveBeenCalledWith(
      `/v1/businesses/${UAT_ID}/customers`,
      expect.objectContaining({ display_name: "No Email Customer" }),
      expect.objectContaining({ idempotencyKey: expect.any(String) })
    ));
  });

  it("blocks a party create while All Companies is active", async () => {
    const client = clientWith();
    renderCommerceRoute("/vendors/new", "business_id=all", client);

    expect(await screen.findByText("Select one business to create a record")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create vendor" })).toBeDisabled();
    expect(client.post).not.toHaveBeenCalled();
  });

  it("shows all-company rows and opens their concrete business detail route", async () => {
    const client = clientWith();
    renderCommerceRoute("/vendors", "business_id=all", client);

    fireEvent.click(await screen.findByRole("link", { name: "UAT Supply" }));

    expect(client.get).toHaveBeenCalledWith("/v1/workspace/vendors?business_id=all&limit=50");
    expect(commerceNavigation.push).toHaveBeenCalledWith(`/vendors/${VENDOR_ID}?business_id=${UAT_ID}`);
  });

  it("renders imported parties as read-only using the server permissions", async () => {
    const client = clientWith({
      get: vi.fn(async (path: string) => {
        if (path === "/v1/me") return { data: { id: "operator-1", display_name: "UAT Operator" } };
        if (path === "/v1/me/businesses") return { data: memberships };
        if (path === `/v1/workspace/home?business_id=${UAT_ID}`) return { data: { ...workspaceHome, scope: { business_id: UAT_ID, business_count: 1 } } };
        if (path === `/v1/businesses/${UAT_ID}/vendors/${VENDOR_ID}`) return { data: { ...party({ is_imported: true, can_edit: false }), contacts: [], address: null, notes: null } };
        throw new Error(`Unexpected path: ${path}`);
      })
    });
    renderCommerceRoute(`/vendors/${VENDOR_ID}`, `business_id=${UAT_ID}`, client);

    expect(await screen.findByText("Imported record · Read-only")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit vendor" })).not.toBeInTheDocument();
  });

  it("keeps a rejected create visible as a scoped server error", async () => {
    const client = clientWith({
      post: vi.fn(async () => {
        throw new ApiProblemError({
          type: "https://api.amoeba.test/problems/idempotency-conflict",
          title: "Idempotency conflict",
          status: 409,
          detail: "This request key was already used for different data."
        });
      })
    });
    renderCommerceRoute("/vendors/new", `business_id=${UAT_ID}`, client);

    fireEvent.change(await screen.findByLabelText("Display name"), { target: { value: "Rejected Supply" } });
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "rejected@uat.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Create vendor" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This request key was already used for different data.");
    expect(commerceNavigation.replace).not.toHaveBeenCalledWith(expect.stringContaining("Rejected Supply"));
  });

  it("sends the server version when editing a party", async () => {
    const client = clientWith({
      get: vi.fn(async (path: string) => {
        if (path === "/v1/me") return { data: { id: "operator-1", display_name: "UAT Operator" } };
        if (path === "/v1/me/businesses") return { data: memberships };
        if (path === `/v1/workspace/home?business_id=${UAT_ID}`) return { data: { ...workspaceHome, scope: { business_id: UAT_ID, business_count: 1 } } };
        if (path === `/v1/businesses/${UAT_ID}/vendors/${VENDOR_ID}`) {
          return { data: { ...party(), contacts: [{ contact_type: "email", value: "supplier@uat.test", is_primary: true }], address: null, notes: null } };
        }
        throw new Error(`Unexpected path: ${path}`);
      })
    });
    renderCommerceRoute(`/vendors/${VENDOR_ID}`, `business_id=${UAT_ID}`, client);

    fireEvent.click(await screen.findByRole("button", { name: "Edit vendor" }));
    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "Updated Supply" } });
    fireEvent.click(screen.getByRole("button", { name: "Save vendor" }));

    await waitFor(() => {
      expect(client.patch).toHaveBeenCalledWith(
        `/v1/businesses/${UAT_ID}/vendors/${VENDOR_ID}`,
        expect.objectContaining({ display_name: "Updated Supply", expected_version: 1 })
      );
    });
  });

  it("uses the customer create route", async () => {
    const client = clientWith();
    renderCommerceRoute("/customers/new", `business_id=${UAT_ID}`, client);

    fireEvent.change(await screen.findByLabelText("Display name"), { target: { value: "UAT Customer" } });
    fireEvent.click(screen.getByRole("button", { name: "Create customer" }));

    await waitFor(() => expect(client.post).toHaveBeenCalledWith(
      `/v1/businesses/${UAT_ID}/customers`,
      expect.objectContaining({ display_name: "UAT Customer" }),
      expect.objectContaining({ idempotencyKey: expect.any(String) })
    ));
  });

  it("resets list data across role and business changes and deduplicates overlapping pages", async () => {
    let resolveCustomer!: (value: { data: unknown }) => void;
    let resolveOtherBusiness!: (value: { data: unknown }) => void;
    const client = clientWith({
      get: vi.fn((path: string) => {
        if (path === `/v1/businesses/${UAT_ID}/vendors?limit=50`) return Promise.resolve({ data: [party({ business_id: UAT_ID, business_name: "Amoeba UAT" })], meta: { next_cursor: "page-2" } });
        if (path === `/v1/businesses/${UAT_ID}/vendors?limit=50&cursor=page-2`) return Promise.resolve({ data: [party({ business_id: UAT_ID, business_name: "Amoeba UAT" }), party({ id: "vendor-2", display_name: "Second Supply", business_id: UAT_ID, business_name: "Amoeba UAT" })] });
        if (path === `/v1/businesses/${UAT_ID}/customers?limit=50`) return new Promise((resolve) => { resolveCustomer = resolve; });
        if (path === `/v1/businesses/${OTHER_ID}/customers?limit=50`) return new Promise((resolve) => { resolveOtherBusiness = resolve; });
        throw new Error(`Unexpected path: ${path}`);
      })
    });
    const { rerender } = render(<PartyList role="vendor" businessId={UAT_ID} businessLabel="Amoeba UAT" client={client} navigate={vi.fn()} />);

    expect(await screen.findByText("UAT Supply")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(await screen.findByText("Second Supply")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "UAT Supply" })).toHaveLength(1);

    rerender(<PartyList role="customer" businessId={UAT_ID} businessLabel="Amoeba UAT" client={client} navigate={vi.fn()} />);
    expect(screen.queryByText("UAT Supply")).not.toBeInTheDocument();
    resolveCustomer({ data: [party({ id: "customer-1", display_name: "Customer One", roles: ["customer"], business_id: UAT_ID, business_name: "Amoeba UAT" })] });
    expect(await screen.findByText("Customer One")).toBeInTheDocument();

    rerender(<PartyList role="customer" businessId={OTHER_ID} businessLabel="Other Business" client={client} navigate={vi.fn()} />);
    expect(screen.queryByText("Customer One")).not.toBeInTheDocument();
    resolveOtherBusiness({ data: [party({ id: "customer-2", display_name: "Other Customer", roles: ["customer"], business_id: OTHER_ID, business_name: "Other Business" })] });
    expect(await screen.findByText("Other Customer")).toBeInTheDocument();
    expect(screen.getByRole("table")).toHaveAccessibleName("Customers");
  });

  it("patches only changed editable fields and retains intentional clears", async () => {
    const client = clientWith();
    const onSuccess = vi.fn();
    render(<PartyForm role="vendor" businessId={UAT_ID} client={client} party={{ ...party({ legal_name: "Old legal" }), notes: "Old notes", contacts: [{ contact_type: "email", value: "supplier@uat.test", is_primary: true }, { contact_type: "phone", value: "555-0100", is_primary: true }, { contact_type: "mobile", value: "555-0101", is_primary: false }], address: { line1: "1 Main", city: "Oldtown" } }} onSuccess={onSuccess} />);

    fireEvent.change(screen.getByLabelText("Legal name"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Notes"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Phone"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Mobile"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("City"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save vendor" }));

    await waitFor(() => expect(client.patch).toHaveBeenCalledWith(
      `/v1/businesses/${UAT_ID}/vendors/${VENDOR_ID}`,
      { expected_version: 1, legal_name: "", notes: "", phone: "", mobile: "", address: { city: "" } }
    ));
  });

  it("reuses a create idempotency key for retry and regenerates it after an edit", async () => {
    const client = clientWith({ post: vi.fn(async () => { throw new Error("temporary outage"); }) });
    render(<PartyForm role="vendor" businessId={UAT_ID} client={client} onSuccess={vi.fn()} />);

    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "Retry Supply" } });
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "retry@uat.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Create vendor" }));
    await waitFor(() => expect(client.post).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "Create vendor" }));
    await waitFor(() => expect(client.post).toHaveBeenCalledTimes(2));
    const firstKey = vi.mocked(client.post).mock.calls[0][2]?.idempotencyKey;
    expect(vi.mocked(client.post).mock.calls[1][2]?.idempotencyKey).toBe(firstKey);

    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "Edited Supply" } });
    fireEvent.click(screen.getByRole("button", { name: "Create vendor" }));
    await waitFor(() => expect(client.post).toHaveBeenCalledTimes(3));
    expect(vi.mocked(client.post).mock.calls[2][2]?.idempotencyKey).not.toBe(firstKey);
  });

  it("guards all-company detail routes without issuing a request", () => {
    const client = clientWith();
    render(<PartyDetail role="vendor" businessId="all" partyId={VENDOR_ID} businessLabel="All Companies" client={client} navigate={vi.fn()} />);

    expect(screen.getByRole("alert")).toHaveTextContent("Select a concrete business");
    expect(client.get).not.toHaveBeenCalled();
  });

  it("distinguishes imported records from native records without UAT write access", async () => {
    const client = clientWith({
      get: vi.fn(async () => ({ data: { ...party({ can_edit: false }), contacts: [], address: null, notes: null } }))
    });
    render(<PartyDetail role="vendor" businessId={UAT_ID} partyId={VENDOR_ID} businessLabel="Amoeba UAT" client={client} navigate={vi.fn()} />);

    expect(await screen.findByText("Read-only in this workspace")).toBeInTheDocument();
    expect(screen.queryByText("Imported record · Read-only")).not.toBeInTheDocument();
  });

  it("maps API validation errors to fields and keeps an alert summary", async () => {
    const client = clientWith({
      post: vi.fn(async () => {
        throw new ApiProblemError({
          type: "https://api.amoeba.test/problems/validation-error",
          title: "Validation failed",
          status: 422,
          detail: "One or more request values are invalid.",
          errors: [
            { location: ["body", "email"], message: "Email must be valid.", type: "value_error" },
            { location: ["body", "address", "city"], message: "City is required.", type: "missing" }
          ]
        });
      })
    });
    render(<PartyForm role="customer" businessId={UAT_ID} client={client} onSuccess={vi.fn()} />);

    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "Customer" } });
    fireEvent.click(screen.getByRole("button", { name: "Create customer" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("One or more request values are invalid.");
    expect(screen.getByLabelText("Email")).toHaveAttribute("aria-describedby", "party-email-error");
    expect(screen.getByText("Email must be valid.")).toHaveAttribute("id", "party-email-error");
    expect(screen.getByLabelText("City")).toHaveAttribute("aria-describedby", "party-address-city-error");
    expect(screen.getByText("City is required.")).toHaveAttribute("id", "party-address-city-error");
  });

  it("disables clean and reverted edit saves without making a patch request", () => {
    const client = clientWith();
    render(<PartyForm role="vendor" businessId={UAT_ID} client={client} party={{ ...party({ legal_name: "Old legal" }), contacts: [], notes: "Old notes", address: { city: "Oldtown" } }} onSuccess={vi.fn()} />);

    const save = screen.getByRole("button", { name: "Save vendor" });
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Legal name"), { target: { value: "Changed legal" } });
    expect(save).toBeEnabled();
    fireEvent.change(screen.getByLabelText("Legal name"), { target: { value: "Old legal" } });

    expect(save).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "UAT Supply " } });
    expect(save).toBeDisabled();
    fireEvent.click(save);
    expect(client.patch).not.toHaveBeenCalled();
  });

  it("offers and clears a typed archive version conflict when reloading", async () => {
    const client = clientWith({
      post: vi.fn(async () => {
        throw new ApiProblemError({
          type: "https://api.amoeba.test/problems/party-version-conflict",
          title: "Party version conflict",
          status: 409,
          detail: "The server has a newer version."
        });
      })
    });
    render(<PartyDetail role="vendor" businessId={UAT_ID} partyId={VENDOR_ID} businessLabel="Amoeba UAT" client={client} navigate={vi.fn()} />);

    fireEvent.click(await screen.findByRole("button", { name: "Archive vendor" }));
    expect(await screen.findByRole("button", { name: "Reload latest" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Reload latest" }));

    await waitFor(() => expect(client.get).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("button", { name: "Reload latest" })).not.toBeInTheDocument();
  });

  it("renders a primary address and never uses localStorage for party routes", async () => {
    const client = clientWith({
      get: vi.fn(async () => ({ data: { ...party(), contacts: [], notes: null, address: { line1: "1 Main", city: "New York", country_code: "US" } } }))
    });
    const getItem = vi.spyOn(Storage.prototype, "getItem");
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    render(<PartyDetail role="vendor" businessId={UAT_ID} partyId={VENDOR_ID} businessLabel="Amoeba UAT" client={client} navigate={vi.fn()} />);

    expect(await screen.findByText(/1 Main/)).toBeInTheDocument();
    expect(screen.getByText(/New York/)).toBeInTheDocument();
    expect(getItem).not.toHaveBeenCalled();
    expect(setItem).not.toHaveBeenCalled();
    getItem.mockRestore();
    setItem.mockRestore();
  });
});
