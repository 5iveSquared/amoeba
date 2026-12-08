/**
 * How Gmail inbox sync describes itself to a person.
 *
 * Mirrors `GmailSyncHealth` and `ScanResult` in
 * `backend/src/amoeba_api/schemas/connectors.py`. The wording lives here rather
 * than in the two components that need it because the Gmail tab and the Inbox
 * tab must not be able to disagree about whether sync is working — the previous
 * arrangement was that neither of them said anything at all.
 *
 * The incident: a connection reading `active`, a token refreshed that morning,
 * an inbox forty days unread with 237 messages behind it, no push watch ever
 * registered and nothing polling. Everything below exists to put one of those
 * facts on the screen.
 *
 * Every field is optional on arrival. The API sets
 * `response_model_exclude_none=True`, so a null is *absent* rather than null,
 * and an older backend omits the block entirely — which has to read as "not
 * known", never as "fine".
 */

export type GmailSyncHealth = {
  /** How far the inbox has been read. Absent means not once. */
  inbox_synced_through?: string;
  /** How long ago that was, in hours. Absent when there is no watermark. */
  hours_behind?: number;
  is_stale: boolean;
  stale_after_hours: number;
  /** False when this deployment has no Pub/Sub topic, so push can never work. */
  push_configured: boolean;
  push_registered: boolean;
  pubsub_watch_expiry?: string;
  can_scan: boolean;
  /** Gmail's own estimate of what is waiting. Absent when it would not say. */
  backlog_estimate?: number;
  /** How many messages one scan reads. */
  scan_limit: number;
};

export type GmailScanResult = {
  found: number;
  classified: number;
  remaining: number;
  unread: number;
  complete: boolean;
  synced_through?: string | null;
};

function plural(count: number, one: string, many: string) {
  return count === 1 ? one : many;
}

/** "40 days ago", "6 hours ago" — the unit a person would have used. */
export function describeAge(hours: number): string {
  if (hours < 1) return "less than an hour ago";
  if (hours < 48) {
    const whole = Math.round(hours);
    return `${whole} ${plural(whole, "hour", "hours")} ago`;
  }
  const days = Math.round(hours / 24);
  return `${days} ${plural(days, "day", "days")} ago`;
}

/** "Last synced 40 days ago — 237 messages may be waiting". */
export function staleSummary(sync: GmailSyncHealth): string {
  const when =
    sync.hours_behind === undefined
      ? "This inbox has never been scanned"
      : `Last synced ${describeAge(sync.hours_behind)}`;
  // "may be waiting", because `backlog_estimate` is Gmail's estimate of
  // everything past the watermark, not a count of bills. Stating it as a fact
  // would promise 237 bills and deliver three.
  const backlog =
    sync.backlog_estimate === undefined || sync.backlog_estimate === 0
      ? ""
      : ` — ${sync.backlog_estimate} ${plural(sync.backlog_estimate, "message", "messages")} may be waiting`;
  return `${when}${backlog}`;
}

/**
 * Which of the three push situations this mailbox is in.
 *
 * They are three different facts with three different answers, and a card that
 * renders two of them the same way is how a mailbox nothing is watching passes
 * for one that is:
 *
 * * `watched` — a topic is configured and this mailbox has a live watch, so
 *   every arriving email is reviewed by itself.
 * * `unwatched` — push is configured, but this mailbox has no live watch: it
 *   was connected before the topic was entered, or its watch lapsed. The daily
 *   renewal arms it; nobody has to reconnect anything.
 * * `unconfigured` — the deployment has no Pub/Sub topic at all, so no watch
 *   can exist and scanning is the only path. That one is a Settings → Setup
 *   job, not something this screen can fix.
 *
 * `unknown` is a sync block that never arrived — an older backend, or a status
 * call that failed — and must not read as any of the other three.
 */
export type PushState = "watched" | "unwatched" | "unconfigured" | "unknown";

export function pushState(sync: GmailSyncHealth | undefined): PushState {
  if (sync === undefined) return "unknown";
  if (!sync.push_configured) return "unconfigured";
  return sync.push_registered ? "watched" : "unwatched";
}

/**
 * Why nothing is arriving on its own, when nothing is.
 *
 * Returns `null` when push is registered and working, so the caller can render
 * nothing rather than reassurance nobody asked for. The two other answers name
 * what would change it: the deployment setting for one, and the renewal job
 * for the other — because "no watch" and "no push anywhere" look identical on
 * a screen and are fixed in completely different places.
 */
export function pushSummary(sync: GmailSyncHealth): string | null {
  if (!sync.push_configured) {
    return "Push updates are not set up for this deployment, so scanning is the only way mail reaches Amoeba. Add a Gmail push topic under Settings → Setup.";
  }
  if (!sync.push_registered) {
    return "No push watch is registered for this mailbox yet, so new mail will not arrive on its own until the daily watch renewal arms one.";
  }
  return null;
}

/** The "New mail arrives" row: what happens now, and until when. */
export function pushLabel(
  sync: GmailSyncHealth | undefined,
  formatDate: (value: string) => string
): string {
  switch (pushState(sync)) {
    case "unknown":
      return "—";
    case "watched":
      // The expiry is the whole point of saying "automatically": a watch lasts
      // seven days, so a date in the past is the first thing to look at when
      // mail stops arriving.
      return `Automatically, watch until ${
        sync?.pubsub_watch_expiry ? formatDate(sync.pubsub_watch_expiry) : "renewal"
      }`;
    case "unwatched":
      return "By scanning only — this mailbox has no watch yet";
    case "unconfigured":
      return "By scanning only — push is not set up here";
  }
}

/** What a scan did, including what it deliberately left for the next one. */
export function scanSummary(result: GmailScanResult): string {
  const head =
    result.found > 0
      ? `Found ${result.found} new ${plural(result.found, "item", "items")}.`
      : "No new items.";

  if (result.remaining > 0) {
    return `${head} Classified ${result.classified} ${plural(result.classified, "message", "messages")}, ${result.remaining} still waiting — scan again.`;
  }
  if (result.unread > 0) {
    return `${head} ${result.unread} ${plural(result.unread, "message", "messages")} could not be read and will be retried on the next scan.`;
  }
  return `${head} This inbox is now up to date.`;
}
