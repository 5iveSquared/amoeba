import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { GmailInbox } from "@/components/commerce/GmailInbox";
import { GmailSettings } from "@/components/commerce/GmailSettings";
import type { GmailConnection } from "@/components/commerce/types";
import type { GmailScanResult, GmailSyncHealth } from "@/lib/gmail-sync";

/**
 * What a person sees when Gmail sync has quietly stopped.
 *
 * The incident: a business's connection was `active`, its token had refreshed
 * that morning, and `inbox_synced_through` was forty days old with 237 inbox
 * messages behind it. No push watch had ever been registered and nothing was
 * polling, so the only trigger left was the Scan button — and nothing on the
 * screen said any of that. The user saw an empty bill list and a healthy
 * connection, and concluded Amoeba was broken.
 *
 * Every test here is a sentence that was missing from the UI.
 */

const UAT_ID = "10000000-0000-0000-0000-000000000001";
const GMAIL_PATH = `/v1/businesses/${UAT_ID}/connectors/gmail`;
const INBOX_PATH = `${GMAIL_PATH}/inbox`;
const SCAN_PATH = `${GMAIL_PATH}/scan`;
const SENDERS_PATH = `${GMAIL_PATH}/trusted-senders`;

/** The API sets `response_model_exclude_none=True`: a null field is absent. */
function staleSync(overrides: Partial<GmailSyncHealth> = {}): GmailSyncHealth {
  return {
    inbox_synced_through: "2026-08-30T12:00:00Z",
    hours_behind: 40 * 24,
    is_stale: true,
    stale_after_hours: 24,
    push_configured: true,
    push_registered: false,
    can_scan: true,
    backlog_estimate: 237,
    scan_limit: 50,
    ...overrides
  };
}

function freshSync(overrides: Partial<GmailSyncHealth> = {}): GmailSyncHealth {
  return {
    inbox_synced_through: "2026-10-09T11:00:00Z",
    hours_behind: 0.5,
    is_stale: false,
    stale_after_hours: 24,
    push_configured: true,
    push_registered: true,
    pubsub_watch_expiry: "2026-10-15T00:00:00Z",
    can_scan: true,
    scan_limit: 50,
    ...overrides
  };
}

function connection(sync: GmailSyncHealth | undefined): GmailConnection {
  return {
    id: "3ca0e7a4-0000-0000-0000-000000000001",
    business_id: UAT_ID,
    gmail_address: "owner@example.com",
    is_active: true,
    status: "active",
    token_expires_at: "2026-10-09T13:00:00Z",
    inbox_synced_through: sync?.inbox_synced_through,
    created_at: "2026-06-18T23:17:04.195640Z",
    sync
  };
}

function expiredConnection(): GmailConnection {
  return {
    id: "af6c0e03-0000-0000-0000-000000000002",
    business_id: UAT_ID,
    gmail_address: "owner@example.com",
    is_active: false,
    status: "needs_reauth",
    needs_reauth_at: "2026-10-01T00:00:00Z",
    created_at: "2026-06-01T23:17:04.195640Z"
  };
}

function scanResult(overrides: Partial<GmailScanResult> = {}): GmailScanResult {
  return {
    found: 3,
    classified: 50,
    remaining: 187,
    unread: 0,
    complete: false,
    synced_through: "2026-09-03T08:00:00Z",
    ...overrides
  };
}

function makeClient(): AmoebaApiClient {
  return {
    get: vi.fn(async (path: string) => {
      if (path === INBOX_PATH) return { data: { pending_review: [], auto_drafted: [] } };
      return { data: [] };
    }),
    post: vi.fn(async () => ({ data: scanResult() })),
    patch: vi.fn(),
    delete: vi.fn(async () => ({ data: {} })),
    upload: vi.fn(),
    downloadBlob: vi.fn()
  } as unknown as AmoebaApiClient;
}

function clientWith(parts: Partial<Record<keyof AmoebaApiClient, unknown>>): AmoebaApiClient {
  return { ...makeClient(), ...parts } as unknown as AmoebaApiClient;
}

beforeEach(() => {
  // GmailSettings reads window.location on connect; jsdom cannot navigate.
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { href: "", search: "", pathname: "/" }
  });
});

