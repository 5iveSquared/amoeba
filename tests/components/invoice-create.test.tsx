import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { InvoiceForm } from "@/components/commerce/InvoiceForm";
import { InvoiceList } from "@/components/commerce/InvoiceList";
import type { InvoiceSummary } from "@/components/commerce/types";
import { ApiHttpError } from "@/lib/api";
import { multiplyMoney, sumMoney } from "@/lib/money";
import { resetCommerceNavigation } from "@/tests/components/commerce-test-utils";

const UAT_ID = "10000000-0000-0000-0000-000000000001";
const CUSTOMER_ID = "40000000-0000-0000-0000-000000000004";
const TAX_CODE_ID = "90000000-0000-0000-0000-000000000011";

/** The route the customer picker must call — `/parties` is never mounted. */
const CUSTOMERS_PATH = `/v1/businesses/${UAT_ID}/customers?limit=100`;
/** Sales-side codes only; the purchase side would be the wrong direction. */
const TAX_CODES_PATH = `/v1/businesses/${UAT_ID}/tax-codes?direction=output`;
const INVOICES_PATH = `/v1/businesses/${UAT_ID}/invoices`;

function customer(overrides: Record<string, unknown> = {}) {
  return {
    id: CUSTOMER_ID,
    party_type: "organization" as const,
    display_name: "Northwind Trading",
    legal_name: null,
    roles: ["customer"] as Array<"customer">,
    version: 1,
    is_imported: false,
    can_edit: true,
    ...overrides
  };
}

function taxCode(overrides: Record<string, unknown> = {}) {
  return {
    id: TAX_CODE_ID,
    tax_code: "ST-825",
    name: "Sales Tax 8.25%",
    direction: "output",
    ...overrides
  };
}

/** The draft the server returns — every money figure at `numeric(20,6)`. */
function createdInvoice(overrides: Record<string, unknown> = {}) {
  return {
    id: "aaaaaaaa-0000-0000-0000-000000000001",
    business_id: UAT_ID,
    invoice_number: "INV-000001",
    customer_id: CUSTOMER_ID,
    customer_name: "Northwind Trading",
    status: "draft",
    issue_date: "2026-03-10",
    due_date: "2026-04-09",
    currency: "USD",
    subtotal: "300.000000",
    tax_total: "24.750000",
    total: "324.750000",
    amount_paid: "0.000000",
    amount_due: "324.750000",
    version: 1,
    can_post: true,
    can_send: true,
    can_record_payment: false,
    can_void: true,
    lines: [],
    ...overrides
  };
}

function apiClient(overrides: Partial<AmoebaApiClient> = {}): AmoebaApiClient {
  return {
    get: vi.fn(async (path: string) => {
      if (path === CUSTOMERS_PATH) return { data: [customer()] };
      if (path === TAX_CODES_PATH) return { data: [taxCode()] };
      throw new Error(`Unexpected path: ${path}`);
    }),
    post: vi.fn(async () => ({ data: createdInvoice() })),
    patch: vi.fn(),
    delete: vi.fn(),
    upload: vi.fn(),
    downloadBlob: vi.fn(),
    ...overrides
  } as unknown as AmoebaApiClient;
}

function renderInvoiceForm(
  client: AmoebaApiClient,
  onSuccess: (invoice: unknown) => void = vi.fn()
) {
  return render(
    <InvoiceForm
      businessId={UAT_ID}
      client={client}
      onSuccess={onSuccess as never}
      onCancel={vi.fn()}
    />
  );
}

/** Fill the first line and pick the customer, the minimum for a valid post. */
async function fillMinimumInvoice(
  { description = "Consulting", quantity = "3", unitPrice = "100.00" } = {}
) {
  fireEvent.change(await screen.findByLabelText("Customer *"), {
    target: { value: CUSTOMER_ID }
  });
  fireEvent.change(screen.getByLabelText("Line 1 description"), {
    target: { value: description }
  });
  fireEvent.change(screen.getByLabelText("Line 1 quantity"), {
    target: { value: quantity }
  });
  fireEvent.change(screen.getByLabelText("Line 1 unit price"), {
    target: { value: unitPrice }
  });
}

