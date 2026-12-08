import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AuthGate } from "@/components/AuthGate";
import { SessionProvider } from "@/components/SessionProvider";
import { ApiProblemError } from "@/lib/api";

describe("AuthGate", () => {
  it("renders a loading state while the Supabase session is resolving", () => {
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: () => new Promise(() => undefined),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(screen.getByText("Checking your Amoeba session…")).toBeInTheDocument();
    expect(screen.queryByText("Private workspace")).not.toBeInTheDocument();
  });

  it("renders a signed-out state when Supabase has no session", async () => {
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Sign in to Amoeba")).toBeInTheDocument();
    expect(screen.queryByText("Private workspace")).not.toBeInTheDocument();
  });

  it("signs in with normalized email and the entered password", async () => {
    const signInWithPassword = vi.fn().mockResolvedValue({ error: null });
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
            signInWithPassword
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    fireEvent.change(await screen.findByLabelText("Email"), {
      target: { value: "  Owner@Example.COM  " }
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "correct horse battery staple" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => {
      expect(signInWithPassword).toHaveBeenCalledWith({
        email: "owner@example.com",
        password: "correct horse battery staple"
      });
    });
  });

  it("prevents duplicate sign-in submissions while authentication is pending", async () => {
    const signInWithPassword = vi.fn(
      (): Promise<{ error: Error | null }> => new Promise(() => undefined)
    );
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
            signInWithPassword
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    fireEvent.change(await screen.findByLabelText("Email"), {
      target: { value: "owner@example.com" }
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "password" }
    });
    const submit = screen.getByRole("button", { name: "Sign in" });
    fireEvent.click(submit);
    fireEvent.click(submit);

    expect(await screen.findByRole("button", { name: "Signing in…" })).toBeDisabled();
    expect(signInWithPassword).toHaveBeenCalledTimes(1);
  });

  it("shows a generic sign-in failure and clears the password", async () => {
    const signInWithPassword = vi.fn().mockResolvedValue({
      error: new Error("provider detail that must not reach the browser")
    });
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
            signInWithPassword
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    fireEvent.change(await screen.findByLabelText("Email"), {
      target: { value: "owner@example.com" }
    });
    const password = screen.getByLabelText("Password");
    fireEvent.change(password, { target: { value: "wrong password" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Unable to sign in. Check your credentials and try again."
    );
    expect(screen.queryByText(/provider detail/i)).not.toBeInTheDocument();
    expect(password).toHaveValue("");
  });

  it("requests a password reset with a normalized email and shows a generic confirmation", async () => {
    const requestPasswordReset = vi.fn().mockResolvedValue({ error: null });
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
            resetPasswordForEmail: requestPasswordReset
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    fireEvent.click(await screen.findByRole("button", { name: "Forgot password?" }));
    fireEvent.change(await screen.findByLabelText("Email"), {
      target: { value: "  Owner@Example.COM  " }
    });
    fireEvent.click(screen.getByRole("button", { name: "Send reset link" }));

    await waitFor(() => {
      expect(requestPasswordReset).toHaveBeenCalledWith(
        "owner@example.com",
        expect.objectContaining({ redirectTo: expect.any(String) })
      );
    });
    expect(
      await screen.findByText("If that account exists, a reset email is on its way.")
    ).toBeInTheDocument();
  });

  it("shows a generic error and no provider detail when the reset request fails", async () => {
    const requestPasswordReset = vi.fn().mockResolvedValue({
      error: new Error("provider detail that must not reach the browser")
    });
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
            resetPasswordForEmail: requestPasswordReset
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    fireEvent.click(await screen.findByRole("button", { name: "Forgot password?" }));
    fireEvent.change(await screen.findByLabelText("Email"), {
      target: { value: "owner@example.com" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Send reset link" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Unable to send a reset email. Try again in a moment."
    );
    expect(screen.queryByText(/provider detail/i)).not.toBeInTheDocument();
  });

  it("returns from the forgot-password form back to sign in", async () => {
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    fireEvent.click(await screen.findByRole("button", { name: "Forgot password?" }));
    expect(await screen.findByText("Reset your password")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Back to sign in" }));
    expect(await screen.findByText("Sign in to Amoeba")).toBeInTheDocument();
  });

  it("sends an invite-link user to create a password even without a PASSWORD_RECOVERY event", async () => {
    window.history.replaceState({}, "", "/?type=invite&code=invite-code");
    const inviteSession = {
      access_token: "invite-access-token",
      user: { id: "user-1" }
    };

    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: inviteSession } }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByRole("heading", { name: "Create your password" })).toBeInTheDocument();
    expect(window.location.search).toBe("");
    window.history.replaceState({}, "", "/");
  });

  it("lets a recovery-link user create a password before entering the workspace", async () => {
    const recoverySession = {
      access_token: "recovery-access-token",
      user: { id: "user-1" }
    };
    let notifyAuthState: (
      event: string,
      session: typeof recoverySession | null
    ) => void = () => undefined;
    const updateUser = vi.fn().mockResolvedValue({ error: null });

    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: (callback) => {
              notifyAuthState = callback;
              return { data: { subscription: { unsubscribe: () => undefined } } };
            },
            updateUser
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Sign in to Amoeba")).toBeInTheDocument();
    notifyAuthState("PASSWORD_RECOVERY", recoverySession);

    expect(await screen.findByRole("heading", { name: "Create your password" })).toBeInTheDocument();
    expect(screen.queryByText("Private workspace")).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "correct horse battery staple" }
    });
    fireEvent.change(screen.getByLabelText("Confirm new password"), {
      target: { value: "correct horse battery staple" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Create password" }));

    await waitFor(() => {
      expect(updateUser).toHaveBeenCalledWith({
        password: "correct horse battery staple"
      });
    });
    expect(await screen.findByText("Private workspace")).toBeInTheDocument();
  });

  it("rejects mismatched recovery passwords without updating the Supabase user", async () => {
    const recoverySession = {
      access_token: "recovery-access-token",
      user: { id: "user-1" }
    };
    let notifyAuthState: (
      event: string,
      session: typeof recoverySession | null
    ) => void = () => undefined;
    const updateUser = vi.fn().mockResolvedValue({ error: null });

    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: (callback) => {
              notifyAuthState = callback;
              return { data: { subscription: { unsubscribe: () => undefined } } };
            },
            updateUser
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Sign in to Amoeba")).toBeInTheDocument();
    notifyAuthState("PASSWORD_RECOVERY", recoverySession);
    await screen.findByRole("heading", { name: "Create your password" });
    fireEvent.change(screen.getByLabelText("New password"), {
      target: { value: "correct horse battery staple" }
    });
    fireEvent.change(screen.getByLabelText("Confirm new password"), {
      target: { value: "different horse battery staple" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Create password" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Passwords do not match."
    );
    expect(updateUser).not.toHaveBeenCalled();
  });

  it("keeps recovery active and clears passwords when Supabase rejects the update", async () => {
    const recoverySession = {
      access_token: "recovery-access-token",
      user: { id: "user-1" }
    };
    let notifyAuthState: (
      event: string,
      session: typeof recoverySession | null
    ) => void = () => undefined;
    const updateUser = vi.fn().mockResolvedValue({
      error: new Error("provider detail that must not reach the browser")
    });

    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({ data: { session: null } }),
            onAuthStateChange: (callback) => {
              notifyAuthState = callback;
              return { data: { subscription: { unsubscribe: () => undefined } } };
            },
            updateUser
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Sign in to Amoeba")).toBeInTheDocument();
    notifyAuthState("PASSWORD_RECOVERY", recoverySession);
    const password = await screen.findByLabelText("New password");
    const confirmation = screen.getByLabelText("Confirm new password");
    fireEvent.change(password, { target: { value: "correct horse battery staple" } });
    fireEvent.change(confirmation, { target: { value: "correct horse battery staple" } });
    fireEvent.click(screen.getByRole("button", { name: "Create password" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Unable to create your password. Request a new recovery email and try again."
    );
    expect(screen.queryByText(/provider detail/i)).not.toBeInTheDocument();
    expect(password).toHaveValue("");
    expect(confirmation).toHaveValue("");
    expect(screen.queryByText("Private workspace")).not.toBeInTheDocument();
  });

  it("admits the user and leaves sign-out to the workspace surface", async () => {
    // Sign-out moved out of AuthGate into Settings → Account (PRD:130), so the
    // gate itself must render no sign-out control. The "calls signOut exactly
    // once" assertion this test used to make now lives in
    // workspace-shell.test.tsx → "signs out from Settings → Account exactly
    // once", which drives the real button.
    const signOut = vi.fn().mockResolvedValue({ error: null });
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({
              data: { session: { access_token: "supabase-access-token", user: { id: "user-1" } } }
            }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } }),
            signOut
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Private workspace")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sign out" })).not.toBeInTheDocument();
    expect(signOut).not.toHaveBeenCalled();
  });

  it("treats a rejected initial Supabase session read as signed out", async () => {
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => {
              throw new Error("Supabase session unavailable");
            },
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
          }
        }}
      >
        <AuthGate apiClient={{ get: async () => ({ data: { id: "profile-1" } }) }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Sign in to Amoeba")).toBeInTheDocument();
    expect(screen.queryByText("Checking your Amoeba session…")).not.toBeInTheDocument();
  });

  it("renders the workspace after FastAPI confirms admission", async () => {
    let resolveAdmission: (value: { data: { id: string } }) => void = () => undefined;
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({
              data: { session: { access_token: "supabase-access-token", user: { id: "user-1" } } }
            }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
          }
        }}
      >
        <AuthGate
          apiClient={{
            get: () => new Promise((resolve) => {
              resolveAdmission = resolve;
            })
          }}
        >
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Checking your Amoeba admission…")).toBeInTheDocument();
    resolveAdmission({ data: { id: "profile-1" } });
    expect(await screen.findByText("Private workspace")).toBeInTheDocument();
  });

  it("renders an admission-required state for an unadmitted identity", async () => {
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({
              data: { session: { access_token: "supabase-access-token", user: { id: "user-1" } } }
            }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
          }
        }}
      >
        <AuthGate
          apiClient={{
            get: async () => {
              throw new ApiProblemError({
                type: "https://api.amoeba.app/problems/amoeba-admission-required",
                title: "Amoeba admission required",
                status: 403,
                detail: "This identity is not admitted to Amoeba."
              });
            }
          }}
        >
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Amoeba admission required")).toBeInTheDocument();
    expect(screen.queryByText("Private workspace")).not.toBeInTheDocument();
  });

  it("rechecks admission and resets to loading when the authenticated user changes", async () => {
    let onAuthStateChange: (session: { access_token: string; user: { id: string } } | null) => void = () => undefined;
    let resolveFirstAdmission: (value: { data: { id: string } }) => void = () => undefined;
    let resolveSecondAdmission: (value: { data: { id: string } }) => void = () => undefined;
    let admissionRequests = 0;

    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({
              data: { session: { access_token: "supabase-access-token", user: { id: "user-1" } } }
            }),
            onAuthStateChange: (callback) => {
              onAuthStateChange = (_session) => callback("SIGNED_IN", _session);
              return { data: { subscription: { unsubscribe: () => undefined } } };
            }
          }
        }}
      >
        <AuthGate
          apiClient={{
            get: () => {
              admissionRequests += 1;
              return new Promise((resolve) => {
                if (admissionRequests === 1) {
                  resolveFirstAdmission = resolve;
                } else {
                  resolveSecondAdmission = resolve;
                }
              });
            }
          }}
        >
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Checking your Amoeba admission…")).toBeInTheDocument();
    resolveFirstAdmission({ data: { id: "profile-1" } });
    expect(await screen.findByText("Private workspace")).toBeInTheDocument();

    onAuthStateChange({ access_token: "supabase-access-token", user: { id: "user-2" } });

    expect(await screen.findByText("Checking your Amoeba admission…")).toBeInTheDocument();
    expect(screen.queryByText("Private workspace")).not.toBeInTheDocument();
    resolveSecondAdmission({ data: { id: "profile-2" } });
    expect(await screen.findByText("Private workspace")).toBeInTheDocument();
  });

  it.each([
    ["network", new Error("Network unavailable")],
    [
      "unauthenticated",
      new ApiProblemError({
        type: "https://api.amoeba.app/problems/invalid-access-token",
        title: "Authentication required",
        status: 401,
        detail: "A bearer access token is required."
      })
    ],
    [
      "server",
      new ApiProblemError({
        type: "https://api.amoeba.app/problems/internal-server-error",
        title: "Internal server error",
        status: 503,
        detail: "The API is temporarily unavailable."
      })
    ],
    [
      "other authorization",
      new ApiProblemError({
        type: "https://api.amoeba.app/problems/forbidden",
        title: "Forbidden",
        status: 403,
        detail: "The request is not allowed."
      })
    ]
  ])("renders a recoverable admission error for %s failures", async (_failure, error) => {
    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({
              data: { session: { access_token: "supabase-access-token", user: { id: "user-1" } } }
            }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
          }
        }}
      >
        <AuthGate
          apiClient={{
            get: async () => {
              throw error;
            }
          }}
        >
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Unable to verify your Amoeba admission.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry admission check" })).toBeInTheDocument();
    expect(screen.queryByText("Checking your Amoeba admission…")).not.toBeInTheDocument();
  });

  it("retries a recoverable admission failure", async () => {
    const get = vi
      .fn()
      .mockRejectedValueOnce(new Error("Network unavailable"))
      .mockResolvedValueOnce({ data: { id: "profile-1" } });

    render(
      <SessionProvider
        client={{
          auth: {
            getSession: async () => ({
              data: { session: { access_token: "supabase-access-token", user: { id: "user-1" } } }
            }),
            onAuthStateChange: () => ({ data: { subscription: { unsubscribe: () => undefined } } })
          }
        }}
      >
        <AuthGate apiClient={{ get }}>
          <p>Private workspace</p>
        </AuthGate>
      </SessionProvider>
    );

    expect(await screen.findByText("Unable to verify your Amoeba admission.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry admission check" }));
    expect(await screen.findByText("Private workspace")).toBeInTheDocument();
  });
});
