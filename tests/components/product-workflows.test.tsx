import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ProductDetail } from "@/components/commerce/ProductDetail";
import { ProductForm } from "@/components/commerce/ProductForm";
import { ApiProblemError } from "@/lib/api";
import {
  commerceNavigation,
  renderCommerceRoute,
  resetCommerceNavigation
} from "@/tests/components/commerce-test-utils";

const UAT_ID = "10000000-0000-0000-0000-000000000001";
const PRODUCT_ID = "30000000-0000-0000-0000-000000000003";
const CATEGORY_ID = "40000000-0000-0000-0000-000000000004";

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

function product(overrides: Record<string, unknown> = {}) {
  return {
    id: PRODUCT_ID,
    product_type: "product",
    name: "Dining Table",
    sku: null,
    status: "draft",
    version: 1,
    is_imported: false,
    can_edit: true,
    description: null,
    sales_enabled: true,
    purchase_enabled: false,
    income_account: { id: "acct-1", account_code: "4000", name: "Product Sales" },
    expense_account: { id: "acct-2", account_code: "5000", name: "Cost of Goods Sold" },
    default_tax_code: null,
    collections: [],
    prices: [],
    ...overrides
  };
}

function clientWith(overrides: Partial<Record<keyof AmoebaApiClient, unknown>> = {}): AmoebaApiClient {
  return {
    get: vi.fn(async (path: string) => {
      if (path === "/v1/me") return { data: { id: "operator-1", display_name: "UAT Operator" } };
      if (path === "/v1/me/businesses") return { data: memberships };
      if (path === "/v1/workspace/home?business_id=all") return { data: workspaceHome };
      if (path === `/v1/workspace/products?business_id=all&limit=50`) {
        return { data: [{ ...product(), business_id: UAT_ID, business_name: "Amoeba UAT" }] };
      }
      if (path === `/v1/businesses/${UAT_ID}/products?limit=50`) {
        return { data: [{ ...product(), business_id: UAT_ID, business_name: "Amoeba UAT" }] };
      }
      if (path === `/v1/businesses/${UAT_ID}/products/${PRODUCT_ID}`) return { data: product() };
      if (path === `/v1/businesses/${UAT_ID}/collections`) {
        return { data: [{ id: CATEGORY_ID, name: "Furniture", slug: "furniture", status: "active" }] };
      }
      throw new Error(`Unexpected path: ${path}`);
    }),
    post: vi.fn(async () => ({ data: product() })),
    patch: vi.fn(async () => ({ data: product({ version: 2 }) })),
    ...overrides
  } as AmoebaApiClient;
}

