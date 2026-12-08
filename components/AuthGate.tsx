"use client";

import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { useSession } from "@/components/SessionProvider";
import { ApiProblemError } from "@/lib/api";

type AuthGateProps = {
  children: ReactNode;
  apiClient: { get: (path: string) => Promise<{ data: unknown }> };
};

export function AuthGate({ children, apiClient }: AuthGateProps) {
  const sessionState = useSession();
  if (sessionState.status === "loading") {
    return <main aria-live="polite">Checking your Amoeba session…</main>;
  }
  if (sessionState.status === "signed-out") {
    return (
      <SignInForm
        signInWithPassword={sessionState.signInWithPassword}
        requestPasswordReset={sessionState.requestPasswordReset}
      />
    );
  }
  if (sessionState.status === "password-recovery") {
    return (
      <PasswordRecoveryForm
        completePasswordRecovery={sessionState.completePasswordRecovery}
      />
    );
  }
  return (
    <AdmissionGate key={sessionState.session.user.id} apiClient={apiClient}>
      {children}
    </AdmissionGate>
  );
}

const authShellClass = "min-h-screen grid place-items-center p-6 bg-bg";
const authShellStyle = {
  backgroundImage: "radial-gradient(circle at 50% 0%, rgba(40, 214, 192, 0.12), transparent 38%)"
};
const authCardClass =
  "w-full max-w-[420px] grid gap-3 p-8 rounded-[18px] border border-teal/[0.28] bg-[rgba(8,18,24,0.94)] shadow-[0_24px_70px_rgba(0,0,0,0.35)]";
const authInputClass =
  "w-full px-[14px] py-3 rounded-[10px] border border-[rgba(117,205,197,0.28)] text-text bg-[rgba(2,10,15,0.72)]";
const authLabelClass = "mt-2 text-muted text-xs font-bold tracking-[0.08em] uppercase";
const authButtonClass =
  "mt-[10px] px-4 py-3 rounded-[10px] border border-teal/45 text-text bg-[rgba(19,91,85,0.72)] cursor-pointer disabled:cursor-wait disabled:opacity-65";
const authLinkButtonClass =
  "mt-1 py-1 px-0 border-0 rounded-[10px] bg-transparent text-muted text-[13px] underline underline-offset-2 justify-self-start cursor-pointer hover:text-text";

function PasswordRecoveryForm({
  completePasswordRecovery
}: {
  completePasswordRecovery: (password: string) => Promise<{ error: Error | null }>;
}) {
  const [password, setPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    if (password !== confirmation) {
      setErrorMessage("Passwords do not match.");
      return;
    }
    setSubmitting(true);
    setErrorMessage(null);
    const { error } = await completePasswordRecovery(password);
    if (error) {
      setPassword("");
      setConfirmation("");
      setErrorMessage(
        "Unable to create your password. Request a new recovery email and try again."
      );
    }
    setSubmitting(false);
  }

  return (
    <main className={authShellClass} style={authShellStyle}>
      <form className={authCardClass} onSubmit={submit}>
        <h1 className="m-0 text-[30px] font-[760]">Create your password</h1>
        <p className="m-0 text-muted">Choose a password with at least 12 characters.</p>
        <label className={authLabelClass} htmlFor="amoeba-new-password">New password</label>
        <input
          className={authInputClass}
          id="amoeba-new-password"
          name="new-password"
          type="password"
          autoComplete="new-password"
          minLength={12}
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
        <label className={authLabelClass} htmlFor="amoeba-confirm-password">Confirm new password</label>
        <input
          className={authInputClass}
          id="amoeba-confirm-password"
          name="confirm-password"
          type="password"
          autoComplete="new-password"
          minLength={12}
          required
          value={confirmation}
          onChange={(event) => setConfirmation(event.target.value)}
        />
        {errorMessage ? <p className="text-[#ffaaa2]" role="alert">{errorMessage}</p> : null}
        <button className={authButtonClass} type="submit" disabled={submitting}>
          {submitting ? "Creating password…" : "Create password"}
        </button>
      </form>
    </main>
  );
}

