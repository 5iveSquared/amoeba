"use client";

import { useEffect, useState } from "react";
import { CheckCircle, RefreshCw, Shield, X, XCircle } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { Notice, NoticeAction } from "@/components/ui/Notice";
import { pushSummary, scanSummary, staleSummary } from "@/lib/gmail-sync";
import type { GmailScanResult } from "@/lib/gmail-sync";
import type { EmailInboxItem, GmailConnection, InboxList } from "./types";

function fmtDate(iso?: string | null) {
  if (!iso) return "—";
  return new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" }).format(new Date(iso));
}

function fmtAmount(amount?: string | null, currency?: string | null) {
  if (!amount) return "—";
  return new Intl.NumberFormat("en-US", { style: "currency", currency: currency ?? "USD" }).format(Number(amount));
}

function InboxItemRow({
  item,
  onApprove,
  onDismiss,
  showTrustedBadge,
}: {
  item: EmailInboxItem;
  onApprove?: (id: string) => void | Promise<void>;
  onDismiss?: (id: string) => void | Promise<void>;
  showTrustedBadge?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const itemLabel = item.extracted_vendor ?? item.sender_name ?? item.sender_email;

  // Await the action and always clear `busy` — otherwise a failed approve
  // leaves both buttons permanently disabled.
  async function handle(action: () => void | Promise<void>) {
    setBusy(true);
    try {
      await action();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex items-center gap-4 px-4 py-3 rounded-xl bg-white/[0.03] border border-white/[0.05] text-sm">
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 mb-0.5">
          <span className="font-medium truncate">{itemLabel}</span>
          {showTrustedBadge && (
            <span className="flex items-center gap-1 text-[10px] text-green">
              <Shield className="w-3 h-3" /> trusted
            </span>
          )}
          <span className="text-xs text-muted capitalize">{item.classification}</span>
        </div>
        <div className="text-xs text-muted truncate">{item.subject}</div>
      </div>
      <div className="text-right shrink-0">
        <div className="font-medium">{fmtAmount(item.extracted_amount, item.extracted_currency)}</div>
        <div className="text-xs text-muted">due {fmtDate(item.extracted_due_date)}</div>
      </div>
      <div className="text-xs text-muted shrink-0 w-16 text-right">{fmtDate(item.received_at)}</div>
      {onApprove && onDismiss && (
        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            disabled={busy}
            aria-label={`Approve bill from ${itemLabel}`}
            onClick={() => void handle(() => onApprove(item.id))}
            className="flex items-center gap-1 px-2.5 py-1 rounded-lg bg-green/10 text-green text-xs hover:bg-green/20 transition-colors disabled:opacity-50"
          >
            <CheckCircle className="w-3.5 h-3.5" /> Approve
          </button>
          <button
            type="button"
            disabled={busy}
            aria-label={`Dismiss email from ${itemLabel}`}
            onClick={() => void handle(() => onDismiss(item.id))}
            className="flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white/[0.06] text-muted text-xs hover:text-red hover:bg-red/10 transition-colors disabled:opacity-50"
          >
            <XCircle className="w-3.5 h-3.5" /> Dismiss
          </button>
        </div>
      )}
    </div>
  );
}

export function GmailInbox({
  businessId,
  client,
  connection,
  connectionError = false,
  onConnectionChanged,
}: {
  businessId: string;
  client: AmoebaApiClient;
  /** Owned by FinanceView; optional so the component stays renderable alone. */
  connection?: GmailConnection | null;
  /** True when the parent's status fetch failed — `connection` says nothing. */
  connectionError?: boolean;
  /** Re-checks the connection: after Gmail refuses us, and from Retry. */
  onConnectionChanged?: () => void | Promise<void>;
}) {
  const [inbox, setInbox] = useState<InboxList | null>(null);
  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [scanMsg, setScanMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  function describe(err: unknown, fallback: string) {
    return err instanceof Error ? `${fallback} ${err.message}` : fallback;
  }

  async function load() {
    setLoading(true);
    setError(null);
    try {
      const r = await client.get<InboxList>(`/v1/businesses/${businessId}/connectors/gmail/inbox`);
      setInbox(r.data);
    } catch (err: unknown) {
      setError(describe(err, "Could not load inbox."));
    } finally {
      setLoading(false);
    }
  }

  async function syncGmail() {
    setScanning(true);
    setScanMsg(null);
    try {
      const r = await client.post<GmailScanResult>(`/v1/businesses/${businessId}/connectors/gmail/scan`, {});
      // `found` alone was the whole message, and on a mailbox forty days behind
      // it said "Found 3 new items" while 187 messages were still unread —
      // true, and the reason nobody pressed the button a second time.
      setScanMsg(scanSummary(r.data));
      await load();
      // The watermark moved, so the staleness banner is now out of date one way
      // or the other. Re-read it rather than leaving "40 days ago" on screen
      // after a scan that fixed it.
      await onConnectionChanged?.();
    } catch (err: unknown) {
      setError(describe(err, "Sync failed. Check your Gmail connection."));
      // Gmail refused us — re-check the connection so an expired grant
      // explains itself here instead of only on the Gmail tab.
      await onConnectionChanged?.();
    } finally {
      setScanning(false);
    }
  }

  async function approve(itemId: string) {
    setError(null);
    try {
      await client.post(`/v1/businesses/${businessId}/connectors/gmail/inbox/${itemId}/approve`, {});
      await load();
    } catch (err: unknown) {
      setError(describe(err, "Failed to approve item."));
    }
  }

  async function dismiss(itemId: string) {
    setError(null);
    try {
      await client.post(`/v1/businesses/${businessId}/connectors/gmail/inbox/${itemId}/dismiss`, {});
      await load();
    } catch (err: unknown) {
      setError(describe(err, "Failed to dismiss item."));
    }
  }

  useEffect(() => { void load(); }, [businessId]);

  if (loading) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted py-8 justify-center">
        <RefreshCw className="w-4 h-4 animate-spin" /> Loading inbox…
      </div>
    );
  }

  const needsReauth = connection?.status === "needs_reauth";
  // Only an active connection has sync health worth reading; a dead grant is a
  // more specific explanation and has its own banner.
  const sync = connection?.status === "active" ? connection.sync : undefined;
  const pending = inbox?.pending_review ?? [];
  const autoDrafted = inbox?.auto_drafted ?? [];
  const isEmpty = pending.length === 0 && autoDrafted.length === 0;

  // A dismissible banner, never a replacement for the view — the header keeps
  // Sync/Refresh reachable and the list stays mounted when an action fails.
  const banner = error ? (
    <div
      role="alert"
      className="flex items-start gap-2 mb-4 px-3 py-2 rounded-lg bg-red/10 border border-red/20 text-red text-sm"
    >
      <span className="flex-1 min-w-0 break-words">{error}</span>
      <button
        type="button"
        onClick={() => setError(null)}
        aria-label="Dismiss error"
        className="shrink-0 text-red/70 hover:text-red transition-colors"
      >
        <X className="w-3.5 h-3.5" />
      </button>
    </div>
  ) : null;

  // Stale items can outlive the grant, so this belongs on the populated view
  // too — otherwise Sync is disabled with no explanation.
  const reauthBanner = needsReauth ? (
    <Notice title="Gmail connection expired">
      {isEmpty
        ? `This inbox is empty because Amoeba can no longer read ${connection?.gmail_address}.`
        : `Amoeba can no longer read ${connection?.gmail_address}, so nothing new is being detected.`}
      {" "}Reconnect in the Gmail tab to resume detecting bills.
    </Notice>
  ) : null;

  // The parent could not read the connection status, so this list cannot be
  // vouched for: an empty one may mean nothing was flagged, or may mean the
  // grant died and we have no way to know. Saying so is the whole point — the
  // silent `catch` this replaces let the ordinary "No flagged emails" stand,
  // which is a failure drawn as an empty success.
  //
  // Sync stays enabled: an unknown status is not a known-bad one, the scan may
  // well succeed, and if it does not it reports its own error above.
  const statusUnknownBanner = connectionError ? (
    <Notice
      title="Gmail connection status unavailable"
      action={
        <NoticeAction onClick={() => void onConnectionChanged?.()}>
          <RefreshCw className="w-3.5 h-3.5" />
          Retry
        </NoticeAction>
      }
    >
      Amoeba could not check this business&rsquo;s Gmail connection, so it cannot say whether
      this list is up to date.
    </Notice>
  ) : null;

  // An empty list is the symptom; this is the cause. The connection is live and
  // the grant is fine — nobody has read the mailbox for forty days, nothing is
  // going to unless someone presses Scan, and before this banner the screen
  // said none of that.
  const staleBanner = sync?.is_stale ? (
    <Notice
      title="Gmail inbox is behind"
      action={
        <NoticeAction onClick={() => void syncGmail()} disabled={scanning || loading}>
          <RefreshCw className={`w-3.5 h-3.5 ${scanning ? "animate-spin" : ""}`} />
          {scanning ? "Scanning…" : "Scan now"}
        </NoticeAction>
      }
    >
      {staleSummary(sync)}.{" "}
      {isEmpty
        ? "Bills may already be sitting in the inbox unread, which is why this list looks empty."
        : "Anything newer than that has not been looked at yet."}{" "}
      {pushSummary(sync) ?? ""} A scan reads up to {sync.scan_limit} messages at a time; scan
      again if it reports more waiting.
    </Notice>
  ) : null;

  const header = (
    <div className="flex items-center justify-between mb-4">
      <div className="flex items-center gap-2">
        {scanMsg && <span className="text-xs text-muted">{scanMsg}</span>}
      </div>
      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={syncGmail}
          disabled={scanning || loading || needsReauth}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-teal/10 text-teal text-xs font-medium hover:bg-teal/20 transition-colors disabled:opacity-50"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${scanning ? "animate-spin" : ""}`} />
          {scanning ? "Scanning…" : "Sync Gmail"}
        </button>
        <button type="button" onClick={load} disabled={loading || scanning} aria-label="Refresh inbox" className="text-xs text-muted hover:text-white transition-colors flex items-center gap-1 disabled:opacity-50">
          <RefreshCw className="w-3 h-3" /> Refresh
        </button>
      </div>
    </div>
  );

  if (isEmpty) {
    return (
      <>
        {banner}
        {header}
        {/* Precedence, not exclusivity: a known-expired grant is the more
            specific and more actionable explanation for an empty list, so it
            wins. Only when the connection is not known to be dead does the
            unreadable status get to explain the emptiness instead. */}
        {needsReauth ? reauthBanner : statusUnknownBanner ?? staleBanner ?? (
          <div className="text-sm text-muted py-8 text-center">
            {error
              ? "Nothing to show — retry with Refresh above."
              : "No flagged emails. Bills and invoices detected in Gmail will appear here."}
          </div>
        )}
      </>
    );
  }

  return (
    <div className="space-y-6">
      {banner}
      {header}
      {/* Same precedence as the empty branch: never more than one at once. */}
      {reauthBanner ?? statusUnknownBanner ?? staleBanner}
      {pending.length > 0 && (
        <section>
          <div className="text-xs font-semibold text-muted uppercase tracking-wide mb-3">
            Needs Review ({pending.length})
          </div>
          <div className="space-y-2">
            {pending.map(item => (
              <InboxItemRow key={item.id} item={item} onApprove={approve} onDismiss={dismiss} />
            ))}
          </div>
        </section>
      )}

      {autoDrafted.length > 0 && (
        <section>
          <div className="text-xs font-semibold text-muted uppercase tracking-wide mb-3">
            Auto-Drafted ({autoDrafted.length})
          </div>
          <div className="space-y-2">
            {autoDrafted.map(item => (
              <InboxItemRow key={item.id} item={item} onDismiss={dismiss} showTrustedBadge />
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
