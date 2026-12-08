import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiClientProvider, type AmoebaApiClient } from "@/components/ApiClientProvider";
import {
  StripeConnection,
  type StripeConnectionState
} from "@/components/connectors/StripeConnection";

const BUSINESS_ID = "d3a0d457-30b0-430b-9e19-0ae29cd1ecea";

function connection(overrides: Partial<StripeConnectionState> = {}): StripeConnectionState {
  return {
    id: "conn_1",
    key_last4: "4c2a",
    key_kind: "restricted",
    key_mode: "live",
    stripe_account_id: "acct_1ABC",
    account_name: "Example Trading LLC",
    granted_reads: ["payouts", "balance_transactions", "charges"],
    status: "active",
    created_at: "2026-08-30T12:00:00Z",
    ...overrides
  };
}

function client(overrides: Partial<AmoebaApiClient> = {}): AmoebaApiClient {
  return {
    get: vi.fn().mockResolvedValue({ data: null }),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn().mockResolvedValue({ data: undefined }),
    upload: vi.fn(),
    downloadBlob: vi.fn(),
    ...overrides
  } as AmoebaApiClient;
}

function renderWith(api: AmoebaApiClient) {
  return render(
    <ApiClientProvider client={api}>
      <StripeConnection businessId={BUSINESS_ID} />
    </ApiClientProvider>
  );
}

describe("StripeConnection", () => {
  it("offers to add a key when nothing is connected", async () => {
    renderWith(client());
    expect(await screen.findByRole("button", { name: /add api key/i })).toBeInTheDocument();
  });

  it("steers toward the key that cannot move money, without blocking the other", async () => {
    renderWith(client());
    fireEvent.click(await screen.findByRole("button", { name: /add api key/i }));

    expect(screen.getByText(/recommended/i)).toBeInTheDocument();
    expect(screen.getByText(/cannot create a charge/i)).toBeInTheDocument();
    // The full-access option is still offered — it is the owner's call.
    expect(screen.getByText(/including moving money/i)).toBeInTheDocument();
  });

  it("sends the key and shows the connection it got back", async () => {
    const put = vi.fn().mockResolvedValue({ data: connection() });
    renderWith(client({ put }));

    fireEvent.click(await screen.findByRole("button", { name: /add api key/i }));
    fireEvent.change(screen.getByLabelText(/secret or restricted key/i), {
      target: { value: "rk_live_abcdefghij4c2a" }
    });
    fireEvent.click(screen.getByRole("button", { name: /^connect$/i }));

    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    expect(put.mock.calls[0][1]).toEqual({ api_key: "rk_live_abcdefghij4c2a" });
    expect(await screen.findByText("Example Trading LLC")).toBeInTheDocument();
  });

  it("says plainly whether the connected key can move money", async () => {
    renderWith(client({ get: vi.fn().mockResolvedValue({ data: connection() }) }));
    expect(await screen.findByText(/cannot move money/i)).toBeInTheDocument();

    renderWith(
      client({ get: vi.fn().mockResolvedValue({ data: connection({ key_kind: "secret" }) }) })
    );
    expect(await screen.findByText(/can move money/i)).toBeInTheDocument();
  });

  it("flags a test-mode key, which would otherwise look connected and sync nothing", async () => {
    renderWith(
      client({ get: vi.fn().mockResolvedValue({ data: connection({ key_mode: "test" }) }) })
    );
    expect(await screen.findByText(/test mode/i)).toBeInTheDocument();
  });

  it("names the permissions a restricted key is missing", async () => {
    renderWith(
      client({
        get: vi.fn().mockResolvedValue({ data: connection({ granted_reads: ["charges"] }) })
      })
    );

    expect(await screen.findByText(/cannot read/i)).toBeInTheDocument();
    expect(screen.getByText(/payouts, balance transactions/i)).toBeInTheDocument();
  });

  it("shows the server's own rejection rather than a generic failure", async () => {
    // The server distinguishes a publishable key from an invalid one, and each
    // has a different remedy. Flattening them helps nobody.
    const put = vi.fn().mockRejectedValue({
      detail: "That is a publishable key, which can only identify your account."
    });
    renderWith(client({ put }));

    fireEvent.click(await screen.findByRole("button", { name: /add api key/i }));
    fireEvent.change(screen.getByLabelText(/secret or restricted key/i), {
      target: { value: "pk_live_nope" }
    });
    fireEvent.click(screen.getByRole("button", { name: /^connect$/i }));

    expect(await screen.findByText(/that is a publishable key/i)).toBeInTheDocument();
  });

  it("keeps a rejected key in the field so a truncated paste can be fixed", async () => {
    const put = vi.fn().mockRejectedValue({ detail: "Stripe rejected that key." });
    renderWith(client({ put }));

    fireEvent.click(await screen.findByRole("button", { name: /add api key/i }));
    const field = screen.getByLabelText(/secret or restricted key/i);
    fireEvent.change(field, { target: { value: "rk_live_truncated" } });
    fireEvent.click(screen.getByRole("button", { name: /^connect$/i }));

    await screen.findByText(/stripe rejected that key/i);
    expect(field).toHaveValue("rk_live_truncated");
  });

  it("warns that disconnecting destroys the key", async () => {
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(false);
    renderWith(client({ get: vi.fn().mockResolvedValue({ data: connection() }) }));

    fireEvent.click(await screen.findByRole("button", { name: /disconnect/i }));

    expect(confirmSpy).toHaveBeenCalledWith(expect.stringMatching(/destroyed/i));
    confirmSpy.mockRestore();
  });

  it("never renders the key itself, only its last four", async () => {
    renderWith(client({ get: vi.fn().mockResolvedValue({ data: connection() }) }));
    await screen.findByText("Example Trading LLC");

    expect(document.body.textContent).toContain("4c2a");
    expect(document.body.textContent).not.toContain("rk_live_abcdefghij4c2a");
  });
});
