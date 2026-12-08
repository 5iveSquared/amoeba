"use client";

import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";

export type AmoebaSession = {
  access_token: string;
  user: {
    id: string;
  };
};

export type SupabaseSessionClient = {
  auth: {
    getSession: () => Promise<{ data: { session: AmoebaSession | null } }>;
    onAuthStateChange: (
      callback: (event: string, session: AmoebaSession | null) => void
    ) => { data: { subscription: { unsubscribe: () => void } } };
    signInWithPassword?: (credentials: {
      email: string;
      password: string;
    }) => Promise<{ error: Error | null }>;
    updateUser?: (attributes: {
      password: string;
    }) => Promise<{ error: Error | null }>;
    signOut?: () => Promise<{ error: Error | null }>;
    resetPasswordForEmail?: (
      email: string,
      options?: { redirectTo?: string }
    ) => Promise<{ error: Error | null }>;
  };
};

type SessionState =
  | { status: "loading"; session: null }
  | { status: "signed-out"; session: null }
  | { status: "password-recovery"; session: AmoebaSession }
  | { status: "authenticated"; session: AmoebaSession };

type SessionContextValue = SessionState & {
  signInWithPassword: (credentials: {
    email: string;
    password: string;
  }) => Promise<{ error: Error | null }>;
  completePasswordRecovery: (password: string) => Promise<{ error: Error | null }>;
  requestPasswordReset: (email: string) => Promise<{ error: Error | null }>;
  signOut: () => Promise<{ error: Error | null }>;
};

const SessionContext = createContext<SessionContextValue | null>(null);

/**
 * Supabase invite links establish a session without ever emitting the
 * PASSWORD_RECOVERY event (only links from the "reset password" email do).
 * Detecting `type=invite`/`type=recovery` directly from the redirect URL
 * lets both flows land on the create-password screen.
 */
function hasPendingPasswordSetupInLocation(): boolean {
  if (typeof window === "undefined") {
    return false;
  }
  const hashParams = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const searchParams = new URLSearchParams(window.location.search);
  const type = hashParams.get("type") ?? searchParams.get("type");
  return type === "invite" || type === "recovery";
}

export function SessionProvider({ children, client }: { children: ReactNode; client: SupabaseSessionClient }) {
  const [state, setState] = useState<SessionState>({ status: "loading", session: null });
  const pendingPasswordSetupRef = useRef(hasPendingPasswordSetupInLocation());

  useEffect(() => {
    let current = true;
    const setSession = (session: AmoebaSession | null, event?: string) => {
      if (!current) {
        return;
      }
      const needsPasswordSetup = Boolean(session) && (pendingPasswordSetupRef.current || event === "PASSWORD_RECOVERY");
      if (needsPasswordSetup && session) {
        pendingPasswordSetupRef.current = false;
        if (typeof window !== "undefined") {
          window.history.replaceState({}, document.title, window.location.pathname);
        }
        setState({ status: "password-recovery", session });
        return;
      }
      setState(session ? { status: "authenticated", session } : { status: "signed-out", session: null });
    };
    void client.auth
      .getSession()
      .then(({ data }) => setSession(data.session))
      .catch(() => setSession(null));
    const { data } = client.auth.onAuthStateChange((event, session) => {
      setSession(session, event);
    });
    return () => {
      current = false;
      data.subscription.unsubscribe();
    };
  }, [client]);

  const signInWithPassword = (credentials: { email: string; password: string }) => {
    if (!client.auth.signInWithPassword) {
      return Promise.resolve({ error: new Error("Supabase sign-in is unavailable.") });
    }
    return client.auth.signInWithPassword(credentials);
  };
  const completePasswordRecovery = async (password: string) => {
    if (state.status !== "password-recovery" || !client.auth.updateUser) {
      return { error: new Error("Supabase password recovery is unavailable.") };
    }
    const result = await client.auth.updateUser({ password });
    if (!result.error) {
      setState({ status: "authenticated", session: state.session });
    }
    return result;
  };
  const requestPasswordReset = (email: string) => {
    if (!client.auth.resetPasswordForEmail) {
      return Promise.resolve({ error: new Error("Supabase password reset is unavailable.") });
    }
    const redirectTo = typeof window === "undefined" ? undefined : window.location.origin;
    return client.auth.resetPasswordForEmail(email, { redirectTo });
  };
  const signOut = () => {
    if (!client.auth.signOut) {
      return Promise.resolve({ error: new Error("Supabase sign-out is unavailable.") });
    }
    return client.auth.signOut();
  };

  return (
    <SessionContext.Provider
      value={{ ...state, signInWithPassword, completePasswordRecovery, requestPasswordReset, signOut }}
    >
      {children}
    </SessionContext.Provider>
  );
}

export function useSession() {
  const session = useContext(SessionContext);
  if (!session) {
    throw new Error("useSession must be used inside SessionProvider.");
  }
  return session;
}
