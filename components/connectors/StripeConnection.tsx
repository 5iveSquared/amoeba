"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, ExternalLink, Lock, ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Form";
import { Panel } from "@/components/ui/Panel";
import { useApiClient } from "@/components/ApiClientProvider";

export type StripeConnectionState = {
  id: string;
  key_last4: string;
  key_kind: "restricted" | "secret";
  key_mode: "test" | "live";
  stripe_account_id?: string;
  account_name?: string;
  granted_reads: string[];
  status: "active" | "needs_reauth";
  last_error?: string;
  verified_at?: string;
  created_at: string;
};

/** What each probed permission means in words a person can act on. */
const READ_LABELS: Record<string, string> = {
  payouts: "payouts",
  balance_transactions: "balance transactions",
  charges: "charges"
};

function messageFor(error: unknown): string {
  // The server writes these for people — "that is a publishable key", "Stripe
  // did not respond, nothing was saved" — and each has a different remedy.
  // Replacing them with a generic failure throws away the only useful part.
  if (error && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
  }
  if (error instanceof Error && error.message) return error.message;
  return "Something went wrong connecting Stripe.";
}

export function StripeConnection({ businessId }: { businessId: string }) {
  const client = useApiClient();
  const [connection, setConnection] = useState<StripeConnectionState | null>(null);
  const [loading, setLoading] = useState(true);
  const [entering, setEntering] = useState(false);
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const response = await client.get<StripeConnectionState | null>(
        `/v1/businesses/${businessId}/connectors/stripe`
      );
      setConnection(response.data ?? null);
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoading(false);
    }
  }, [businessId, client]);

  useEffect(() => {
    void load();
  }, [load]);

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!apiKey.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const response = await client.put<StripeConnectionState>(
        `/v1/businesses/${businessId}/connectors/stripe`,
        { api_key: apiKey.trim() }
      );
      setConnection(response.data);
      // Clear on success only. A rejected key stays in the field so the person
      // can fix a truncated paste instead of digging it out of Stripe again.
      setApiKey("");
      setEntering(false);
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setBusy(false);
    }
  }

  async function disconnect() {
    if (
      !confirm(
        "Disconnect Stripe? The stored key is destroyed, not just switched off. " +
          "Reconnecting means pasting a key again."
      )
    ) {
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await client.delete(`/v1/businesses/${businessId}/connectors/stripe`);
      setConnection(null);
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setBusy(false);
    }
  }

  if (loading) {
    return (
      <Panel>
        <p className="m-0 text-muted text-sm">Checking the Stripe connection…</p>
      </Panel>
    );
  }

  return (
    <Panel className="grid gap-3">
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <span className="grid place-items-center w-7 h-7 rounded-[6px] bg-[#1a3040] text-sm">💳</span>
          <div>
            <strong className="text-sm">Stripe</strong>
            <p className="m-0 mt-0.5 text-muted text-xs">
              {connection
                ? connection.account_name ??
                  connection.stripe_account_id ??
                  "Connected account"
                : "Read payouts and charges into the books"}
            </p>
          </div>
        </div>
        {connection ? (
          <Button variant="danger" type="button" onClick={() => void disconnect()} disabled={busy}>
            {busy ? "Working…" : "Disconnect"}
          </Button>
        ) : !entering ? (
          <Button type="button" onClick={() => setEntering(true)}>
            Add API key
          </Button>
        ) : null}
      </div>

      {error ? (
        <div className="flex items-start gap-2 rounded border border-red/30 bg-red/5 p-3">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
          <p className="m-0 text-xs leading-normal text-text">{error}</p>
        </div>
      ) : null}

      {connection ? (
        <ConnectedDetail connection={connection} />
      ) : entering ? (
        <form className="grid gap-3 pt-3 border-t border-teal/[0.08]" onSubmit={connect}>
          <KeyChoiceGuidance />

          <div className="grid gap-1.5">
            <label htmlFor="stripe-key" className="text-xs text-text">
              Secret or restricted key
            </label>
            <div className="flex gap-2 items-center max-[620px]:flex-wrap">
              <Input
                id="stripe-key"
                type="password"
                value={apiKey}
                onChange={(event) => setApiKey(event.target.value)}
                placeholder="rk_live_… or sk_live_…"
                autoComplete="off"
                spellCheck={false}
                autoFocus
                required
              />
              <Button type="submit" disabled={busy || !apiKey.trim()}>
                {busy ? "Verifying with Stripe…" : "Connect"}
              </Button>
              <Button
                variant="ghost"
                type="button"
                onClick={() => {
                  setEntering(false);
                  setApiKey("");
                  setError(null);
                }}
              >
                Cancel
              </Button>
            </div>
          </div>

          <p className="m-0 flex items-start gap-1.5 text-faint text-[11px] leading-normal">
            <Lock className="mt-px h-3 w-3 shrink-0" aria-hidden />
            The key is checked against Stripe before it is saved, encrypted at rest, and never
            shown again — only its last four characters. A key Stripe rejects is not stored at all.
          </p>
        </form>
      ) : null}
    </Panel>
  );
}

