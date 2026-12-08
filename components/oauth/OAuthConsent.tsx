"use client";

import { useEffect, useState } from "react";
import { getSupabaseBrowserClient } from "@/lib/supabase";

type ConsentDetails = {
  authorization_id: string;
  redirect_uri: string;
  client: { name: string; uri?: string };
  user?: { email?: string };
};

type ConsentResult = { data: unknown; error: Error | null };

type OAuthServerApi = {
  getAuthorizationDetails: (authorizationId: string) => Promise<ConsentResult>;
  approveAuthorization: (
    authorizationId: string,
    options?: { skipBrowserRedirect?: boolean }
  ) => Promise<ConsentResult>;
  denyAuthorization: (
    authorizationId: string,
    options?: { skipBrowserRedirect?: boolean }
  ) => Promise<ConsentResult>;
};

type OAuthConsentProps = {
  authorizationId: string | null;
  oauth: OAuthServerApi;
  navigate: (url: string) => void;
};

const shellClass = "min-h-screen grid place-items-center p-6 bg-bg";
const shellStyle = {
  backgroundImage: "radial-gradient(circle at 50% 0%, rgba(40, 214, 192, 0.12), transparent 38%)"
};
const cardClass =
  "w-full max-w-[420px] grid gap-3 p-8 rounded-[18px] border border-teal/[0.28] bg-[rgba(8,18,24,0.94)] shadow-[0_24px_70px_rgba(0,0,0,0.35)]";
const labelClass = "mt-2 text-muted text-xs font-bold tracking-[0.08em] uppercase";
const allowClass =
  "px-4 py-3 rounded-[10px] border border-teal/45 text-text bg-[rgba(19,91,85,0.72)] cursor-pointer disabled:cursor-wait disabled:opacity-65";
const denyClass =
  "px-4 py-3 rounded-[10px] border border-[rgba(117,205,197,0.28)] text-text bg-transparent cursor-pointer disabled:cursor-wait disabled:opacity-65";

function redirectUrl(data: unknown): string | null {
  if (data && typeof data === "object" && "redirect_url" in data) {
    const url = (data as { redirect_url: unknown }).redirect_url;
    return typeof url === "string" ? url : null;
  }
  return null;
}

function hostOf(uri: string): string {
  try {
    return new URL(uri).host;
  } catch {
    return uri;
  }
}

/**
 * Supabase's OAuth consent step: lets an app such as Claude act as the
 * signed-in person through the Amoeba connector. Sign-in itself happens before
 * this renders, in the root layout's `AuthGate`.
 */
export function OAuthConsent({ authorizationId, oauth, navigate }: OAuthConsentProps) {
  const [details, setDetails] = useState<ConsentDetails | null>(null);
  const [failed, setFailed] = useState(false);
  const [deciding, setDeciding] = useState(false);

  useEffect(() => {
    if (!authorizationId) return;
    let current = true;
    void oauth.getAuthorizationDetails(authorizationId).then(({ data, error }) => {
      if (!current) return;
      const alreadyApproved = redirectUrl(data);
      if (!error && alreadyApproved) {
        navigate(alreadyApproved);
      } else if (!error && data && typeof data === "object" && "authorization_id" in data) {
        setDetails(data as ConsentDetails);
      } else {
        setFailed(true);
      }
    });
    return () => {
      current = false;
    };
  }, [authorizationId, oauth, navigate]);

  async function decide(allow: boolean) {
    if (!authorizationId || deciding) return;
    setDeciding(true);
    const decision = allow ? oauth.approveAuthorization : oauth.denyAuthorization;
    const { data, error } = await decision(authorizationId, { skipBrowserRedirect: true });
    const next = redirectUrl(data);
    if (error || !next) {
      setFailed(true);
      setDeciding(false);
      return;
    }
    navigate(next);
  }

  if (!authorizationId || failed) {
    return (
      <main className={shellClass} style={shellStyle}>
        <section className={cardClass}>
          <h1 className="m-0 text-[30px] font-[760]">Connect to Amoeba</h1>
          <p className="text-[#ffaaa2]" role="alert">
            {!authorizationId
              ? "There is no authorization request to approve. Start connecting again from the app."
              : "This request has expired or is not valid. Start connecting again from the app."}
          </p>
        </section>
      </main>
    );
  }

  if (!details) {
    return <main aria-live="polite">Loading the connection request…</main>;
  }

  const email = details.user?.email;
  return (
    <main className={shellClass} style={shellStyle}>
      <section className={cardClass} aria-labelledby="oauth-consent-title">
        <h1 id="oauth-consent-title" className="m-0 text-[30px] font-[760]">
          Connect to Amoeba
        </h1>
        <p className="m-0 text-muted">
          This lets the app read your Amoeba books as you, with your permissions, in every
          business you belong to. It can&rsquo;t post, send or approve anything.
        </p>
        <p className={labelClass}>App</p>
        <p className="m-0 text-lg font-semibold">{details.client.name}</p>
        <p className={labelClass}>Sends you back to</p>
        <p className="m-0 font-mono">{hostOf(details.redirect_uri)}</p>
        {email ? (
          <>
            <p className={labelClass}>Signed in as</p>
            <p className="m-0">{email}</p>
          </>
        ) : null}
        <div className="mt-4 grid grid-cols-2 gap-3">
          <button type="button" className={denyClass} disabled={deciding} onClick={() => void decide(false)}>
            Deny
          </button>
          <button type="button" className={allowClass} disabled={deciding} onClick={() => void decide(true)}>
            Allow
          </button>
        </div>
      </section>
    </main>
  );
}

export function ConsentScreen({ authorizationId }: { authorizationId: string | null }) {
  const [oauth] = useState(() => getSupabaseBrowserClient().auth.oauth as unknown as OAuthServerApi);
  return <OAuthConsent authorizationId={authorizationId} oauth={oauth} navigate={navigateTo} />;
}

function navigateTo(url: string) {
  window.location.assign(url);
}
