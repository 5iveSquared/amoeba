"use client";

import { useCallback, useEffect, useState } from "react";
import { CheckCircle, Link, Mail, RefreshCw, Settings2, Trash2, Unlink } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { Notice, NoticeAction } from "@/components/ui/Notice";
import { pushLabel, pushState, pushSummary, scanSummary, staleSummary } from "@/lib/gmail-sync";
import type { GmailScanResult } from "@/lib/gmail-sync";
import { googleClientConfigured, listSetup } from "@/lib/setup";
import type { GmailConnection, GmailSenderTrust } from "./types";

function fmtDate(iso: string) {
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" }).format(new Date(iso));
}

export function GmailSettings({
  businessId,
  client,
  gmailConnectedParam,
  connection,
  connectionLoading = false,
  connectionError = false,
  onConnectionChanged,
}: {
  businessId: string;
  client: AmoebaApiClient;
  gmailConnectedParam?: string | null;
  /** Owned by FinanceView so this tab and the Inbox tab cannot disagree. */
  connection: GmailConnection | null;
  /** True while the parent's first fetch is still in flight — `connection` is not yet meaningful. */
  connectionLoading?: boolean;
  /** True when that fetch failed — `connection` is not meaningful either way. */
  connectionError?: boolean;
  /** Re-checks the connection. Fires after a disconnect, and from Retry. */
  onConnectionChanged?: () => void | Promise<void>;
}) {
  const [senders, setSenders] = useState<GmailSenderTrust[]>([]);
  const [sendersLoading, setSendersLoading] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [scanMsg, setScanMsg] = useState<string | null>(null);
  const [scanError, setScanError] = useState<string | null>(null);
  const [justConnected, setJustConnected] = useState(gmailConnectedParam === "connected");
  const [disconnecting, setDisconnecting] = useState(false);
  /**
   * Whether this deployment has a Google OAuth client at all.
   *
   * `null` until the setup call answers, and it stays null if that call fails or
   * does not know the key — in which case Connect is offered exactly as before.
   * Only a definite "not configured" replaces the button, because sending an
   * empty client id to Google is what produced "Access blocked: Missing
   * required parameter: client_id" in production with nothing in Amoeba saying
   * why.
   */
  const [googleClientReady, setGoogleClientReady] = useState<boolean | null>(null);

  const loadSenders = useCallback(async () => {
    setSendersLoading(true);
    try {
      const r = await client.get<GmailSenderTrust[]>(`/v1/businesses/${businessId}/connectors/gmail/trusted-senders`);
      setSenders(r.data);
    } catch {
      setSenders([]);
    } finally {
      setSendersLoading(false);
    }
  }, [businessId, client]);

  async function connect() {
    const r = await client.get<{ url: string }>(`/v1/businesses/${businessId}/connectors/gmail/auth-url`);
    window.location.href = r.data.url;
  }

  async function disconnect() {
    if (!confirm("Disconnect Gmail? Amoeba will stop reading and sending email for this business.")) return;
    setDisconnecting(true);
    try {
      await client.delete(`/v1/businesses/${businessId}/connectors/gmail`);
      setSenders([]);
      await onConnectionChanged?.();
    } finally {
      setDisconnecting(false);
    }
  }

  /**
   * Catch the inbox up from here, rather than sending the user to another tab.
   *
   * This tab is where a person comes to find out whether Gmail is working, so
   * it is where the answer "it is forty days behind" has to be actionable. The
   * scan is bounded, so this may need pressing more than once — `scanSummary`
   * says so when it does, and `onConnectionChanged` re-reads the watermark so
   * the banner above reflects what just happened.
   */
  async function scanInbox() {
    setScanning(true);
    setScanMsg(null);
    setScanError(null);
    try {
      const r = await client.post<GmailScanResult>(`/v1/businesses/${businessId}/connectors/gmail/scan`, {});
      setScanMsg(scanSummary(r.data));
      await onConnectionChanged?.();
    } catch (err: unknown) {
      setScanError(err instanceof Error ? `Scan failed. ${err.message}` : "Scan failed.");
    } finally {
      setScanning(false);
    }
  }

  async function revokeTrust(trustId: string) {
    await client.delete(`/v1/businesses/${businessId}/connectors/gmail/trusted-senders/${trustId}`);
    setSenders(s => s.map(t => t.id === trustId ? { ...t, is_trusted: false } : t));
  }

  // Trusted senders are rows in our own database, so they are still worth
  // showing while the Gmail grant needs re-authorising.
  useEffect(() => {
    if (connection) void loadSenders();
    else setSenders([]);
  }, [connection, loadSenders]);

  useEffect(() => {
    if (justConnected) setTimeout(() => setJustConnected(false), 4000);
  }, [justConnected]);

  // Deliberately swallows its failure: this panel's job is the Gmail
  // connection, and a setup endpoint that is unreachable must not take the
  // whole tab down with it.
  useEffect(() => {
    let current = true;
    listSetup(client)
      .then(settings => { if (current) setGoogleClientReady(googleClientConfigured(settings)); })
      .catch(() => { if (current) setGoogleClientReady(null); });
    return () => { current = false; };
  }, [client]);

  // suppress unused warning — sendersLoading could be used for a skeleton in future
  void sendersLoading;

  if (connectionLoading) {
    return <div className="text-sm text-muted animate-pulse">Loading Gmail connection…</div>;
  }

  // Same early return as the loading state, and for the same reason: the
  // connection is unknown, so neither Connect nor Disconnect may be offered.
  // Rendering "Connect Gmail" here would tell a connected business it has no
  // connection, and invite an OAuth round trip to fix nothing.
  if (connectionError) {
    return (
      <Notice
        title="Gmail connection status unavailable"
        action={
          <NoticeAction onClick={() => void onConnectionChanged?.()}>
            <RefreshCw className="w-3.5 h-3.5" />
            Retry
          </NoticeAction>
        }
      >
        Amoeba could not check whether Gmail is connected for this business, so it is not
        showing either answer. Nothing has changed — retry, or reload the page.
      </Notice>
    );
  }

  // Only an active connection has sync health worth reading: for anything else
  // the connection itself is the problem and says so in its own banner.
  const sync = connection?.status === "active" ? connection.sync : undefined;
  // Which of the three push situations this mailbox is in, decided once so the
  // row and the sentence under it cannot disagree.
  const push = pushState(sync);

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="w-9 h-9 rounded-lg bg-white/[0.06] flex items-center justify-center">
            <Mail className="w-4 h-4 text-muted" />
          </div>
          <div>
            <div className="text-sm font-semibold">Gmail</div>
            <div className="text-xs text-muted">Read bills, send invoices and reminders</div>
          </div>
        </div>
        {/* Deliberately keyed off the connection row, not its status: an expired
            connection must still be revocable without reconnecting first. */}
        {connection ? (
          <button
            onClick={disconnect}
            disabled={disconnecting}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-red bg-red/10 hover:bg-red/20 transition-colors"
          >
            <Unlink className="w-3.5 h-3.5" />
            {disconnecting ? "Disconnecting…" : "Disconnect"}
          </button>
        ) : googleClientReady === false ? (
          <a
            href="/settings/setup"
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-amber bg-amber/15 hover:bg-amber/25 transition-colors"
          >
            <Settings2 className="w-3.5 h-3.5" />
            Gmail needs the Google OAuth client — open Setup
          </a>
        ) : (
          <button
            onClick={connect}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs bg-white/[0.08] hover:bg-white/[0.12] transition-colors"
          >
            <Link className="w-3.5 h-3.5" />
            Connect Gmail
          </button>
        )}
      </div>

      {justConnected && (
        <div className="flex items-center gap-2 px-3 py-2 rounded-lg bg-green/10 text-green text-xs">
          <CheckCircle className="w-3.5 h-3.5 shrink-0" />
          Gmail connected successfully. Amoeba will start detecting bills in your inbox.
        </div>
      )}

      {connection?.status === "needs_reauth" && (
        <Notice
          title="Gmail connection expired"
          action={
            <NoticeAction onClick={() => void connect()}>
              <Link className="w-3.5 h-3.5" />
              Reconnect Gmail
            </NoticeAction>
          }
        >
          {/* `needs_reauth_at ?` and not `!== null`: the route sets
              `response_model_exclude_none=True`, so an active connection omits
              the field rather than sending null. `!== null` would be true for
              `undefined` and render "since Invalid Date". */}
          Amoeba can no longer read or send mail for {connection.gmail_address}
          {connection.needs_reauth_at ? ` since ${fmtDate(connection.needs_reauth_at)}` : ""}.
          Bills stopped being detected. Reconnect to resume.
        </Notice>
      )}

      {/* The banner the incident needed and did not have. `is_stale` is the
          backend's judgement, not a threshold restated here, and it is false
          for a connection that merely needs reauthorising — that has its own,
          more specific banner above. */}
      {sync?.is_stale && (
        <Notice
          title="Gmail inbox is behind"
          action={
            <NoticeAction onClick={() => void scanInbox()} disabled={scanning}>
              <RefreshCw className={`w-3.5 h-3.5 ${scanning ? "animate-spin" : ""}`} />
              {scanning ? "Scanning…" : "Scan now"}
            </NoticeAction>
          }
        >
          {staleSummary(sync)}. Bills already in the inbox have not been read yet, so the
          Inbox tab may look empty. {pushSummary(sync) ?? ""} A scan reads up to{" "}
          {sync.scan_limit} messages at a time.
        </Notice>
      )}

      {scanMsg && (
        <div className="flex items-center gap-2 px-3 py-2 rounded-lg bg-white/[0.04] text-xs text-muted">
          <CheckCircle className="w-3.5 h-3.5 shrink-0 text-green" />
          {scanMsg}
        </div>
      )}

      {scanError && (
        <div role="alert" className="flex items-center gap-2 px-3 py-2 rounded-lg bg-red/10 border border-red/20 text-xs text-red">
          {scanError}
        </div>
      )}

      {connection?.status === "active" && (
        <div className="rounded-lg bg-white/[0.04] border border-white/[0.06] p-3 space-y-1.5">
          <div className="flex items-center justify-between text-xs">
            <span className="text-muted">Connected account</span>
            <span className="font-medium">{connection.gmail_address}</span>
          </div>
          <div className="flex items-center justify-between text-xs">
            <span className="text-muted">Connected since</span>
            <span>{fmtDate(connection.created_at)}</span>
          </div>
          {/* Stated whether or not it is bad news. "Connected since" alone is
              what let a forty-day-old sync pass for a healthy one. */}
          <div className="flex items-center justify-between text-xs">
            <span className="text-muted">Inbox read through</span>
            <span className={sync?.is_stale ? "text-amber" : undefined}>
              {connection.inbox_synced_through ? fmtDate(connection.inbox_synced_through) : "Never scanned"}
            </span>
          </div>
          <div className="flex items-center justify-between text-xs">
            <span className="text-muted">New mail arrives</span>
            <span className={push === "unwatched" || push === "unconfigured" ? "text-amber" : undefined}>
              {pushLabel(sync, fmtDate)}
            </span>
          </div>
          {/* The three states are fixed in three different places, so each one
              says where. Without this, "By scanning only" was the same
              sentence whether the deployment had no push at all or this
              mailbox simply had not been armed yet. */}
          {push === "unwatched" && (
            <p className="text-[11px] leading-normal text-amber">
              Push is set up for this deployment, but this mailbox has no live watch. The
              daily watch renewal arms it — nothing needs reconnecting.
            </p>
          )}
          {push === "unconfigured" && (
            <p className="text-[11px] leading-normal text-amber">
              This deployment has no Gmail push topic, so Amoeba can only review mail when
              the inbox is scanned. Add one under Settings → Setup.
            </p>
          )}
        </div>
      )}

      {connection && senders.length > 0 && (
        <div>
          <div className="text-xs font-semibold text-muted mb-2 uppercase tracking-wide">Trusted Senders</div>
          <div className="space-y-1">
            {senders.map(s => (
              <div key={s.id} className="flex items-center justify-between px-3 py-2 rounded-lg bg-white/[0.03] text-xs">
                <div className="flex items-center gap-2">
                  <span className={`w-1.5 h-1.5 rounded-full ${s.is_trusted ? "bg-green" : "bg-muted"}`} />
                  <span>{s.sender_email}</span>
                  {s.is_trusted && <span className="text-green text-[10px]">auto-draft</span>}
                </div>
                <div className="flex items-center gap-2 text-muted">
                  <span>{s.approve_count}✓ {s.dismiss_count}✗</span>
                  {s.is_trusted && (
                    <button type="button" onClick={() => revokeTrust(s.id)} aria-label={`Revoke trust for ${s.sender_email}`} title="Revoke trust">
                      <Trash2 className="w-3 h-3 hover:text-red transition-colors" />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