/**
 * The restricted-versus-secret choice, put where the decision is made.
 *
 * Both work, and it is the account owner's call, so neither is blocked. But
 * they are not equivalent and presenting them as two equal options would be
 * dishonest: one of them cannot move money and the other can.
 */
function KeyChoiceGuidance() {
  return (
    <div className="grid gap-2 rounded border border-teal/[0.16] bg-[#0d2029] p-3">
      <p className="m-0 text-xs text-text">Which key to create in Stripe</p>
      <ul className="m-0 grid list-none gap-2 p-0">
        <li className="flex items-start gap-2">
          <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-green" aria-hidden />
          <span className="text-muted text-xs leading-normal">
            <strong className="text-text">Restricted key (rk_) — recommended.</strong> Grant it{" "}
            <em className="not-italic text-text">read</em> on payouts, balance transactions and
            charges. That is everything Amoeba needs, and such a key cannot create a charge, issue
            a refund, or move a payout even if it were stolen.
          </span>
        </li>
        <li className="flex items-start gap-2">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber" aria-hidden />
          <span className="text-muted text-xs leading-normal">
            <strong className="text-text">Secret key (sk_).</strong> Works, but it can do anything
            your account can, including moving money. Use it only if you later want Amoeba to
            create charges or refunds itself.
          </span>
        </li>
      </ul>
      <a
        href="https://dashboard.stripe.com/apikeys"
        target="_blank"
        rel="noreferrer noopener"
        className="inline-flex items-center gap-1 text-teal text-xs hover:underline"
      >
        Create a key in the Stripe dashboard
        <ExternalLink className="h-3 w-3" aria-hidden />
      </a>
    </div>
  );
}

function ConnectedDetail({ connection }: { connection: StripeConnectionState }) {
  const restricted = connection.key_kind === "restricted";
  const missing = Object.keys(READ_LABELS).filter(
    (name) => !connection.granted_reads.includes(name)
  );

  return (
    <div className="grid gap-2.5 pt-3 border-t border-teal/[0.08]">
      <div className="flex flex-wrap items-center gap-2">
        <code className="px-2 py-1 rounded border border-teal/[0.14] bg-[#071013] text-muted text-xs">
          {connection.key_kind === "restricted" ? "rk" : "sk"}_{connection.key_mode}_••••
          {connection.key_last4}
        </code>
        <span
          className={`px-2 py-0.5 rounded text-[11px] border ${
            restricted
              ? "border-green/30 bg-green/10 text-green"
              : "border-amber/30 bg-amber/10 text-amber"
          }`}
        >
          {restricted ? "Restricted — cannot move money" : "Full access — can move money"}
        </span>
        {connection.key_mode === "test" ? (
          <span className="px-2 py-0.5 rounded border border-amber/30 bg-amber/10 text-amber text-[11px]">
            Test mode — no real transactions
          </span>
        ) : null}
      </div>

      <div className="flex items-start gap-2">
        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-green" aria-hidden />
        <p className="m-0 text-muted text-xs leading-normal">
          Can read{" "}
          <span className="text-text">
            {connection.granted_reads.map((name) => READ_LABELS[name] ?? name).join(", ")}
          </span>
          .
          {missing.length > 0 ? (
            <>
              {" "}
              Cannot read{" "}
              <span className="text-amber">
                {missing.map((name) => READ_LABELS[name] ?? name).join(", ")}
              </span>{" "}
              — anything relying on that will stay empty until the key is granted it in Stripe.
            </>
          ) : null}
        </p>
      </div>

      {connection.status === "needs_reauth" ? (
        <div className="flex items-start gap-2 rounded border border-amber/30 bg-amber/5 p-3">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber" aria-hidden />
          <p className="m-0 text-xs leading-normal text-muted">
            {connection.last_error ??
              "Stripe stopped accepting this key. Add a new one to reconnect."}
          </p>
        </div>
      ) : null}
    </div>
  );
}
