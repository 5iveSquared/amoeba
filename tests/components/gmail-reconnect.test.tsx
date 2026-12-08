import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { FinanceView } from "@/components/commerce/FinanceView";
import { GmailInbox } from "@/components/commerce/GmailInbox";
import { GmailSettings } from "@/components/commerce/GmailSettings";
import type { EmailInboxItem, GmailConnection } from "@/components/commerce/types";
import { ApiHttpError } from "@/lib/api";

const UAT_ID = "10000000-0000-0000-0000-000000000001";
const GMAIL_PATH = `/v1/businesses/${UAT_ID}/connectors/gmail`;
const AUTH_URL_PATH = `${GMAIL_PATH}/auth-url`;
const SENDERS_PATH = `${GMAIL_PATH}/trusted-senders`;
const NEEDS_REAUTH_AT = "2026-08-16T23:17:05.112820Z";

/** Same formatter the component uses — asserting on it keeps the test timezone-agnostic. */
function fmtDate(iso: string) {
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(new Date(iso));
}

/**
 * The API sets `response_model_exclude_none=True`, so nullable fields are
 * absent rather than null. These fixtures mirror the real wire format.
 */
function activeConnection(): GmailConnection {
  return {
    id: "3ca0e7a4-0000-0000-0000-000000000001",
    business_id: UAT_ID,
    gmail_address: "owner@example.com",
    is_active: true,
    status: "active",
    token_expires_at: "2026-08-19T00:17:04.195640Z",
    created_at: "2026-08-18T23:17:04.195640Z"
  };
}

function expiredConnection(): GmailConnection {
  return {
    id: "af6c0e03-0000-0000-0000-000000000002",
    business_id: UAT_ID,
    gmail_address: "owner@example.com",
    is_active: false,
    status: "needs_reauth",
    needs_reauth_at: NEEDS_REAUTH_AT,
    token_expires_at: "2026-08-16T22:00:00.000000Z",
    created_at: "2026-08-01T23:17:04.195640Z"
  };
}

function makeClient(parts: Partial<Record<keyof AmoebaApiClient, unknown>> = {}): AmoebaApiClient {
  return {
    get: vi.fn(async () => ({ data: [] })),
    post: vi.fn(async () => ({ data: {} })),
    patch: vi.fn(),
    delete: vi.fn(async () => ({ data: {} })),
    upload: vi.fn(),
    downloadBlob: vi.fn(),
    ...parts
  } as unknown as AmoebaApiClient;
}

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

const realLocation = window.location;
const realConfirm = window.confirm;

beforeEach(() => {
  // `connect()` assigns window.location.href; jsdom cannot navigate, so stand in
  // a plain object and read back what the component tried to open.
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { href: "", search: "", pathname: "/" }
  });
  window.confirm = vi.fn(() => true);
});

afterEach(() => {
  Object.defineProperty(window, "location", { configurable: true, value: realLocation });
  window.confirm = realConfirm;
});

function navigatedTo() {
  return (window.location as unknown as { href: string }).href;
}

function renderSettings(
  connection: GmailConnection | null,
  client: AmoebaApiClient,
  onConnectionChanged = vi.fn()
) {
  render(
    <GmailSettings
      businessId={UAT_ID}
      client={client}
      connection={connection}
      onConnectionChanged={onConnectionChanged}
    />
  );
  return { onConnectionChanged };
}

