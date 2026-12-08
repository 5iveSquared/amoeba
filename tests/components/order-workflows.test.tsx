import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { GmailInbox } from "@/components/commerce/GmailInbox";
import { OrderForm } from "@/components/commerce/OrderForm";
import type { EmailInboxItem } from "@/components/commerce/types";
import { ApiHttpError } from "@/lib/api";
import { resetCommerceNavigation } from "@/tests/components/commerce-test-utils";

const UAT_ID = "10000000-0000-0000-0000-000000000001";
const CUSTOMER_ID = "40000000-0000-0000-0000-000000000004";

/** The route the customer picker must call — `/parties` is never mounted. */
const CUSTOMERS_PATH = `/v1/businesses/${UAT_ID}/customers?limit=100`;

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

function orderFormClient(get: AmoebaApiClient["get"]): AmoebaApiClient {
  return {
    get,
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    upload: vi.fn(),
    downloadBlob: vi.fn()
  } as unknown as AmoebaApiClient;
}

function renderOrderForm(client: AmoebaApiClient) {
  return render(
    <OrderForm
      businessId={UAT_ID}
      client={client}
      onSuccess={vi.fn()}
      onCancel={vi.fn()}
      navigate={vi.fn()}
    />
  );
}

describe("order form customer picker", () => {
  beforeEach(() => {
    resetCommerceNavigation();
  });

  it("loads customers from the customers endpoint", async () => {
    const get = vi.fn(async (path: string) => {
      if (path === CUSTOMERS_PATH) return { data: [customer()] };
      throw new Error(`Unexpected path: ${path}`);
    });

    renderOrderForm(orderFormClient(get as unknown as AmoebaApiClient["get"]));

    expect(await screen.findByRole("option", { name: "Northwind Trading" })).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith(CUSTOMERS_PATH);
  });

  it("never requests the unmounted /parties route", async () => {
    const get = vi.fn(async () => ({ data: [customer()] }));

    renderOrderForm(orderFormClient(get as unknown as AmoebaApiClient["get"]));

    await waitFor(() => expect(get).toHaveBeenCalled());
    for (const [path] of get.mock.calls as unknown as Array<[string]>) {
      expect(path).not.toContain("/parties");
    }
  });

  it("stays within the server's limit cap of 100", async () => {
    const get = vi.fn(async () => ({ data: [] }));

    renderOrderForm(orderFormClient(get as unknown as AmoebaApiClient["get"]));

    await waitFor(() => expect(get).toHaveBeenCalled());
    const [path] = (get.mock.calls as unknown as Array<[string]>)[0];
    const limit = Number(new URLSearchParams(path.split("?")[1] ?? "").get("limit"));
    expect(limit).toBeLessThanOrEqual(100);
  });

  it("shows an error state when the customer fetch fails", async () => {
    const get = vi.fn(async () => {
      throw new ApiHttpError(404, '{"detail":"Not Found"}', "Not Found");
    });

    renderOrderForm(orderFormClient(get as unknown as AmoebaApiClient["get"]));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not load customers.");
    expect(screen.getByRole("button", { name: /retry/i })).toBeInTheDocument();
    // Distinct from the "no customers yet" state.
    expect(screen.queryByText(/No customers yet/i)).not.toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Customers unavailable" }).closest("select")).toBeDisabled();
  });

  it("recovers when the retry succeeds", async () => {
    let attempt = 0;
    const get = vi.fn(async () => {
      attempt += 1;
      if (attempt === 1) throw new ApiHttpError(404, "Not Found", "Not Found");
      return { data: [customer()] };
    });

    renderOrderForm(orderFormClient(get as unknown as AmoebaApiClient["get"]));

    fireEvent.click(await screen.findByRole("button", { name: /retry/i }));

    expect(await screen.findByRole("option", { name: "Northwind Trading" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("distinguishes an empty customer list from a failure", async () => {
    const get = vi.fn(async () => ({ data: [] }));

    renderOrderForm(orderFormClient(get as unknown as AmoebaApiClient["get"]));

    expect(await screen.findByText(/No customers yet/i)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

function inboxItem(overrides: Partial<EmailInboxItem> = {}): EmailInboxItem {
  return {
    id: "inbox-1",
    business_id: UAT_ID,
    gmail_message_id: "gmail-1",
    sender_email: "billing@supplier.test",
    sender_name: "Supplier Billing",
    subject: "Invoice 4471",
    received_at: "2026-08-10T12:00:00Z",
    classification: "bill",
    extracted_vendor: "Supplier Co",
    extracted_amount: "125.00",
    extracted_currency: "USD",
    extracted_due_date: "2026-09-01",
    status: "pending_review",
    created_at: "2026-08-10T12:00:00Z",
    ...overrides
  };
}

describe("gmail inbox error handling", () => {
  it("keeps the list and buttons usable after a failed approve", async () => {
    const get = vi.fn(async () => ({
      data: { pending_review: [inboxItem()], auto_drafted: [] }
    }));
    const post = vi.fn(async () => {
      throw new ApiHttpError(500, "boom", "Internal Server Error");
    });
    const client = {
      get,
      post,
      patch: vi.fn(),
      delete: vi.fn(),
      upload: vi.fn(),
      downloadBlob: vi.fn()
    } as unknown as AmoebaApiClient;

    render(<GmailInbox businessId={UAT_ID} client={client} />);

    const approve = await screen.findByRole("button", { name: /approve/i });
    fireEvent.click(approve);

    // The error is a banner, not a replacement for the view.
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Failed to approve item.");
    expect(screen.getByText("Supplier Co")).toBeInTheDocument();

    // `busy` must be reset in a finally, so the buttons come back.
    await waitFor(() => expect(screen.getByRole("button", { name: /approve/i })).toBeEnabled());
    expect(screen.getByRole("button", { name: /^dismiss email from/i })).toBeEnabled();
    expect(screen.getByRole("button", { name: /sync gmail/i })).toBeInTheDocument();
  });

  it("lets the user dismiss the error banner", async () => {
    const get = vi.fn(async () => {
      throw new ApiHttpError(502, "bad gateway", "Bad Gateway");
    });
    const client = {
      get,
      post: vi.fn(),
      patch: vi.fn(),
      delete: vi.fn(),
      upload: vi.fn(),
      downloadBlob: vi.fn()
    } as unknown as AmoebaApiClient;

    render(<GmailInbox businessId={UAT_ID} client={client} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load inbox.");
    // Refresh stays reachable — the view is not replaced by the error.
    expect(screen.getByRole("button", { name: /refresh/i })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /dismiss error/i }));
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });
});