describe("the inbox tab says why it is empty", () => {
  it("reports how long ago the inbox was read and how much may be waiting", async () => {
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={makeClient()}
        connection={connection(staleSync())}
        onConnectionChanged={vi.fn()}
      />
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Gmail inbox is behind");
    expect(alert).toHaveTextContent(/last synced 40 days ago/i);
    expect(alert).toHaveTextContent(/237 messages may be waiting/i);
    // The empty list is explained rather than presented as a result.
    expect(screen.queryByText(/No flagged emails/i)).not.toBeInTheDocument();
  });

  it("puts a Scan button in the banner, not only in the header", async () => {
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={makeClient()}
        connection={connection(staleSync())}
        onConnectionChanged={vi.fn()}
      />
    );

    const alert = await screen.findByRole("alert");
    expect(alert.querySelector("button")).toBeTruthy();
    expect(screen.getByRole("button", { name: /scan now/i })).toBeEnabled();
  });

  it("says a bounded scan left work behind, so the button gets pressed again", async () => {
    const post = vi.fn(async () => ({ data: scanResult() }));
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={clientWith({ post })}
        connection={connection(staleSync())}
        onConnectionChanged={vi.fn()}
      />
    );

    fireEvent.click(await screen.findByRole("button", { name: /scan now/i }));

    await waitFor(() => expect(post).toHaveBeenCalledWith(SCAN_PATH, {}));
    // "Found 3 new items" on its own is true and useless: 187 messages are
    // still unread and nothing would have said so.
    expect(await screen.findByText(/classified 50 messages, 187 still waiting/i)).toBeInTheDocument();
  });

  it("says the inbox is up to date when a scan actually finished", async () => {
    const post = vi.fn(async () => ({
      data: scanResult({ found: 1, classified: 4, remaining: 0, complete: true })
    }));
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={clientWith({ post })}
        connection={connection(staleSync())}
        onConnectionChanged={vi.fn()}
      />
    );

    fireEvent.click(await screen.findByRole("button", { name: /scan now/i }));

    expect(await screen.findByText(/now up to date/i)).toBeInTheDocument();
    expect(screen.queryByText(/still waiting/i)).not.toBeInTheDocument();
  });

  it("re-reads the connection after a scan so the banner cannot go stale itself", async () => {
    const onConnectionChanged = vi.fn();
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={makeClient()}
        connection={connection(staleSync())}
        onConnectionChanged={onConnectionChanged}
      />
    );

    fireEvent.click(await screen.findByRole("button", { name: /scan now/i }));

    await waitFor(() => expect(onConnectionChanged).toHaveBeenCalled());
  });

  it("says so when the deployment has no push at all", async () => {
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={makeClient()}
        connection={connection(staleSync({ push_configured: false }))}
        onConnectionChanged={vi.fn()}
      />
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/push updates are not set up/i);
    expect(alert).toHaveTextContent(/scanning is the only way/i);
  });

  it("says a watch is missing when push exists but this mailbox has none", async () => {
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={makeClient()}
        connection={connection(staleSync({ push_configured: true, push_registered: false }))}
        onConnectionChanged={vi.fn()}
      />
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(/no push watch is registered/i);
  });

  it("stays quiet about a mailbox that is actually current", async () => {
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={makeClient()}
        connection={connection(freshSync())}
        onConnectionChanged={vi.fn()}
      />
    );

    expect(await screen.findByText(/No flagged emails/i)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  /**
   * An older backend omits `sync` entirely. Absent must mean "not known", which
   * renders nothing — a banner invented from a missing field would tell every
   * healthy mailbox it was forty days behind.
   */
  it("renders nothing about sync when the API did not report any", async () => {
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={makeClient()}
        connection={connection(undefined)}
        onConnectionChanged={vi.fn()}
      />
    );

    expect(await screen.findByText(/No flagged emails/i)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  /**
   * An expired grant is the more specific and more actionable explanation, so
   * it wins — and it must not appear alongside a staleness banner that invites
   * a scan the backend would answer with a 404.
   */
  it("prefers the expired-grant banner over the staleness one", async () => {
    render(
      <GmailInbox
        businessId={UAT_ID}
        client={makeClient()}
        connection={expiredConnection()}
        onConnectionChanged={vi.fn()}
      />
    );

    const alerts = await screen.findAllByRole("alert");
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toHaveTextContent("Gmail connection expired");
  });
});

describe("the gmail tab stops calling a stale connection healthy", () => {
  function renderSettings(conn: GmailConnection, client: AmoebaApiClient, onConnectionChanged = vi.fn()) {
    render(
      <GmailSettings
        businessId={UAT_ID}
        client={client}
        connection={conn}
        onConnectionChanged={onConnectionChanged}
      />
    );
    return { onConnectionChanged };
  }

  it("shows how far the inbox has been read, not only when it was connected", async () => {
    const get = vi.fn(async (path: string) => {
      if (path === SENDERS_PATH) return { data: [] };
      return { data: [] };
    });

    renderSettings(connection(staleSync()), clientWith({ get }));

    expect(await screen.findByText("Inbox read through")).toBeInTheDocument();
    expect(screen.getByText("New mail arrives")).toBeInTheDocument();
    expect(screen.getByText(/this mailbox has no watch yet/i)).toBeInTheDocument();
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Gmail inbox is behind");
    expect(alert).toHaveTextContent(/237 messages may be waiting/i);
  });

  it("admits when an inbox has never been scanned at all", async () => {
    const never = staleSync({ inbox_synced_through: undefined, hours_behind: undefined, backlog_estimate: undefined });

    renderSettings(connection(never), makeClient());

    expect(await screen.findByText("Never scanned")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(/never been scanned/i);
  });

  it("catches the inbox up from this tab and re-reads the connection", async () => {
    const post = vi.fn(async () => ({ data: scanResult({ found: 2, classified: 50, remaining: 137 }) }));
    const { onConnectionChanged } = renderSettings(
      connection(staleSync()),
      clientWith({ post })
    );

    fireEvent.click(await screen.findByRole("button", { name: /scan now/i }));

    await waitFor(() => expect(post).toHaveBeenCalledWith(SCAN_PATH, {}));
    expect(await screen.findByText(/137 still waiting/i)).toBeInTheDocument();
    await waitFor(() => expect(onConnectionChanged).toHaveBeenCalled());
  });

  it("reports a failed scan instead of leaving the button spinning", async () => {
    const post = vi.fn(async () => {
      throw new Error("Gmail said no.");
    });

    renderSettings(connection(staleSync()), clientWith({ post }));

    fireEvent.click(await screen.findByRole("button", { name: /scan now/i }));

    expect(await screen.findByText(/scan failed/i)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: /scan now/i })).toBeEnabled());
  });

  it("says nothing alarming about a healthy, watched mailbox", async () => {
    renderSettings(connection(freshSync()), makeClient());

    expect(await screen.findByText("Inbox read through")).toBeInTheDocument();
    expect(screen.getByText(/automatically, watch until/i)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  /**
   * The three push states, which used to share one sentence.
   *
   * "By scanning only" was shown both to a deployment with no Pub/Sub topic
   * and to a mailbox that simply had not been armed yet. They are fixed in
   * different places — the first under Settings → Setup, the second by a job
   * that runs daily and needs nobody — so the screen has to tell them apart.
   */
  it("names the expiry of a watch that is actually live", async () => {
    renderSettings(connection(freshSync()), makeClient());

    expect(await screen.findByText(/automatically, watch until \w+ \d+, 2026/i)).toBeInTheDocument();
    expect(screen.queryByText(/Settings → Setup/)).not.toBeInTheDocument();
    expect(screen.queryByText(/no live watch/i)).not.toBeInTheDocument();
  });

  it("says a configured deployment has not armed this mailbox yet", async () => {
    const unwatched = freshSync({ push_registered: false, pubsub_watch_expiry: undefined });

    renderSettings(connection(unwatched), makeClient());

    expect(await screen.findByText(/this mailbox has no watch yet/i)).toBeInTheDocument();
    expect(screen.getByText(/daily watch renewal arms it/i)).toBeInTheDocument();
    // Nothing to do in Setup: the topic is already there.
    expect(screen.queryByText(/Settings → Setup/)).not.toBeInTheDocument();
  });

  it("points at Settings → Setup when the deployment has no push topic", async () => {
    const unconfigured = freshSync({
      push_configured: false,
      push_registered: false,
      pubsub_watch_expiry: undefined
    });

    renderSettings(connection(unconfigured), makeClient());

    expect(await screen.findByText(/push is not set up here/i)).toBeInTheDocument();
    expect(screen.getByText(/Add one under Settings → Setup/)).toBeInTheDocument();
    expect(screen.queryByText(/daily watch renewal arms it/i)).not.toBeInTheDocument();
  });
});