function postedBody(client: AmoebaApiClient) {
  const calls = (client.post as unknown as { mock: { calls: unknown[][] } }).mock.calls;
  return calls[0][1] as Record<string, unknown>;
}

describe("invoice form reference data", () => {
  beforeEach(() => {
    resetCommerceNavigation();
  });

  it("loads customers from the customers endpoint", async () => {
    const client = apiClient();

    renderInvoiceForm(client);

    expect(
      await screen.findByRole("option", { name: "Northwind Trading" })
    ).toBeInTheDocument();
    expect(client.get).toHaveBeenCalledWith(CUSTOMERS_PATH);
  });

  it("never requests the unmounted /parties route", async () => {
    const client = apiClient();

    renderInvoiceForm(client);

    await waitFor(() => expect(client.get).toHaveBeenCalled());
    const calls = (client.get as unknown as { mock: { calls: [string][] } }).mock.calls;
    for (const [path] of calls) {
      expect(path).not.toContain("/parties");
    }
  });

  it("stays within the server's customer limit cap of 100", async () => {
    const client = apiClient();

    renderInvoiceForm(client);

    await waitFor(() => expect(client.get).toHaveBeenCalledWith(CUSTOMERS_PATH));
    const limit = Number(
      new URLSearchParams(CUSTOMERS_PATH.split("?")[1] ?? "").get("limit")
    );
    expect(limit).toBeLessThanOrEqual(100);
  });

  it("offers only sales-side tax codes on a line", async () => {
    const client = apiClient();

    renderInvoiceForm(client);

    expect(
      await screen.findByRole("option", { name: "ST-825 · Sales Tax 8.25%" })
    ).toBeInTheDocument();
    expect(client.get).toHaveBeenCalledWith(TAX_CODES_PATH);
    // "No tax" stays available: an untaxed invoice is a valid invoice.
    expect(screen.getByRole("option", { name: "— No tax —" })).toBeInTheDocument();
  });

  it("stays usable when the tax codes cannot be loaded", async () => {
    const client = apiClient({
      get: vi.fn(async (path: string) => {
        if (path === CUSTOMERS_PATH) return { data: [customer()] };
        throw new ApiHttpError(500, "boom", "Internal Server Error");
      }) as unknown as AmoebaApiClient["get"]
    });

    renderInvoiceForm(client);

    await screen.findByRole("option", { name: "Northwind Trading" });
    await waitFor(() =>
      expect(screen.getByLabelText("Line 1 tax code")).not.toBeDisabled()
    );
    expect(screen.getByRole("button", { name: /create invoice/i })).toBeEnabled();
  });

  it("shows an error state when the customer fetch fails", async () => {
    const client = apiClient({
      get: vi.fn(async () => {
        throw new ApiHttpError(404, '{"detail":"Not Found"}', "Not Found");
      }) as unknown as AmoebaApiClient["get"]
    });

    renderInvoiceForm(client);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load customers.");
    expect(screen.getByRole("button", { name: /retry/i })).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: "Customers unavailable" }).closest("select")
    ).toBeDisabled();
  });
});

