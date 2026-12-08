import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AppProviders } from "@/components/AppProviders";
import { ConsentScreen, OAuthConsent } from "@/components/oauth/OAuthConsent";

const getSession = vi.fn();

vi.mock("@/lib/supabase", () => ({
  getSupabaseBrowserClient: () => ({
    auth: {
      getSession,
      onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
      oauth: { getAuthorizationDetails: vi.fn() }
    }
  })
}));

vi.stubEnv("NEXT_PUBLIC_AMOEBA_API_URL", "https://api.example.test");

const details = {
  authorization_id: "auth-123",
  redirect_uri: "https://claude.ai/api/mcp/auth_callback",
  client: { id: "client-1", name: "Claude", uri: "https://claude.ai", logo_uri: "" },
  user: { id: "user-1", email: "owner@example.com" },
  scope: ""
};

function oauthApi(overrides: Partial<Record<string, unknown>> = {}) {
  return {
    getAuthorizationDetails: vi.fn(async () => ({ data: details, error: null })),
    approveAuthorization: vi.fn(async () => ({
      data: { redirect_url: "https://claude.ai/api/mcp/auth_callback?code=abc" },
      error: null
    })),
    denyAuthorization: vi.fn(async () => ({
      data: { redirect_url: "https://claude.ai/api/mcp/auth_callback?error=access_denied" },
      error: null
    })),
    ...overrides
  };
}

describe("OAuthConsent", () => {
  it("renders client and redirect host", async () => {
    render(<OAuthConsent authorizationId="auth-123" oauth={oauthApi()} navigate={vi.fn()} />);

    expect(await screen.findByText("Claude")).toBeInTheDocument();
    expect(screen.getByText("claude.ai")).toBeInTheDocument();
    expect(screen.getByText("owner@example.com")).toBeInTheDocument();
  });

  it("allow calls approveAuthorization with the id", async () => {
    const oauth = oauthApi();
    const navigate = vi.fn();
    render(<OAuthConsent authorizationId="auth-123" oauth={oauth} navigate={navigate} />);

    fireEvent.click(await screen.findByRole("button", { name: "Allow" }));

    expect(oauth.approveAuthorization).toHaveBeenCalledWith("auth-123", { skipBrowserRedirect: true });
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith("https://claude.ai/api/mcp/auth_callback?code=abc")
    );
  });

  it("deny calls denyAuthorization", async () => {
    const oauth = oauthApi();
    const navigate = vi.fn();
    render(<OAuthConsent authorizationId="auth-123" oauth={oauth} navigate={navigate} />);

    fireEvent.click(await screen.findByRole("button", { name: "Deny" }));

    expect(oauth.denyAuthorization).toHaveBeenCalledWith("auth-123", { skipBrowserRedirect: true });
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith(
        "https://claude.ai/api/mcp/auth_callback?error=access_denied"
      )
    );
    expect(oauth.approveAuthorization).not.toHaveBeenCalled();
  });

  it("missing authorization_id shows an error, no buttons", () => {
    const oauth = oauthApi();
    render(<OAuthConsent authorizationId={null} oauth={oauth} navigate={vi.fn()} />);

    expect(screen.getByRole("alert")).toHaveTextContent(/no authorization request/i);
    expect(screen.queryByRole("button", { name: "Allow" })).not.toBeInTheDocument();
    expect(oauth.getAuthorizationDetails).not.toHaveBeenCalled();
  });

  it("a request Supabase refuses shows an error, no buttons", async () => {
    const oauth = oauthApi({
      getAuthorizationDetails: vi.fn(async () => ({ data: null, error: new Error("expired") }))
    });
    render(<OAuthConsent authorizationId="auth-123" oauth={oauth} navigate={vi.fn()} />);

    expect(await screen.findByRole("alert")).toHaveTextContent(/expired or is not valid/i);
    expect(screen.queryByRole("button", { name: "Allow" })).not.toBeInTheDocument();
  });

  it("an already-approved client goes straight back", async () => {
    const navigate = vi.fn();
    const oauth = oauthApi({
      getAuthorizationDetails: vi.fn(async () => ({
        data: { redirect_url: "https://claude.ai/api/mcp/auth_callback?code=again" },
        error: null
      }))
    });
    render(<OAuthConsent authorizationId="auth-123" oauth={oauth} navigate={navigate} />);

    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith("https://claude.ai/api/mcp/auth_callback?code=again")
    );
  });

  it("signed-out user is sent to sign-in", async () => {
    getSession.mockResolvedValue({ data: { session: null } });

    render(
      <AppProviders>
        <ConsentScreen authorizationId="auth-123" />
      </AppProviders>
    );

    expect(await screen.findByRole("heading", { name: "Sign in to Amoeba" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Allow" })).not.toBeInTheDocument();
  });
});