describe("gmail settings connection states", () => {
  it("offers Connect when there is no connection at all", () => {
    renderSettings(null, makeClient());

    expect(screen.getByRole("button", { name: /connect gmail/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /disconnect/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows the connected panel and no warning while the connection is active", async () => {
    const get = vi.fn(async (path: string) => {
      if (path === SENDERS_PATH) return { data: [] };
      throw new Error(`Unexpected path: ${path}`);
    });

    renderSettings(activeConnection(), makeClient({ get }));

    expect(await screen.findByText("owner@example.com")).toBeInTheDocument();
    expect(screen.getByText("Connected since")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /disconnect/i })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(/connection expired/i)).not.toBeInTheDocument();
  });

  it("warns and offers Reconnect when the connection needs reauth", async () => {
    const get = vi.fn(async (path: string) => {
      if (path === SENDERS_PATH) return { data: [] };
      throw new Error(`Unexpected path: ${path}`);
    });

    renderSettings(expiredConnection(), makeClient({ get }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Gmail connection expired");
    expect(alert).toHaveTextContent("owner@example.com");
    expect(alert).toHaveTextContent(`since ${fmtDate(NEEDS_REAUTH_AT)}`);
    // The active panel must not render alongside the warning.
    expect(screen.queryByText("Connected since")).not.toBeInTheDocument();
  });

  it("starts the OAuth flow again from the Reconnect button", async () => {
    const get = vi.fn(async (path: string) => {
      if (path === SENDERS_PATH) return { data: [] };
      if (path === AUTH_URL_PATH) return { data: { url: "https://accounts.google.com/o/oauth2/auth?state=x" } };
      throw new Error(`Unexpected path: ${path}`);
    });

    renderSettings(expiredConnection(), makeClient({ get }));

    fireEvent.click(await screen.findByRole("button", { name: /reconnect gmail/i }));

    await waitFor(() => expect(get).toHaveBeenCalledWith(AUTH_URL_PATH));
    await waitFor(() => expect(navigatedTo()).toBe("https://accounts.google.com/o/oauth2/auth?state=x"));
  });

  /**
   * Regression guard: gating Disconnect on `status === "active"` would strand a
   * live token in the database and a live grant at Google, because the user
   * would have to reconnect before being allowed to revoke.
   */
  it("still lets the user disconnect an expired connection", async () => {
    const get = vi.fn(async (path: string) => {
      if (path === SENDERS_PATH) return { data: [] };
      throw new Error(`Unexpected path: ${path}`);
    });
    const del = vi.fn(async () => ({ data: {} }));
    const { onConnectionChanged } = renderSettings(expiredConnection(), makeClient({ get, delete: del }));

    const disconnect = await screen.findByRole("button", { name: /disconnect/i });
    expect(disconnect).toBeEnabled();
    fireEvent.click(disconnect);

    await waitFor(() => expect(del).toHaveBeenCalledWith(GMAIL_PATH));
    await waitFor(() => expect(onConnectionChanged).toHaveBeenCalled());
  });

  /**
   * `connectionLoading` exists so this tab does not flash "Connect Gmail" at
   * someone who is already connected: `connection` is null on the very first
   * render whether or not a connection exists, and only the flag can tell the
   * two apart. Deleting the gate is invisible without this test.
   */
  it("says nothing about the connection while the parent is still fetching it", () => {
    render(
      <GmailSettings
        businessId={UAT_ID}
        client={makeClient()}
        connection={null}
        connectionLoading
        onConnectionChanged={vi.fn()}
      />
    );

    expect(screen.getByText(/loading gmail connection/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /connect gmail/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /disconnect/i })).not.toBeInTheDocument();
  });

  /**
   * `needs_reauth_at ?` and not `!== null`. The route sets
   * `response_model_exclude_none=True`, so a field with no value is *absent*
   * from the JSON rather than null — and nothing in the schema forces a
   * `needs_reauth` row to carry a timestamp. `!== null` is true for
   * `undefined`, so the mistake renders "since Invalid Date" and is silently
   * wrong in exactly the state this banner exists to describe.
   */
  it("omits the date when an expired connection carries no needs_reauth_at", async () => {
    const get = vi.fn(async (path: string) => {
      if (path === SENDERS_PATH) return { data: [] };
      throw new Error(`Unexpected path: ${path}`);
    });
    const { needs_reauth_at: _omitted, ...withoutTimestamp } = expiredConnection();

    renderSettings(withoutTimestamp, makeClient({ get }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Gmail connection expired");
    expect(alert).not.toHaveTextContent(/invalid date/i);
    expect(alert).not.toHaveTextContent(/since/i);
  });

  /**
   * Fix for the error path that recreated the very conflation this feature
   * removed: a failed status request is not "no connection", and rendering
   * Connect Gmail over one tells a connected business it has none — and
   * invites an OAuth round trip that fixes nothing.
   */
  it("admits it could not read the status instead of offering Connect", async () => {
    const onConnectionChanged = vi.fn();
    render(
      <GmailSettings
        businessId={UAT_ID}
        client={makeClient()}
        connection={null}
        connectionError
        onConnectionChanged={onConnectionChanged}
      />
    );

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(/could not check whether gmail is connected/i);
    expect(screen.queryByRole("button", { name: /connect gmail/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /disconnect/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    await waitFor(() => expect(onConnectionChanged).toHaveBeenCalled());
  });
});

describe("gmail inbox expired-connection banner", () => {
  function emptyInboxClient() {
    return makeClient({ get: vi.fn(async () => ({ data: { pending_review: [], auto_drafted: [] } })) });
  }

  it("explains the empty inbox instead of claiming there is nothing to flag", async () => {
    render(
      <GmailInbox businessId={UAT_ID} client={emptyInboxClient()} connection={expiredConnection()} onConnectionChanged={vi.fn()} />
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Gmail connection expired");
    expect(alert).toHaveTextContent("owner@example.com");
    expect(screen.queryByText(/No flagged emails/i)).not.toBeInTheDocument();
  });

  /**
   * Scanning without a live grant is not a Google outage: `scan_gmail_inbox`
   * looks the connection up with `is_active = true`, an expired one is not,
   * and the route answers 404 `gmail-not-connected` — "No active Gmail
   * connection found for this business." That is the never-connected wording,
   * the exact lie this feature exists to stop telling, so the button never
   * gets to ask.
   */
  it("disables Sync Gmail, which would only earn the never-connected 404", async () => {
    render(
      <GmailInbox businessId={UAT_ID} client={emptyInboxClient()} connection={expiredConnection()} onConnectionChanged={vi.fn()} />
    );

    await screen.findByRole("alert");
    expect(screen.getByRole("button", { name: /sync gmail/i })).toBeDisabled();
    // Refresh still reads our own database, so it stays usable.
    expect(screen.getByRole("button", { name: /refresh inbox/i })).toBeEnabled();
  });

  it("keeps the ordinary empty state for a healthy connection", async () => {
    render(
      <GmailInbox businessId={UAT_ID} client={emptyInboxClient()} connection={activeConnection()} onConnectionChanged={vi.fn()} />
    );

    expect(await screen.findByText(/No flagged emails/i)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /sync gmail/i })).toBeEnabled();
  });

  /**
   * `connection` is null on the first render of every business and stays null
   * forever for one that never connected — its most common value by far, and
   * the one no test covered. Deriving `needsReauth` from anything falsy-by-
   * default (`!connection?.is_active` being the obvious slip) tells a business
   * that never connected that its connection expired, and names `undefined` as
   * the mailbox it can no longer read.
   */
  it("says nothing about expiry for a business that never connected", async () => {
    render(
      <GmailInbox businessId={UAT_ID} client={emptyInboxClient()} connection={null} onConnectionChanged={vi.fn()} />
    );

    expect(await screen.findByText(/No flagged emails/i)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByText(/connection expired/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/undefined/i)).not.toBeInTheDocument();
    // Nothing is known to be wrong, so nothing is taken away.
    expect(screen.getByRole("button", { name: /sync gmail/i })).toBeEnabled();
  });

  it("admits it could not read the status rather than showing a clean empty inbox", async () => {
    const onConnectionChanged = vi.fn();
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={emptyInboxClient()}
        connection={null}
        connectionError
        onConnectionChanged={onConnectionChanged}
      />
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/could not check this business/i);
    expect(screen.queryByText(/No flagged emails/i)).not.toBeInTheDocument();
    // An unknown status is not a known-bad one, so the scan may still work.
    expect(screen.getByRole("button", { name: /sync gmail/i })).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    await waitFor(() => expect(onConnectionChanged).toHaveBeenCalled());
  });

  /** A grant known to be dead is the more specific answer, so it wins. */
  it("prefers the expired warning over the unreadable status", async () => {
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={emptyInboxClient()}
        connection={expiredConnection()}
        connectionError
        onConnectionChanged={vi.fn()}
      />
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Gmail connection expired");
    expect(screen.queryByText(/could not check this business/i)).not.toBeInTheDocument();
  });

  it("warns above stale items that outlived the connection", async () => {
    const client = makeClient({
      get: vi.fn(async () => ({ data: { pending_review: [inboxItem()], auto_drafted: [] } }))
    });

    render(
      <GmailInbox businessId={UAT_ID} client={client} connection={expiredConnection()} onConnectionChanged={vi.fn()} />
    );

    expect(await screen.findByText("Supplier Co")).toBeInTheDocument();
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Gmail connection expired");
    // The row actions other tests rely on are untouched.
    expect(screen.getByRole("button", { name: /^dismiss email from/i })).toBeEnabled();
  });

  it("re-checks the connection when Gmail refuses a sync", async () => {
    const client = makeClient({
      get: vi.fn(async () => ({ data: { pending_review: [], auto_drafted: [] } })),
      post: vi.fn(async () => {
        throw new ApiHttpError(502, "bad gateway", "Bad Gateway");
      })
    });
    const onConnectionChanged = vi.fn();

    render(
      <GmailInbox businessId={UAT_ID} client={client} connection={activeConnection()} onConnectionChanged={onConnectionChanged} />
    );

    fireEvent.click(await screen.findByRole("button", { name: /sync gmail/i }));

    await waitFor(() => expect(onConnectionChanged).toHaveBeenCalled());
    expect(await screen.findByRole("alert")).toHaveTextContent("Sync failed.");
  });
});

/**
 * FinanceView owns the single fetch both Gmail tabs read, so it owns the three
 * states they render: a connection, no connection, and no answer. Everything
 * below goes through the real tab bar rather than the child props, because the
 * unwrapping (`r.data ?? null`) and the loading and error flags are its code
 * and are not reachable any other way.
 */
describe("finance view gmail connection loading", () => {
  const INBOX_PATH = `${GMAIL_PATH}/inbox`;

  /** Routes the paths FinanceView touches; `gmail` decides the status answer. */
  function financeClient(gmail: () => Promise<{ data?: GmailConnection }>) {
    const get = vi.fn(async (path: string) => {
      if (path === GMAIL_PATH) return gmail();
      if (path === INBOX_PATH) return { data: { pending_review: [], auto_drafted: [] } };
      if (path === SENDERS_PATH) return { data: [] };
      if (path.includes("/accounting/")) return { data: null };
      throw new Error(`Unexpected path: ${path}`);
    });
    return { client: makeClient({ get }), get };
  }

  function openTab(name: RegExp) {
    fireEvent.click(screen.getByRole("button", { name }));
  }

  function renderFinance(client: AmoebaApiClient) {
    render(<FinanceView businessId={UAT_ID} businessLabel="Reconnect Co" client={client} />);
  }

  it("reads a live connection through to the Gmail tab", async () => {
    const { client } = financeClient(async () => ({ data: activeConnection() }));
    renderFinance(client);

    openTab(/^Gmail$/);

    expect(await screen.findByText("Connected account")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /disconnect/i })).toBeInTheDocument();
  });

  /**
   * A business with no connection gets `{}` — `response_model_exclude_none`
   * drops the null `data` key entirely rather than sending `{"data": null}`,
   * so `r.data` is `undefined` and only `?? null` normalises it.
   */
  it("treats a body with no data key as no connection", async () => {
    const { client } = financeClient(async () => ({}));
    renderFinance(client);

    openTab(/^Gmail$/);

    expect(await screen.findByRole("button", { name: /connect gmail/i })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  /**
   * The bug this fix removes. A 500, an expired session, or being offline used
   * to land in a bare `catch { setConnection(null) }`, and both tabs then drew
   * a failure as the never-connected empty state — the same conflation the
   * `status` column removed from the database, recreated at the client. The
   * status endpoint is built never to fail with the state, so a failure means
   * we know nothing, and both tabs have to say so.
   */
  it("reports an unreadable status instead of no connection, on both tabs", async () => {
    const { client } = financeClient(async () => {
      throw new ApiHttpError(500, "boom", "Internal Server Error");
    });
    renderFinance(client);

    openTab(/^Gmail$/);

    const settingsAlert = await screen.findByRole("alert");
    expect(settingsAlert).toHaveTextContent(/status unavailable/i);
    expect(screen.queryByRole("button", { name: /connect gmail/i })).not.toBeInTheDocument();

    openTab(/^Inbox$/);

    const inboxAlert = await screen.findByRole("alert");
    expect(inboxAlert).toHaveTextContent(/status unavailable/i);
    expect(screen.queryByText(/No flagged emails/i)).not.toBeInTheDocument();
  });

  it("recovers when the retry succeeds", async () => {
    let fail = true;
    const { client } = financeClient(async () => {
      if (fail) throw new ApiHttpError(500, "boom", "Internal Server Error");
      return { data: activeConnection() };
    });
    renderFinance(client);

    openTab(/^Gmail$/);
    await screen.findByRole("alert");

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));

    expect(await screen.findByText("Connected account")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