describe("invoice form submission", () => {
  beforeEach(() => {
    resetCommerceNavigation();
  });

  it("posts the standalone payload the server expects", async () => {
    const client = apiClient();
    renderInvoiceForm(client);
    await fillMinimumInvoice();

    fireEvent.change(screen.getByLabelText("Issue Date"), {
      target: { value: "2026-03-10" }
    });
    fireEvent.change(screen.getByLabelText("Due Date"), {
      target: { value: "2026-04-09" }
    });
    fireEvent.change(screen.getByLabelText("Line 1 tax code"), {
      target: { value: TAX_CODE_ID }
    });
    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    await waitFor(() => expect(client.post).toHaveBeenCalledTimes(1));
    const calls = (client.post as unknown as { mock: { calls: unknown[][] } }).mock.calls;
    expect(calls[0][0]).toBe(INVOICES_PATH);
    expect(postedBody(client)).toEqual({
      customer_id: CUSTOMER_ID,
      currency: "USD",
      issue_date: "2026-03-10",
      due_date: "2026-04-09",
      customer_notes: undefined,
      lines: [
        {
          description: "Consulting",
          quantity: "3",
          unit_price: "100.00",
          tax_code_id: TAX_CODE_ID
        }
      ]
    });
  });

  it("sends no order_id and no money it did not compute", async () => {
    const client = apiClient();
    renderInvoiceForm(client);
    await fillMinimumInvoice();

    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    await waitFor(() => expect(client.post).toHaveBeenCalled());
    const body = postedBody(client);
    // Standalone creation; `order_id` would make the server copy an order instead.
    expect(body).not.toHaveProperty("order_id");
    for (const field of ["subtotal", "tax_total", "total", "amount_paid", "amount_due"]) {
      expect(body).not.toHaveProperty(field);
    }
    const lines = body.lines as Array<Record<string, unknown>>;
    for (const field of ["subtotal", "tax_amount", "total", "discount_amount"]) {
      expect(lines[0]).not.toHaveProperty(field);
    }
  });

  it("drops empty lines and keeps the described ones in order", async () => {
    const client = apiClient();
    renderInvoiceForm(client);
    await fillMinimumInvoice();

    fireEvent.click(screen.getByRole("button", { name: /add line/i }));
    fireEvent.click(screen.getByRole("button", { name: /add line/i }));
    // Line 2 is left blank on purpose; line 3 is filled in.
    fireEvent.change(screen.getByLabelText("Line 3 description"), {
      target: { value: "Shipping" }
    });
    fireEvent.change(screen.getByLabelText("Line 3 quantity"), {
      target: { value: "1" }
    });
    fireEvent.change(screen.getByLabelText("Line 3 unit price"), {
      target: { value: "19.99" }
    });
    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    await waitFor(() => expect(client.post).toHaveBeenCalled());
    const lines = postedBody(client).lines as Array<Record<string, unknown>>;
    expect(lines.map((line) => line.description)).toEqual(["Consulting", "Shipping"]);
  });

  it("lands on the new invoice's detail page", async () => {
    const onSuccess = vi.fn();
    const client = apiClient();
    renderInvoiceForm(client, onSuccess);
    await fillMinimumInvoice();

    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    await waitFor(() => expect(onSuccess).toHaveBeenCalledTimes(1));
    expect(onSuccess.mock.calls[0][0]).toMatchObject({
      id: "aaaaaaaa-0000-0000-0000-000000000001",
      invoice_number: "INV-000001",
      status: "draft"
    });
  });

  it("shows a server 422 inline and leaves the form usable", async () => {
    const client = apiClient({
      post: vi.fn(async () => {
        throw new ApiHttpError(
          422,
          '{"type":"tax-policy-unresolved","detail":"No tax rate is in effect on 2026-03-10 for this tax code."}',
          "Unprocessable Entity"
        );
      }) as unknown as AmoebaApiClient["post"]
    });
    const onSuccess = vi.fn();
    renderInvoiceForm(client, onSuccess);
    await fillMinimumInvoice();

    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("422");
    expect(alert).toHaveTextContent("tax-policy-unresolved");
    expect(onSuccess).not.toHaveBeenCalled();
    // `saving` is reset in a finally, so the button comes back.
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /create invoice/i })).toBeEnabled()
    );
    expect(screen.getByLabelText("Line 1 description")).toHaveValue("Consulting");
  });

  it("posts nothing without a customer", async () => {
    // The picker is `required`, as it is on the order and bill forms, so the
    // browser stops the submission and names the field itself. The handler's
    // own `Select a customer.` guard stays behind it for a programmatic
    // submit; what matters here is that no invoice is created either way.
    const client = apiClient();
    renderInvoiceForm(client);
    await screen.findByRole("option", { name: "Northwind Trading" });
    fireEvent.change(screen.getByLabelText("Line 1 description"), {
      target: { value: "Consulting" }
    });

    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    await waitFor(() => expect(client.post).not.toHaveBeenCalled());
    const picker = screen.getByLabelText("Customer *");
    expect(picker).toBeRequired();
    expect(picker).toBeInvalid();
  });

  it("requires at least one described line", async () => {
    const client = apiClient();
    renderInvoiceForm(client);
    fireEvent.change(await screen.findByLabelText("Customer *"), {
      target: { value: CUSTOMER_ID }
    });

    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Add at least one line item"
    );
    expect(client.post).not.toHaveBeenCalled();
  });

  it("refuses a quantity that is not a number", async () => {
    const client = apiClient();
    renderInvoiceForm(client);
    await fillMinimumInvoice({ quantity: "two" });

    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Quantity and unit price must be numbers"
    );
    expect(client.post).not.toHaveBeenCalled();
  });

  it("posts nothing when the due date precedes the issue date", async () => {
    // The server rejects this payload (`due_date_not_before_issue_date`), so
    // the form must not send it. The due date carries `min={issueDate}`, which
    // the browser enforces before the handler's own check is reached.
    const client = apiClient();
    renderInvoiceForm(client);
    await fillMinimumInvoice();
    fireEvent.change(screen.getByLabelText("Issue Date"), {
      target: { value: "2026-03-10" }
    });
    fireEvent.change(screen.getByLabelText("Due Date"), {
      target: { value: "2026-03-09" }
    });

    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    await waitFor(() => expect(client.post).not.toHaveBeenCalled());
    const dueDate = screen.getByLabelText("Due Date");
    expect(dueDate).toHaveAttribute("min", "2026-03-10");
    expect(dueDate).toBeInvalid();
  });

  it("posts a due date on or after the issue date", async () => {
    const client = apiClient();
    renderInvoiceForm(client);
    await fillMinimumInvoice();
    fireEvent.change(screen.getByLabelText("Issue Date"), {
      target: { value: "2026-03-10" }
    });
    fireEvent.change(screen.getByLabelText("Due Date"), {
      target: { value: "2026-03-10" }
    });

    fireEvent.click(screen.getByRole("button", { name: /create invoice/i }));

    await waitFor(() => expect(client.post).toHaveBeenCalled());
    expect(postedBody(client)).toMatchObject({
      issue_date: "2026-03-10",
      due_date: "2026-03-10"
    });
  });
});

