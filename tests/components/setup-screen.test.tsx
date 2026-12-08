import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { GmailSettings } from "@/components/commerce/GmailSettings";
import { SetupScreen } from "@/components/setup/SetupScreen";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import type { SetupClient } from "@/lib/setup";

/**
 * Rows as the API sends them: never a value, at most a hint, and `configured`
 * plus `source` describing where the effective value comes from.
 */
type Row = Record<string, unknown>;

const FRONTEND_URL = "https://books.example.com";

function rows(overrides: Record<string, Row | null> = {}): Row[] {
  const base: Record<string, Row> = {
    google_client_id: {
      key: "google_client_id",
      label: "Google OAuth client ID",
      description: "Without it, connecting Gmail fails at Google before any consent screen.",
      source: "database",
      configured: true,
      hint: "9137…apps.googleusercontent.com",
      required_for: ["Gmail"],
      editable: true,
      secret: false
    },
    google_client_secret: {
      key: "google_client_secret",
      label: "Google OAuth client secret",
      description: "Without it, the token exchange after consent fails.",
      source: "unset",
      configured: false,
      hint: null,
      required_for: ["Gmail"],
      editable: true,
      secret: true
    },
    anthropic_api_key: {
      key: "anthropic_api_key",
      label: "Anthropic API key",
      description: "Without it, no agent runs and no email is classified.",
      source: "environment",
      configured: true,
      hint: null,
      required_for: ["agents", "email classification"],
      editable: true,
      secret: true
    },
    frontend_url: {
      key: "frontend_url",
      label: "Frontend URL",
      description: "The Gmail callback URL is derived from it.",
      source: "database",
      configured: true,
      hint: FRONTEND_URL,
      required_for: ["Gmail"],
      editable: true,
      secret: false
    },
    in_app_scheduler: {
      key: "in_app_scheduler",
      label: "Run the schedule inside the app",
      description:
        "Off by default: this deployment's scheduled jobs are expected to be called from outside.",
      source: "unset",
      configured: false,
      hint: "off",
      required_for: ["the Gmail sweep when nothing external calls it"],
      editable: true,
      secret: false,
      kind: "boolean"
    },
    token_encryption_key: {
      key: "token_encryption_key",
      label: "Token encryption key",
      description: "Without it nothing can be stored encrypted.",
      source: "environment",
      configured: true,
      hint: null,
      required_for: ["Gmail", "Stripe"],
      editable: false,
      secret: true
    },
    google_scheduler_token: {
      key: "google_scheduler_token",
      label: "Scheduler token",
      description: "Without it the scheduled endpoints refuse to run.",
      source: "unset",
      configured: false,
      hint: null,
      required_for: ["scheduled sync"],
      editable: false,
      secret: true
    }
  };
  for (const [key, value] of Object.entries(overrides)) {
    if (value === null) delete base[key];
    else base[key] = { ...base[key], ...value };
  }
  return Object.values(base);
}

function setupClient(
  parts: Partial<Record<"get" | "put" | "delete", unknown>> = {},
  data: Row[] = rows()
): SetupClient {
  return {
    get: vi.fn(async () => ({ data })),
    put: vi.fn(async () => ({ data: data[0] })),
    delete: vi.fn(async () => ({ data: null })),
    ...parts
  } as unknown as SetupClient;
}

function renderSetup(client: SetupClient) {
  render(<SetupScreen client={client} />);
  return client;
}