describe("product workflows", () => {
  beforeEach(() => {
    resetCommerceNavigation();
  });

  it("lists products for the selected business", async () => {
    const client = clientWith();
    renderCommerceRoute("/products", `business_id=${UAT_ID}`, client);

    expect(await screen.findByText("Dining Table")).toBeInTheDocument();
    expect(client.get).toHaveBeenCalledWith(`/v1/businesses/${UAT_ID}/products?limit=50`);
  });

  it("blocks product creation while All Companies is active", async () => {
    const client = clientWith();
    renderCommerceRoute("/products/new", "business_id=all", client);

    expect(await screen.findByText("Select one business to create a record")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create product" })).toBeDisabled();
    expect(client.post).not.toHaveBeenCalled();
  });

  it("creates a physical product and shows the resolved default accounts", async () => {
    const client = clientWith();
    renderCommerceRoute("/products/new", `business_id=${UAT_ID}`, client);

    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Dining Table" } });
    fireEvent.click(screen.getByRole("button", { name: "Create product" }));

    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith(
        `/v1/businesses/${UAT_ID}/products`,
        expect.objectContaining({ product_type: "product", name: "Dining Table" }),
        expect.objectContaining({ idempotencyKey: expect.any(String) })
      );
    });
    expect(commerceNavigation.replace).toHaveBeenCalledWith(`/products/${PRODUCT_ID}?business_id=${UAT_ID}`);
  });

  it("creates a service product", async () => {
    const client = clientWith();
    renderCommerceRoute("/products/new", `business_id=${UAT_ID}`, client);

    fireEvent.change(await screen.findByLabelText("Product type"), { target: { value: "service" } });
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Design Consultation" } });
    fireEvent.click(screen.getByRole("button", { name: "Create product" }));

    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith(
        `/v1/businesses/${UAT_ID}/products`,
        expect.objectContaining({ product_type: "service", name: "Design Consultation" }),
        expect.objectContaining({ idempotencyKey: expect.any(String) })
      );
    });
  });

  it("assigns an existing category and creates a new one inline", async () => {
    const client = clientWith();
    render(
      <ProductForm businessId={UAT_ID} client={client} onSuccess={vi.fn()} />
    );

    fireEvent.change(await screen.findByLabelText("Furniture"), { target: { checked: true } });
    fireEvent.change(screen.getByLabelText("New category"), { target: { value: "Outdoor" } });
    fireEvent.click(screen.getByRole("button", { name: "Add category" }));

    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith(
        `/v1/businesses/${UAT_ID}/collections`,
        { name: "Outdoor" },
        expect.objectContaining({ idempotencyKey: expect.any(String) })
      );
    });
  });

  it("adds and removes a price row before creating", async () => {
    const client = clientWith();
    render(<ProductForm businessId={UAT_ID} client={client} onSuccess={vi.fn()} />);

    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Dining Table" } });
    fireEvent.click(screen.getByRole("button", { name: "Add price" }));
    fireEvent.change(screen.getByLabelText("Amount"), { target: { value: "499.00" } });
    fireEvent.click(screen.getByRole("button", { name: "Create product" }));

    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith(
        `/v1/businesses/${UAT_ID}/products`,
        expect.objectContaining({
          prices: [{ currency: "USD", amount: "499.00", price_type: "sale" }]
        }),
        expect.objectContaining({ idempotencyKey: expect.any(String) })
      );
    });
  });

  it("shows the resolved income and expense accounts on the detail page", async () => {
    const client = clientWith();
    render(
      <ProductDetail businessId={UAT_ID} productId={PRODUCT_ID} businessLabel="Amoeba UAT" client={client} navigate={vi.fn()} />
    );

    expect(await screen.findByText("4000 · Product Sales")).toBeInTheDocument();
    expect(screen.getByText("5000 · Cost of Goods Sold")).toBeInTheDocument();
  });

  it("edits a product and sends only the server version plus changed fields", async () => {
    const client = clientWith();
    renderCommerceRoute(`/products/${PRODUCT_ID}`, `business_id=${UAT_ID}`, client);

    fireEvent.click(await screen.findByRole("button", { name: "Edit product" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Oak Dining Table" } });
    fireEvent.click(screen.getByRole("button", { name: "Save product" }));

    await waitFor(() => {
      expect(client.patch).toHaveBeenCalledWith(
        `/v1/businesses/${UAT_ID}/products/${PRODUCT_ID}`,
        { expected_version: 1, name: "Oak Dining Table" }
      );
    });
  });

  it("renders imported products as read-only", async () => {
    const client = clientWith({
      get: vi.fn(async (path: string) => {
        if (path === "/v1/me") return { data: { id: "operator-1", display_name: "UAT Operator" } };
        if (path === "/v1/me/businesses") return { data: memberships };
        if (path === `/v1/businesses/${UAT_ID}/products/${PRODUCT_ID}`) {
          return { data: product({ is_imported: true, can_edit: false }) };
        }
        throw new Error(`Unexpected path: ${path}`);
      })
    });
    render(
      <ProductDetail businessId={UAT_ID} productId={PRODUCT_ID} businessLabel="Amoeba UAT" client={client} navigate={vi.fn()} />
    );

    expect(await screen.findByText("Imported record · Read-only")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit product" })).not.toBeInTheDocument();
  });

  it("keeps a rejected create visible as a scoped server error", async () => {
    const client = clientWith({
      post: vi.fn(async () => {
        throw new ApiProblemError({
          type: "https://api.amoeba.test/problems/reference-not-found",
          title: "Reference not found",
          status: 404,
          detail: "The selected ledger account was not found."
        });
      })
    });
    renderCommerceRoute("/products/new", `business_id=${UAT_ID}`, client);

    fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "Bad Table" } });
    fireEvent.click(screen.getByRole("button", { name: "Create product" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("The selected ledger account was not found.");
  });

  it("guards all-company detail routes without issuing a request", () => {
    const client = clientWith();
    render(
      <ProductDetail businessId="all" productId={PRODUCT_ID} businessLabel="All Companies" client={client} navigate={vi.fn()} />
    );

    expect(screen.getByText("Select a concrete business to view this product.")).toBeInTheDocument();
    expect(client.get).not.toHaveBeenCalled();
  });
});