describe("invoice form running total", () => {
  beforeEach(() => {
    resetCommerceNavigation();
  });

  it("computes line money as exact decimal strings, not floats", () => {
    // `3 * 0.07` is 0.21000000000000002 as a double.
    expect(multiplyMoney("3", "0.07")).toBe("0.210000");
    // `0.1 + 0.2` is 0.30000000000000004 as a double.
    expect(sumMoney(["0.100000", "0.200000"])).toBe("0.300000");
    // Half-up at the schema's scale, the way `services/calculations.py` rounds.
    expect(multiplyMoney("1", "0.0000005")).toBe("0.000001");
    // Beyond a double's 15 significant digits, still exact.
    expect(multiplyMoney("3", "33333333333333.333333")).toBe("99999999999999.999999");
    // A half-typed figure is not zero.
    expect(multiplyMoney("1.", "2")).toBeNull();
    expect(sumMoney(["1", "abc"])).toBeNull();
  });

  it("shows a line total a float would have rounded the other way", async () => {
    // 3 × 0.075 is exactly 0.225, which rounds to $0.23. As a double the
    // product is 0.22499999999999998, which renders as $0.22.
    renderInvoiceForm(apiClient());
    await fillMinimumInvoice({ quantity: "3", unitPrice: "0.075" });

    expect(screen.getByTestId("invoice-subtotal")).toHaveTextContent("$0.23");
    expect(screen.getByTestId("invoice-total")).toHaveTextContent("$0.23");
  });

  it("sums the described lines and ignores the blank ones", async () => {
    renderInvoiceForm(apiClient());
    await fillMinimumInvoice({ quantity: "3", unitPrice: "100.00" });

    fireEvent.click(screen.getByRole("button", { name: /add line/i }));
    fireEvent.change(screen.getByLabelText("Line 2 description"), {
      target: { value: "Shipping" }
    });
    fireEvent.change(screen.getByLabelText("Line 2 quantity"), {
      target: { value: "1" }
    });
    fireEvent.change(screen.getByLabelText("Line 2 unit price"), {
      target: { value: "19.99" }
    });
    fireEvent.click(screen.getByRole("button", { name: /add line/i }));

    expect(screen.getByTestId("invoice-subtotal")).toHaveTextContent("$319.99");
    // Tax is the server's; the footer says so rather than guessing a rate.
    expect(screen.getByText(/Tax is calculated by the server/i)).toBeInTheDocument();
  });

  it("refuses to show a total it cannot compute", async () => {
    renderInvoiceForm(apiClient());
    await fillMinimumInvoice({ unitPrice: "12." });

    expect(screen.getByTestId("invoice-subtotal")).toHaveTextContent("—");
    expect(screen.getByTestId("invoice-total")).toHaveTextContent("—");
  });

  it("re-denominates the running total when the currency changes", async () => {
    renderInvoiceForm(apiClient());
    await fillMinimumInvoice({ quantity: "2", unitPrice: "10.00" });

    fireEvent.change(screen.getByLabelText("Currency"), { target: { value: "GBP" } });

    expect(screen.getByTestId("invoice-total")).toHaveTextContent("£20.00");
  });
});