describe("SetupScreen", () => {
  it("renders each of the three states, and exactly one heading", async () => {
    renderSetup(setupClient());

    // Two env, two stored, two missing — every state a deployment can be in.
    expect(await screen.findAllByText("Set in environment")).toHaveLength(2);
    expect(screen.getAllByText("Set in app")).toHaveLength(2);
    expect(screen.getAllByText("Not set")).toHaveLength(2);
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });

  it("says what breaks without each setting", async () => {
    renderSetup(setupClient());

    expect(
      await screen.findByText(/no agent runs and no email is classified/i)
    ).toBeInTheDocument();
    expect(screen.getByText(/Needed for: agents, email classification/i)).toBeInTheDocument();
  });

  it("says the environment wins, and offers no way to change an env-set value", async () => {
    renderSetup(setupClient());

    expect(await screen.findByText(/an environment variable always wins/i)).toBeInTheDocument();
    // Anthropic's key is editable in principle, but it is set in the environment
    // here, so this screen must not pretend it can be overridden.
    expect(screen.queryByRole("button", { name: /Anthropic API key/i })).toBeNull();
  });

  it("never renders a secret, even one the server sent back in a hint", async () => {
    // The contract says secrets carry no hint. If one ever does — a backend
    // change, a mistake — this screen still must not print it.
    const client = setupClient({}, rows({ anthropic_api_key: { hint: "sk-ant-LEAKED-VALUE" } }));
    renderSetup(client);

    expect(await screen.findByText("Anthropic API key")).toBeInTheDocument();
    expect(screen.queryByText(/LEAKED/)).toBeNull();
    expect(document.body.textContent).not.toContain("sk-ant-LEAKED-VALUE");
  });

  it("saves through PUT and then re-reads, rather than trusting its own copy", async () => {
    const put = vi.fn(async (_path: string, _body: unknown) => ({ data: rows()[3] }));
    const client = setupClient({ put });
    renderSetup(client);

    fireEvent.click(await screen.findByRole("button", { name: /edit frontend url/i }));
    fireEvent.change(screen.getByLabelText("Frontend URL"), {
      target: { value: "https://books.example.com" }
    });
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));

    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    expect(put.mock.calls[0][0]).toBe("/v1/setup/frontend_url");
    expect(put.mock.calls[0][1]).toEqual({ value: "https://books.example.com" });
    // The callback URL shown on the Google rows is derived from this value, so
    // the whole list is read again instead of being patched in place.
    await waitFor(() => expect(client.get).toHaveBeenCalledTimes(2));
  });

  it("does not send an empty value", async () => {
    const put = vi.fn();
    const client = setupClient({ put });
    renderSetup(client);

    fireEvent.click(await screen.findByRole("button", { name: /edit frontend url/i }));
    expect(screen.getByRole("button", { name: /^save$/i })).toBeDisabled();
    expect(put).not.toHaveBeenCalled();
  });

  it("clears a stored value through DELETE and re-reads", async () => {
    const remove = vi.fn(async (_path: string) => ({ data: null }));
    const client = setupClient({ delete: remove });
    renderSetup(client);

    fireEvent.click(await screen.findByRole("button", { name: /clear frontend url/i }));

    await waitFor(() => expect(remove).toHaveBeenCalledTimes(1));
    expect(remove.mock.calls[0][0]).toBe("/v1/setup/frontend_url");
    await waitFor(() => expect(client.get).toHaveBeenCalledTimes(2));
  });

  it("repeats the server's refusal on a 403 and leaves the row read-only", async () => {
    const put = vi.fn().mockRejectedValue({
      status: 403,
      detail: "You do not hold deployment.configure in this workspace."
    });
    const client = setupClient({ put });
    renderSetup(client);

    fireEvent.click(await screen.findByRole("button", { name: /edit frontend url/i }));
    fireEvent.change(screen.getByLabelText("Frontend URL"), {
      target: { value: "https://books.example.com" }
    });
    fireEvent.click(screen.getByRole("button", { name: /^save$/i }));

    expect(
      await screen.findByText(/You do not hold deployment.configure in this workspace\./)
    ).toBeInTheDocument();
    // Read-only afterwards: the permission is deployment-wide, so no row keeps
    // offering a write that will be refused the same way.
    expect(screen.queryByRole("button", { name: /edit frontend url/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /clear frontend url/i })).toBeNull();
    expect(document.querySelectorAll("input")).toHaveLength(0);
    expect(
      screen.getByText(/Changing a deployment setting needs the/i)
    ).toBeInTheDocument();
  });

  it("gives the env-only settings instructions and no input at all", async () => {
    renderSetup(setupClient());

    expect(await screen.findByText("Token encryption key")).toBeInTheDocument();
    expect(screen.getByText("Scheduler token")).toBeInTheDocument();
    expect(screen.getAllByText(/cannot be set in the app/i)).toHaveLength(2);
    expect(screen.getByText("AMOEBA_TOKEN_ENCRYPTION_KEY=…")).toBeInTheDocument();
    expect(screen.getByText("AMOEBA_GOOGLE_SCHEDULER_TOKEN=…")).toBeInTheDocument();
    // The reason each is env-only, not just the fact of it.
    expect(screen.getByText(/protect nothing/i)).toBeInTheDocument();
    expect(screen.getByText(/before any database read/i)).toBeInTheDocument();
    // Nothing is in edit mode, and the two env-only rows can never enter it.
    expect(document.querySelectorAll("input")).toHaveLength(0);
    expect(
      screen.queryByRole("button", { name: /^(add|edit|clear) token encryption key$/i })
    ).toBeNull();
    expect(screen.queryByRole("button", { name: /^add scheduler token$/i })).toBeNull();
  });

  it("builds the Google callback URL from the frontend URL", async () => {
    const writeText = vi.fn();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    renderSetup(setupClient());

    expect(
      await screen.findByText(`${FRONTEND_URL}/api/gmail/callback`)
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /google cloud/i })).toHaveAttribute(
      "href",
      "https://console.cloud.google.com/apis/credentials"
    );
    expect(screen.getByText(/registers its own OAuth client/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /copy the callback url/i }));
    expect(writeText).toHaveBeenCalledWith(`${FRONTEND_URL}/api/gmail/callback`);
  });

  it("will not invent a callback URL when the frontend URL is unset", async () => {
    renderSetup(
      setupClient({}, rows({ frontend_url: { source: "unset", configured: false, hint: null } }))
    );

    expect(await screen.findByText(/callback URL is built from the frontend URL/i)).toBeInTheDocument();
    expect(screen.queryByText(/\/api\/gmail\/callback/)).toBeNull();
  });

  it("shows an error with a retry when the setup call fails", async () => {
    const get = vi
      .fn()
      .mockRejectedValueOnce({ detail: "Setup is temporarily unavailable." })
      .mockResolvedValue({ data: rows() });
    const client = setupClient({ get });
    renderSetup(client);

    expect(await screen.findByText(/could not read this deployment/i)).toBeInTheDocument();
    expect(screen.getByText("Setup is temporarily unavailable.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /try again/i }));

    expect(await screen.findAllByText("Set in app")).toHaveLength(2);
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("accepts the row shape the server actually sends", async () => {
    // One sentence for `required_for`, an `env_var`, and no `secret` field —
    // the screen still has to render it, and still must not print a hint for a
    // key it knows to be secret.
    const client = setupClient({}, [
      {
        key: "anthropic_api_key",
        label: "Anthropic API key",
        description: "Every agent run and every classified email needs it.",
        source: "unset",
        configured: false,
        hint: null,
        required_for: "Agent runs, and Gmail bill classification",
        editable: true,
        env_var: "ANTHROPIC_API_KEY"
      },
      {
        key: "token_encryption_key",
        label: "Token encryption key",
        description: "Environment only.",
        source: "unset",
        configured: false,
        hint: null,
        required_for: "Storing any credential at all",
        editable: false,
        env_var: "AMOEBA_TOKEN_ENCRYPTION_KEY"
      }
    ]);
    renderSetup(client);

    expect(
      await screen.findByText(/Needed for: Agent runs, and Gmail bill classification/i)
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /add anthropic api key/i })).toBeInTheDocument();
    // env-only, from `editable` alone, with the server's own variable name.
    expect(screen.getByText("AMOEBA_TOKEN_ENCRYPTION_KEY=…")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /^add token encryption key$/i })
    ).toBeNull();
  });

  // ── The one row that is a choice rather than a credential ────────────────

  it("renders the in-app scheduler as a switch, not a field to type into", async () => {
    renderSetup(setupClient());

    expect(await screen.findByText("Run the schedule inside the app")).toBeInTheDocument();
    expect(screen.getByText("Off")).toBeInTheDocument();
    // No input, and no "Add"/"Edit": on and off are the only two values, so
    // nobody should be guessing at a spelling.
    expect(
      screen.queryByRole("button", { name: /^(add|edit) run the schedule inside the app$/i })
    ).toBeNull();
    // And it says when the change lands, because turning it on needs the API
    // to restart and turning it off does not.
    expect(screen.getByText(/takes effect when the API next starts/i)).toBeInTheDocument();
  });

  it("turns the scheduler on through the same write as every other setting", async () => {
    // Which is the point: it is a deployment change, so it goes through
    // `deployment.configure` rather than around it.
    const put = vi.fn(async (_path: string, _body: unknown) => ({ data: rows()[4] }));
    const client = setupClient({ put });
    renderSetup(client);

    fireEvent.click(await screen.findByRole("button", { name: /^turn on run the schedule/i }));

    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    expect(put.mock.calls[0][0]).toBe("/v1/setup/in_app_scheduler");
    expect(put.mock.calls[0][1]).toEqual({ value: "on" });
  });

  it("offers to turn it off again when it is on", async () => {
    const put = vi.fn(async (_path: string, _body: unknown) => ({ data: rows()[4] }));
    const client = setupClient(
      { put },
      rows({ in_app_scheduler: { source: "database", configured: true, hint: "on" } })
    );
    renderSetup(client);

    expect(await screen.findByText("On")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^turn off run the schedule/i }));

    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    expect(put.mock.calls[0][1]).toEqual({ value: "off" });
  });

  it("does not count a switch left at its default among the missing settings", async () => {
    // A deployment that uses Cloud Scheduler has chosen off. Counting that as
    // an unset setting would leave this screen nagging about it forever.
    renderSetup(setupClient());

    expect(await screen.findByText(/2 settings are not set/i)).toBeInTheDocument();
  });

  it("will not let a switch be turned on by someone without the permission", async () => {
    const put = vi.fn().mockRejectedValue({
      status: 403,
      detail: "You do not hold deployment.configure in this workspace."
    });
    const client = setupClient({ put });
    renderSetup(client);

    fireEvent.click(await screen.findByRole("button", { name: /^turn on run the schedule/i }));

    expect(
      await screen.findByText(/You do not hold deployment.configure in this workspace\./)
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^turn on run the schedule/i })).toBeNull();
  });

  it("renders a thinly described row rather than dropping it", async () => {
    // The backend is being written alongside this screen. A row missing
    // `secret`, `source` or `required_for` still has to be usable, and a row
    // with no hint must never be guessed at.
    const client = setupClient({}, [{ key: "anthropic_api_key", configured: false }]);
    renderSetup(client);

    expect(await screen.findByText("Anthropic API key")).toBeInTheDocument();
    expect(screen.getByText("Not set")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /add anthropic api key/i })).toBeInTheDocument();
  });
});