function SignInForm({
  signInWithPassword,
  requestPasswordReset
}: {
  signInWithPassword: (credentials: {
    email: string;
    password: string;
  }) => Promise<{ error: Error | null }>;
  requestPasswordReset: (email: string) => Promise<{ error: Error | null }>;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [failed, setFailed] = useState(false);
  const [mode, setMode] = useState<"sign-in" | "forgot-password">("sign-in");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setFailed(false);
    const { error } = await signInWithPassword({
      email: email.trim().toLowerCase(),
      password
    });
    if (error) {
      setPassword("");
      setFailed(true);
    }
    setSubmitting(false);
  }

  if (mode === "forgot-password") {
    return (
      <ForgotPasswordForm
        initialEmail={email}
        requestPasswordReset={requestPasswordReset}
        onBackToSignIn={() => setMode("sign-in")}
      />
    );
  }

  return (
    <main className={authShellClass} style={authShellStyle}>
      <form className={authCardClass} onSubmit={submit}>
        <h1 className="m-0 text-[30px] font-[760]">Sign in to Amoeba</h1>
        <p className="m-0 text-muted">Use your approved workspace account.</p>
        <label className={authLabelClass} htmlFor="amoeba-email">Email</label>
        <input
          className={authInputClass}
          id="amoeba-email"
          name="email"
          type="email"
          autoComplete="email"
          required
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
        <label className={authLabelClass} htmlFor="amoeba-password">Password</label>
        <input
          className={authInputClass}
          id="amoeba-password"
          name="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
        {failed ? (
          <p className="text-[#ffaaa2]" role="alert">Unable to sign in. Check your credentials and try again.</p>
        ) : null}
        <button className={authButtonClass} type="submit" disabled={submitting}>
          {submitting ? "Signing in…" : "Sign in"}
        </button>
        <button type="button" className={authLinkButtonClass} onClick={() => setMode("forgot-password")}>
          Forgot password?
        </button>
      </form>
    </main>
  );
}

function ForgotPasswordForm({
  initialEmail,
  requestPasswordReset,
  onBackToSignIn
}: {
  initialEmail: string;
  requestPasswordReset: (email: string) => Promise<{ error: Error | null }>;
  onBackToSignIn: () => void;
}) {
  const [email, setEmail] = useState(initialEmail);
  const [submitting, setSubmitting] = useState(false);
  const [failed, setFailed] = useState(false);
  const [requested, setRequested] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setFailed(false);
    const { error } = await requestPasswordReset(email.trim().toLowerCase());
    setSubmitting(false);
    if (error) {
      setFailed(true);
      return;
    }
    setRequested(true);
  }

  return (
    <main className={authShellClass} style={authShellStyle}>
      <form className={authCardClass} onSubmit={submit}>
        <h1 className="m-0 text-[30px] font-[760]">Reset your password</h1>
        <p className="m-0 text-muted">Enter your email and we&rsquo;ll send a link to create a new password.</p>
        <label className={authLabelClass} htmlFor="amoeba-reset-email">Email</label>
        <input
          className={authInputClass}
          id="amoeba-reset-email"
          name="email"
          type="email"
          autoComplete="email"
          required
          disabled={requested}
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
        {failed ? (
          <p className="text-[#ffaaa2]" role="alert">Unable to send a reset email. Try again in a moment.</p>
        ) : null}
        {requested ? (
          <p className="text-muted" role="status">If that account exists, a reset email is on its way.</p>
        ) : (
          <button className={authButtonClass} type="submit" disabled={submitting}>
            {submitting ? "Sending…" : "Send reset link"}
          </button>
        )}
        <button type="button" className={authLinkButtonClass} onClick={onBackToSignIn}>
          Back to sign in
        </button>
      </form>
    </main>
  );
}

function AdmissionGate({ children, apiClient }: AuthGateProps) {
  const [status, setStatus] = useState<"loading" | "admitted" | "admission-required" | "error">("loading");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    void apiClient
      .get("/v1/me")
      .then(() => {
        if (current) {
          setStatus("admitted");
        }
      })
      .catch((error: unknown) => {
        if (
          current &&
          error instanceof ApiProblemError &&
          error.status === 403 &&
          error.type.endsWith("/amoeba-admission-required")
        ) {
          setStatus("admission-required");
        } else if (current) {
          setStatus("error");
        }
      });
    return () => {
      current = false;
    };
  }, [apiClient, attempt]);

  if (status === "loading") {
    return <main aria-live="polite">Checking your Amoeba admission…</main>;
  }
  if (status === "admission-required") {
    return <main>Amoeba admission required</main>;
  }
  if (status === "error") {
    return (
      <main role="alert">
        <p>Unable to verify your Amoeba admission.</p>
        <button
          type="button"
          onClick={() => {
            setStatus("loading");
            setAttempt((current) => current + 1);
          }}
        >
          Retry admission check
        </button>
      </main>
    );
  }
  return <>{children}</>;
}