function invoice(overrides: Partial<InvoiceSummary> = {}): InvoiceSummary {
  return {
    id: "aaaaaaaa-0000-0000-0000-000000000001",
    business_id: UAT_ID,
    business_name: "Amoeba UAT",
    invoice_number: "INV-000001",
    order_number: null,
    customer_name: "Northwind Trading",
    status: "draft",
    issue_date: "2026-03-10",
    due_date: "2026-04-09",
    currency: "USD",
    total: "324.750000",
    amount_paid: "0.000000",
    amount_due: "324.750000",
    ...overrides
  };
}

function renderInvoiceList(
  invoices: InvoiceSummary[] | null,
  navigate = vi.fn(),
  businessId = UAT_ID
) {
  render(
    <InvoiceList
      businessId={businessId}
      businessLabel="Amoeba UAT"
      invoices={invoices}
      loading={false}
      error={null}
      onRetry={vi.fn()}
      navigate={navigate}
    />
  );
  return navigate;
}

describe("invoice list create action", () => {
  beforeEach(() => {
    resetCommerceNavigation();
  });

  it("offers creation from the header", () => {
    const navigate = renderInvoiceList([invoice()]);

    fireEvent.click(screen.getByRole("button", { name: /new invoice/i }));

    expect(navigate).toHaveBeenCalledWith("/invoices/new", UAT_ID);
  });

  it("offers both creation paths from the empty state", () => {
    const navigate = renderInvoiceList([]);

    // Manual creation, which the empty state used not to mention at all.
    const createButtons = screen.getAllByRole("button", { name: /new invoice/i });
    expect(createButtons.length).toBeGreaterThan(0);
    fireEvent.click(createButtons[createButtons.length - 1]);
    expect(navigate).toHaveBeenCalledWith("/invoices/new", UAT_ID);

    // And the order path, which must keep working.
    fireEvent.click(screen.getByRole("button", { name: /go to orders/i }));
    expect(navigate).toHaveBeenCalledWith("/orders", UAT_ID);
    expect(screen.getByText(/confirm a sale order/i)).toBeInTheDocument();
  });

  it("keeps one h1 on the route", () => {
    renderInvoiceList([invoice()]);

    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("does not offer creation across all businesses", () => {
    renderInvoiceList([], vi.fn(), "all");

    expect(screen.queryByRole("button", { name: /new invoice/i })).not.toBeInTheDocument();
  });
});