// ── The Connections side: don't send an empty client id to Google ─────────────

function gmailClient(setupRows: Row[] | Error): AmoebaApiClient {
  return {
    get: vi.fn(async (path: string) => {
      if (path === "/v1/setup") {
        if (setupRows instanceof Error) throw setupRows;
        return { data: setupRows };
      }
      return { data: [] };
    }),
    post: vi.fn(async () => ({ data: {} })),
    put: vi.fn(async () => ({ data: {} })),
    patch: vi.fn(),
    delete: vi.fn(async () => ({ data: {} })),
    upload: vi.fn(),
    downloadBlob: vi.fn()
  } as unknown as AmoebaApiClient;
}

describe("Gmail connect, when the deployment has no OAuth client", () => {
  const BUSINESS = "10000000-0000-0000-0000-000000000001";

  it("points at Setup instead of offering a connect that fails at Google", async () => {
    render(
      <GmailSettings
        businessId={BUSINESS}
        client={gmailClient(rows({ google_client_id: { source: "unset", configured: false } }))}
        connection={null}
      />
    );

    const link = await screen.findByRole("link", { name: /Gmail needs the Google OAuth client/i });
    expect(link).toHaveAttribute("href", "/settings/setup");
    expect(screen.queryByRole("button", { name: /connect gmail/i })).toBeNull();
  });

  it("still offers Connect when the setup call fails", async () => {
    // A status call that cannot answer must not block a deployment that is
    // configured perfectly well.
    render(
      <GmailSettings
        businessId={BUSINESS}
        client={gmailClient(new Error("network down"))}
        connection={null}
      />
    );

    expect(await screen.findByRole("button", { name: /connect gmail/i })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /open setup/i })).toBeNull();
  });

  it("offers Connect when the client is configured", async () => {
    render(
      <GmailSettings
        businessId={BUSINESS}
        client={gmailClient(
          rows({ google_client_secret: { source: "database", configured: true } })
        )}
        connection={null}
      />
    );

    expect(await screen.findByRole("button", { name: /connect gmail/i })).toBeInTheDocument();
  });
});
