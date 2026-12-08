"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  Inbox,
  Loader2,
  Mail,
  RefreshCw,
  ShieldCheck,
  Terminal,
  Zap
} from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import { formatDateTime, messageFor } from "@/lib/agents";
import {
  fetchAutomations,
  relativeAge,
  runScheduledJob,
  setScheduledJobEnabled,
  summaryText,
  type AutomationsClient,
  type AutomationsOverview,
  type ConnectionHealth,
  type EventTrigger,
  type JobState,
  type PromotedRule,
  type RunMechanism,
  type RunPreview,
  type WouldSend,
  type ScheduledJob,
  type TaskHealth
} from "@/lib/automations";

/** Navigate to an app path, carrying the business — AmoebaApp's `navigateToPath`. */
type Navigate = (path: string, businessId: string) => void;

/**
 * The Automations screen: what should be running, whether it is, what failed.
 *
 * It exists because of a specific failure. This deployment's Gmail sync stopped
 * pulling bills forty days before anybody noticed, with 237 messages waiting,
 * and the cause was that no Cloud Scheduler job had ever been created — no
 * Pub/Sub watch had ever been registered, and nothing runs periodically in
 * local development at all. Every screen in the product looked healthy while
 * nothing happened.
 *
 * Two rules follow from that, and both are load-bearing:
 *
 * 1. **Nothing is invented.** Every number and timestamp here was recorded by
 *    the server. There is no "last run 2h ago" for a job that has never run.
 * 2. **"Never" is said out loud.** A job with no recorded run is the most
 *    important thing this screen can show, so it gets the loudest treatment and
 *    is told how to be fixed — a Cloud Scheduler job pointed at its route.
 *
 * It is a report, not a builder. Amoeba's automation already exists as agents,
 * event triggers and promoted rules; there is nothing to assemble here.
 */
export function Automations({
  businessId,
  businessLabel,
  client,
  navigate
}: {
  businessId: string;
  businessLabel: string;
  client: AutomationsClient;
  navigate: Navigate;
}) {
  const [overview, setOverview] = useState<AutomationsOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (businessId === "all") return;
    let current = true;
    setOverview(null);
    setError(null);
    fetchAutomations(client, businessId)
      .then((data) => {
        if (current) setOverview(data);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId, attempt]);

  const retry = useCallback(() => setAttempt((value) => value + 1), []);
  // After a switch or a run: re-read without blanking the screen, so the row's
  // last run and state catch up while the person is still looking at it.
  const reload = useCallback(
    () =>
      fetchAutomations(client, businessId)
        .then(setOverview)
        .catch(() => undefined),
    [client, businessId]
  );
  const go = useCallback(
    (path: string) => navigate(path, businessId),
    [navigate, businessId]
  );

  if (businessId === "all") {
    return (
      <>
        <AutomationsHeader businessLabel={businessLabel} />
        <Panel className="grid min-h-[160px] place-items-center text-center text-muted">
          <p className="max-w-sm">
            Automation is reported per business — mailboxes, queued work and standing
            permissions all belong to one set of books. Choose one business in the switcher
            above.
          </p>
        </Panel>
      </>
    );
  }

  return (
    <>
      <AutomationsHeader
        businessLabel={businessLabel}
        actions={
          <Button variant="ghost" type="button" onClick={retry}>
            <RefreshCw size={14} aria-hidden /> Refresh
          </Button>
        }
      />
      {error ? (
        <Panel border="border-red/30" className="grid gap-2" role="alert">
          <div className="flex items-start gap-2">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
            <div className="text-xs leading-normal">
              <p className="m-0 font-semibold text-text">Could not load automation status</p>
              <p className="m-0 mt-1 text-muted">{error}</p>
            </div>
          </div>
          <div>
            <Button variant="ghost" type="button" onClick={retry}>
              <RefreshCw size={14} aria-hidden /> Retry
            </Button>
          </div>
        </Panel>
      ) : overview === null ? (
        <Panel>
          <p className="m-0 flex items-center gap-2 text-muted text-sm" aria-live="polite">
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            Checking what is scheduled…
          </p>
        </Panel>
      ) : (
        <div className="grid gap-3.5">
          <ScheduledJobsSection overview={overview} client={client} onChanged={reload} onOpen={go} />
          <ConnectionSection connection={overview.connection} onOpen={go} />
          <EventTriggersSection triggers={overview.event_triggers} onOpen={go} />
          <TaskHealthSection health={overview.task_health} onOpen={go} />
          <PromotedRulesSection rules={overview.promoted_rules} onOpen={go} />
          {overview.generated_at ? (
            <p className="m-0 text-faint text-[11px]">
              Read at {formatDateTime(overview.generated_at)}. Every value on this screen was
              recorded by the server; nothing here is estimated.
            </p>
          ) : null}
        </div>
      )}
    </>
  );
}

function AutomationsHeader({
  businessLabel,
  actions
}: {
  businessLabel: string;
  actions?: ReactNode;
}) {
  return (
    <div className="mb-[18px] flex items-start justify-between gap-[18px]">
      <div className="min-w-0">
        <div className="text-[#9b7cff] text-xs font-bold uppercase tracking-[0.07em]">
          Operating · {businessLabel}
        </div>
        <h1 className="wrap-anywhere">Automations</h1>
        <p className="text-muted leading-normal">
          What is supposed to run by itself, whether it ran, and what failed.
        </p>
      </div>
      {actions ? <div className="mt-3.5 flex flex-wrap gap-2">{actions}</div> : null}
    </div>
  );
}

// ── Shared state vocabulary ──────────────────────────────────────────────────

type Tone = "good" | "warn" | "bad" | "idle";

const TONE_BADGE: Record<Tone, string> = {
  good: "border-green/30 bg-green/10 text-green",
  // Amber for "this stopped happening", red for "this is broken or was never
  // set up at all". Never-run is red on purpose: it is the state that hid an
  // outage for forty days.
  warn: "border-amber/40 bg-amber/15 text-amber font-semibold",
  bad: "border-red/40 bg-red/15 text-red font-semibold",
  idle: "border-line bg-white/[0.04] text-muted"
};

const TONE_BORDER: Record<Tone, string> = {
  good: "border-line",
  warn: "border-amber/30",
  bad: "border-red/30",
  idle: "border-line"
};

const JOB_STATE: Record<string, { label: string; tone: Tone }> = {
  healthy: { label: "Running on schedule", tone: "good" },
  running: { label: "In progress", tone: "good" },
  paused: { label: "Paused", tone: "idle" },
  stale: { label: "Overdue", tone: "warn" },
  failing: { label: "Last run failed", tone: "bad" },
  never_run: { label: "Never run", tone: "bad" }
};

function jobState(state: JobState): { label: string; tone: Tone } {
  return JOB_STATE[state] ?? { label: state, tone: "idle" };
}

function StateBadge({ label, tone }: { label: string; tone: Tone }) {
  const Icon = tone === "good" ? CheckCircle2 : tone === "idle" ? Clock : AlertTriangle;
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] ${TONE_BADGE[tone]}`}
    >
      <Icon className="h-3 w-3" aria-hidden />
      {label}
    </span>
  );
}

function SectionHeading({
  icon,
  title,
  blurb,
  action
}: {
  icon: ReactNode;
  title: string;
  blurb: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="flex min-w-0 items-start gap-2.5">
        <span className="grid h-7 w-7 shrink-0 place-items-center rounded-[6px] bg-[#1a3040]">
          {icon}
        </span>
        <div className="min-w-0">
          <h2 className="m-0 text-sm">{title}</h2>
          <p className="m-0 mt-0.5 text-muted text-xs leading-normal">{blurb}</p>
        </div>
      </div>
      {action ?? null}
    </div>
  );
}

function OpenLink({
  label,
  path,
  onOpen
}: {
  label: string;
  path: string;
  onOpen: (path: string) => void;
}) {
  return (
    <Button
      variant="ghost"
      type="button"
      className="min-h-8 px-2.5 text-xs"
      aria-label={label}
      onClick={() => onOpen(path)}
    >
      {label} <ExternalLink size={12} aria-hidden />
    </Button>
  );
}

/**
 * What drove a job's last run, in the words the screen says.
 *
 * Read off the recorded run, never off the switch. "The in-app scheduler is
 * enabled" and "this job ran" are different claims, and the second one is the
 * only one this screen is allowed to make from a heartbeat — a job whose
 * scheduler is switched on and which has still never run is a broken
 * scheduler, so that is what it says.
 */
function MechanismLine({ job }: { job: ScheduledJob }) {
  const mechanism: RunMechanism = job.mechanism ?? (job.last_run ? "unknown" : "none");
  if (mechanism === "none") {
    return (
      <p className="m-0 text-faint text-[11px] leading-normal">
        {job.in_app_scheduler
          ? "Amoeba’s in-app scheduler is switched on for this deployment, and has still never recorded a run of this job — so it is not running here. On Cloud Run that needs a minimum instance with CPU always allocated."
          : "Nothing has driven this job: no call from outside, and Amoeba’s own scheduler is switched off."}
      </p>
    );
  }
  const driver =
    mechanism === "in_app"
      ? "Amoeba’s in-app scheduler"
      : mechanism === "external"
        ? "a call from outside Amoeba, such as Cloud Scheduler"
        : mechanism === "manual"
          ? "someone pressing Run now"
          : "something that recorded no request id";
  return (
    <p className="m-0 text-faint text-[11px] leading-normal">
      Last run was driven by {driver}.
      {mechanism !== "in_app" && job.in_app_scheduler
        ? " Amoeba’s own scheduler is switched on as well; whichever gets there first records the run."
        : ""}
    </p>
  );
}

/** The copyable curl a Cloud Scheduler job would run. */
function RouteHint({ job }: { job: ScheduledJob }) {
  return (
    <pre className="m-0 overflow-x-auto rounded border border-teal/[0.14] bg-[#071013] p-2.5 text-muted text-[11px]">
      {job.method} {job.path}
    </pre>
  );
}

// ── Scheduled jobs ───────────────────────────────────────────────────────────

function ScheduledJobsSection({
  overview,
  client,
  onChanged,
  onOpen
}: {
  overview: AutomationsOverview;
  client: AutomationsClient;
  onChanged: () => Promise<unknown>;
  onOpen: (path: string) => void;
}) {
  const jobs = overview.scheduled_jobs;
  const neverRun = jobs.filter((job) => job.never_run);
  return (
    <Panel className="grid gap-3">
      <SectionHeading
        icon={<Clock className="h-3.5 w-3.5 text-teal" aria-hidden />}
        title="Scheduled jobs"
        blurb="Work that has to happen on a timer, whether something outside calls it or Amoeba runs it itself. Each one records every invocation, so “last run” is a fact rather than a guess."
        action={
          <OpenLink label="Connections" path="/agents/connections" onOpen={onOpen} />
        }
      />

      <p className="m-0 text-muted text-xs leading-normal">
        {overview.in_app_scheduler
          ? "This deployment runs the schedule itself: Amoeba ticks these jobs in the API process, on the cadence each one declares. A call from outside still works, and is recorded the same way."
          : "This deployment waits to be called: each job below needs something outside Amoeba — Cloud Scheduler here — to POST its route on a timer. Amoeba can run them itself instead; the switch is under Settings → Setup."}
      </p>

      {!overview.scheduler_configured && !overview.in_app_scheduler ? (
        <div
          className="flex items-start gap-2 rounded border border-red/40 bg-red/10 p-3"
          role="alert"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
          <div className="text-xs leading-normal">
            <p className="m-0 font-semibold text-text">
              This deployment has no scheduler token, so none of these jobs can run.
            </p>
            <p className="m-0 mt-1 text-muted">
              The scheduled routes refuse an unauthenticated caller rather than accepting an
              empty secret, so until <code>AMOEBA_GOOGLE_SCHEDULER_TOKEN</code> is set they
              are closed. Generate one under Connections, put it in this deployment&apos;s
              environment, and restart the API.
            </p>
          </div>
        </div>
      ) : neverRun.length > 0 ? (
        <div
          className="flex items-start gap-2 rounded border border-red/40 bg-red/10 p-3"
          role="alert"
        >
          <Terminal className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
          <div className="text-xs leading-normal">
            <p className="m-0 font-semibold text-text">
              {neverRun.length === jobs.length
                ? "None of these jobs has ever run."
                : `${neverRun.length} of these jobs has never run.`}
            </p>
            {overview.in_app_scheduler ? (
              <p className="m-0 mt-1 text-muted">
                A switch being on is not the same as a job running. Amoeba&apos;s own scheduler
                is enabled, so a run should be recorded within minutes of the API starting — if
                none is, this process is not ticking. On Cloud Run that needs a minimum instance
                and CPU always allocated; otherwise check the API logs for{" "}
                <code>in_app_scheduler.started</code>.
              </p>
            ) : (
              <p className="m-0 mt-1 text-muted">
                A token being set is not the same as a schedule existing. Each job below needs a
                Cloud Scheduler job of its own, pointed at its route with{" "}
                <code>Authorization: Bearer &lt;token&gt;</code> at the cadence shown. This is
                exactly what was missing when the inbox stopped pulling bills for forty days.
              </p>
            )}
          </div>
        </div>
      ) : null}

      <div className="grid gap-2.5">
        {jobs.map((job) => (
          <ScheduledJobCard
            key={job.key}
            job={job}
            canControl={overview.can_control}
            client={client}
            onChanged={onChanged}
            onOpen={onOpen}
          />
        ))}
      </div>
    </Panel>
  );
}

const REMINDERS_KEY = "gmail_send_reminders";

type RunOutcome = { kind: "ran"; text: string } | { kind: "error"; text: string };

function isPreview(value: unknown): value is RunPreview {
  return Boolean(value && typeof value === "object" && "preview" in value);
}

/** The on/off switch: green with the knob right is on, grey with it left is off. */
function JobSwitch({
  job,
  on,
  disabled,
  onToggle
}: {
  job: ScheduledJob;
  on: boolean;
  disabled: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={`${job.name} on or off`}
      disabled={disabled}
      onClick={disabled ? undefined : onToggle}
      className={`relative h-5 w-9 shrink-0 rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-60 ${
        on ? "border-green/40 bg-green" : "border-line bg-white/[0.12]"
      }`}
    >
      <span
        aria-hidden
        className={`absolute top-0.5 h-3.5 w-3.5 rounded-full bg-white transition-all ${
          on ? "left-[18px]" : "left-0.5"
        }`}
      />
    </button>
  );
}

/** Preview rows by the business that sends them, in the order the server listed them. */
function byBusiness(items: WouldSend[]): [string, WouldSend[]][] {
  const groups = new Map<string, WouldSend[]>();
  for (const item of items) {
    const name = item.business_name ?? "Unnamed business";
    groups.set(name, [...(groups.get(name) ?? []), item]);
  }
  return [...groups.entries()];
}

/** One reminder's line. A missing number or amount is a dash, never a dangling currency. */
function reminderLine(item: WouldSend): string {
  const amount = item.amount_due ? `${item.amount_due} ${item.currency}` : "—";
  const due = item.due_date ? `, due ${item.due_date}` : "";
  return `${item.document_number ?? "—"}, ${amount}${due}`;
}

/** Who would be emailed, grouped by the business that sends it. Each amount keeps its own currency. */
function ReminderList({ items }: { items: WouldSend[] }) {
  return (
    <div className="grid gap-2">
      {byBusiness(items).map(([business, rows]) => (
        <div key={business} role="group" aria-label={business} className="grid gap-1">
          <p className="m-0 font-semibold text-text">{business}</p>
          <ul className="m-0 grid list-none gap-1 p-0">
            {rows.map((item) => (
              <li key={item.item_id} className="text-muted wrap-anywhere">
                <span className="text-text">{item.recipient}</span> — {reminderLine(item)}
                {item.to_own_mailbox
                  ? " (bill reminder to the business's own mailbox)"
                  : ` · from ${item.sender}`}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

/** Who will be emailed, before anyone is. */
function ReminderPreview({
  items,
  busy,
  onConfirm,
  onCancel
}: {
  items: WouldSend[];
  busy: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <div
      role="alertdialog"
      aria-label="Payment reminders to be sent"
      className="grid gap-2 rounded border border-amber/40 bg-amber/10 p-3 text-xs leading-normal"
    >
      {items.length === 0 ? (
        <p className="m-0 text-text">No reminders are due, so nothing would be sent.</p>
      ) : (
        <>
          <p className="m-0 font-semibold text-text">
            {items.length === 1 ? "1 reminder" : `${items.length} reminders`} would be emailed
            now:
          </p>
          <ReminderList items={items} />
        </>
      )}
      <div className="flex flex-wrap gap-2">
        {items.length > 0 ? (
          <Button type="button" className="min-h-8 px-2.5 text-xs" disabled={busy} onClick={onConfirm}>
            Send {items.length === 1 ? "this reminder" : `these ${items.length} reminders`}
          </Button>
        ) : null}
        <Button
          variant="ghost"
          type="button"
          className="min-h-8 px-2.5 text-xs"
          disabled={busy}
          onClick={onCancel}
        >
          {items.length > 0 ? "Cancel" : "Close"}
        </Button>
      </div>
    </div>
  );
}

/** What switching reminders on would do right now, read before the switch. */
function TurnOnPreview({ items }: { items: WouldSend[] | "loading" | "unavailable" }) {
  if (items === "loading") return <p className="m-0 text-muted">Checking who is due a reminder…</p>;
  if (items === "unavailable") {
    return <p className="m-0 text-muted">Could not check who is due a reminder right now.</p>;
  }
  if (items.length === 0) return <p className="m-0 text-muted">Nobody is due a reminder right now.</p>;
  return (
    <>
      <p className="m-0 text-text">
        Right now that would email {items.length === 1 ? "1 reminder" : `${items.length} reminders`}:
      </p>
      <ReminderList items={items} />
    </>
  );
}

function ScheduledJobCard({
  job,
  canControl,
  client,
  onChanged,
  onOpen
}: {
  job: ScheduledJob;
  canControl: boolean;
  client: AutomationsClient;
  onChanged: () => Promise<unknown>;
  onOpen: (path: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [askOn, setAskOn] = useState(false);
  const [preview, setPreview] = useState<RunPreview | null>(null);
  const [turnOnPreview, setTurnOnPreview] = useState<WouldSend[] | "loading" | "unavailable">(
    "loading"
  );
  const [outcome, setOutcome] = useState<RunOutcome | null>(null);
  const enabled = job.enabled !== false;
  const running = job.state === "running";
  const isReminders = job.key === REMINDERS_KEY;

  async function applySwitch(next: boolean) {
    setBusy(true);
    setOutcome(null);
    setAskOn(false);
    try {
      await setScheduledJobEnabled(client, job.key, next, job.version ?? 0);
      await onChanged();
    } catch (caught: unknown) {
      setOutcome({ kind: "error", text: messageFor(caught) });
      // A conflict means the card is stale; re-read so a retry quotes the
      // current version. The error above stays visible.
      await onChanged();
    } finally {
      setBusy(false);
    }
  }

  function toggle() {
    // Turning reminders on is the one switch that starts emailing customers by
    // itself, so it waits for a yes.
    if (isReminders && !enabled) {
      setAskOn(true);
      void loadTurnOnPreview();
      return;
    }
    void applySwitch(!enabled);
  }

  // The question shows who switching on would email. The preview only reads,
  // so the server answers it while reminders are still off.
  async function loadTurnOnPreview() {
    setTurnOnPreview("loading");
    try {
      const result = await runScheduledJob(client, job.key);
      setTurnOnPreview(isPreview(result) ? result.would_send : "unavailable");
    } catch {
      setTurnOnPreview("unavailable");
    }
  }

  async function run(previewToken?: string) {
    setBusy(true);
    setOutcome(null);
    try {
      const result = await runScheduledJob(client, job.key, previewToken);
      if (isPreview(result)) {
        setPreview(result);
        return;
      }
      setPreview(null);
      const counts = summaryText(result.summary);
      setOutcome({ kind: "ran", text: counts ? `Ran just now: ${counts}.` : "Ran just now." });
      await onChanged();
    } catch (caught: unknown) {
      setPreview(null);
      setOutcome({ kind: "error", text: messageFor(caught) });
      await onChanged();
    } finally {
      setBusy(false);
    }
  }

  const { label, tone } = jobState(job.state);
  return (
    <div className={`grid gap-2 rounded border p-3 ${TONE_BORDER[tone]}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <strong className="text-sm">{job.name}</strong>
            <StateBadge label={label} tone={tone} />
          </div>
          <p className="m-0 mt-1 max-w-[70ch] text-muted text-xs leading-normal">
            {job.description}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <JobSwitch
            job={job}
            on={enabled}
            disabled={!canControl || busy}
            onToggle={toggle}
          />
          <Button
            variant="ghost"
            type="button"
            className="min-h-8 px-2.5 text-xs"
            aria-label={`Run ${job.name} now`}
            disabled={!canControl || !enabled || running || busy}
            onClick={canControl ? () => void run() : undefined}
          >
            Run now
          </Button>
          {job.related_view ? (
            <OpenLink
              label={`Open ${job.name.toLowerCase()} details`}
              path={job.related_view}
              onOpen={onOpen}
            />
          ) : null}
        </div>
      </div>

      {askOn ? (
        <div
          role="alertdialog"
          aria-label="Turn on payment reminders"
          className="grid gap-2 rounded border border-amber/40 bg-amber/10 p-3 text-xs leading-normal"
        >
          <p className="m-0 text-text">
            Turn on payment reminders? Sending starts at the next run, which can be within a
            minute, and from then on it emails customers every morning.
          </p>
          <TurnOnPreview items={turnOnPreview} />
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              className="min-h-8 px-2.5 text-xs"
              // Not before the list is in: the point of asking is that they see it.
              disabled={busy || turnOnPreview === "loading"}
              onClick={() => void applySwitch(true)}
            >
              Turn on
            </Button>
            <Button
              variant="ghost"
              type="button"
              className="min-h-8 px-2.5 text-xs"
              onClick={() => setAskOn(false)}
            >
              Cancel
            </Button>
          </div>
        </div>
      ) : null}

      {preview ? (
        <ReminderPreview
          items={preview.would_send}
          busy={busy}
          onConfirm={() => void run(preview.preview_token)}
          onCancel={() => setPreview(null)}
        />
      ) : null}

      {outcome ? (
        <p
          role={outcome.kind === "error" ? "alert" : "status"}
          className={`m-0 text-xs leading-normal wrap-anywhere ${
            outcome.kind === "error" ? "text-red" : "text-muted"
          }`}
        >
          {outcome.text}
        </p>
      ) : null}

      <dl className="m-0 grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Fact label="Expected" value={job.cadence} />
        <Fact
          label="Last run"
          value={
            job.last_run?.finished_at
              ? `${formatDateTime(job.last_run.finished_at)} (${relativeAge(job.last_run.finished_at) ?? "—"})`
              : job.last_run?.started_at
                ? `Started ${formatDateTime(job.last_run.started_at)}, never finished`
                : "Never"
          }
          tone={job.last_run?.finished_at ? undefined : "bad"}
        />
        <Fact
          label="Runs (30d)"
          value={job.runs_30d === 0 ? "None" : String(job.runs_30d)}
          tone={job.runs_30d === 0 ? "bad" : undefined}
        />
        <Fact
          label="Failed (30d)"
          value={String(job.failed_30d)}
          tone={job.failed_30d > 0 ? "bad" : undefined}
        />
      </dl>

      {!enabled ? (
        <p className="m-0 text-xs leading-normal text-amber">
          Paused
          {job.changed_at ? ` since ${formatDateTime(job.changed_at)}` : ""}
          {job.changed_by_name ? ` by ${job.changed_by_name}` : ""}. Nothing will run it, from outside or
          from Amoeba, until it is switched back on.
        </p>
      ) : job.never_run ? (
        <p className="m-0 text-xs leading-normal text-amber">
          Nothing has ever called this route, so there is nothing to report about it. Create a
          Cloud Scheduler job for it — {job.cadence.toLowerCase()} — and its first run will
          appear here.
        </p>
      ) : job.overdue ? (
        <p className="m-0 text-xs leading-normal text-amber">
          Expected {job.cadence.toLowerCase()}, and the last run finished more than{" "}
          {job.overdue_after} ago. Whatever calls this route has stopped calling it.
        </p>
      ) : job.last_run?.ok === false ? (
        <p className="m-0 text-xs leading-normal text-red wrap-anywhere">
          Last run failed: {job.last_run.error ?? "no reason was recorded."}
        </p>
      ) : job.last_run ? (
        <p className="m-0 text-muted text-xs leading-normal">
          {summaryText(job.last_run.summary) ?? "The run recorded no counts."}
        </p>
      ) : null}

      <MechanismLine job={job} />

      {job.never_run && enabled ? <RouteHint job={job} /> : null}

      {job.recent_failures.length > 0 ? (
        <details className="group text-xs">
          <summary className="cursor-pointer select-none text-muted">
            {job.recent_failures.length} recent failure
            {job.recent_failures.length === 1 ? "" : "s"}
          </summary>
          <ul className="m-0 mt-1.5 grid list-none gap-1 p-0">
            {job.recent_failures.map((run) => (
              <li key={`${run.started_at}`} className="text-muted wrap-anywhere">
                <span className="text-faint">{formatDateTime(run.started_at)}</span> —{" "}
                {run.error ?? "no reason recorded"}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function Fact({
  label,
  value,
  tone
}: {
  label: string;
  value: ReactNode;
  tone?: "bad" | "warn";
}) {
  const colour = tone === "bad" ? "text-red" : tone === "warn" ? "text-amber" : "text-text";
  return (
    <div className="min-w-0">
      <dt className="text-faint text-[10px] uppercase tracking-[0.06em]">{label}</dt>
      <dd className={`m-0 mt-0.5 text-xs font-semibold wrap-anywhere ${colour}`}>{value}</dd>
    </div>
  );
}

// ── Connection health ────────────────────────────────────────────────────────

const CONNECTION_STATE: Record<string, { label: string; tone: Tone }> = {
  synced: { label: "Syncing", tone: "good" },
  stale: { label: "Sync stalled", tone: "warn" },
  never_synced: { label: "Never synced", tone: "bad" }
};

function ConnectionSection({
  connection,
  onOpen
}: {
  connection: ConnectionHealth | null;
  onOpen: (path: string) => void;
}) {
  return (
    <Panel
      border={
        connection && connection.state !== "synced"
          ? TONE_BORDER[CONNECTION_STATE[connection.state]?.tone ?? "idle"]
          : "border-line"
      }
      className="grid gap-3"
    >
      <SectionHeading
        icon={<Mail className="h-3.5 w-3.5 text-teal" aria-hidden />}
        title="Connection health"
        blurb="How far through the mailbox the inbox sweep has actually got. This watermark is what 237 waiting messages looked like from the inside."
        action={<OpenLink label="Connections" path="/agents/connections" onOpen={onOpen} />}
      />
      {connection === null ? (
        <p className="m-0 text-muted text-xs leading-normal">
          No Gmail account is connected to this business, so there is no inbox to sweep and
          nothing for the Gmail jobs above to do here.
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <code className="text-text text-xs">{connection.gmail_address}</code>
            <StateBadge {...(CONNECTION_STATE[connection.state] ?? { label: connection.state, tone: "idle" as Tone })} />
            {connection.is_active ? null : <StateBadge label="Disconnected" tone="bad" />}
          </div>
          <dl className="m-0 grid grid-cols-2 gap-2 sm:grid-cols-3">
            <Fact
              label="Synced through"
              value={
                connection.inbox_synced_through
                  ? `${formatDateTime(connection.inbox_synced_through)} (${relativeAge(connection.inbox_synced_through) ?? "—"})`
                  : "Never"
              }
              tone={connection.inbox_synced_through ? undefined : "bad"}
            />
            <Fact
              label="Push watch"
              value={
                connection.push_configured === false
                  ? "Not set up for this deployment"
                  : !connection.watch_registered
                    ? "Never registered"
                    : connection.watch_expired
                      ? `Expired ${formatDateTime(connection.watch_expires_at)}`
                      : `Expires ${formatDateTime(connection.watch_expires_at)}`
              }
              tone={!connection.watch_registered || connection.watch_expired ? "bad" : undefined}
            />
            <Fact label="Connected" value={formatDateTime(connection.connected_at)} />
          </dl>
          {connection.state === "never_synced" ? (
            <p className="m-0 text-xs leading-normal text-amber">
              No scan has ever completed for this mailbox, so nothing in it has been read. The
              inbox sweep above is what moves this forward.
            </p>
          ) : connection.state === "stale" ? (
            <p className="m-0 text-xs leading-normal text-amber">
              The watermark has not moved in over {connection.stale_after_hours} hours. Mail
              that arrived since then has not been looked at.
            </p>
          ) : null}
          {/* Three states, three different places to go. The first is a
              deployment setting, the second is a job that will fix itself, and
              the third is a lapsed watch — and they used to share one
              sentence. */}
          {connection.push_configured === false ? (
            <p className="m-0 text-xs leading-normal text-amber">
              This deployment has no Gmail push topic, so no watch can be registered and the
              sweep above is the only thing that ever reads this mailbox. Enter one under
              Settings → Setup and the watch renewal job arms this mailbox on its next run.
            </p>
          ) : connection.watch_registered && connection.watch_expired ? (
            <p className="m-0 text-xs leading-normal text-amber">
              The push watch has expired. Google stops sending notifications silently, so new
              mail only arrives via the sweep until the watch is renewed.
            </p>
          ) : !connection.watch_registered ? (
            <p className="m-0 text-xs leading-normal text-amber">
              Push is set up for this deployment, but no watch has been registered for this
              mailbox yet, so Gmail has never notified Amoeba about new mail. The watch
              renewal job arms it; nothing needs reconnecting.
            </p>
          ) : null}
        </>
      )}
    </Panel>
  );
}

// ── Event triggers ───────────────────────────────────────────────────────────

function EventTriggersSection({
  triggers,
  onOpen
}: {
  triggers: EventTrigger[];
  onOpen: (path: string) => void;
}) {
  return (
    <Panel className="grid gap-3">
      <SectionHeading
        icon={<Zap className="h-3.5 w-3.5 text-teal" aria-hidden />}
        title="Event triggers"
        blurb="Work that arrives on its own, when something happens in the books. Each is counted by the tasks it actually queued."
        action={<OpenLink label="Agent tasks" path="/agents/tasks" onOpen={onOpen} />}
      />
      <Table>
        <thead>
          <tr>
            <Th>Trigger</Th>
            <Th>Agent</Th>
            <Th>Last queued</Th>
            <Th>Queued (30d)</Th>
            <Th>
              <span className="sr-only">Actions</span>
            </Th>
          </tr>
        </thead>
        <tbody>
          {triggers.map((trigger) => (
            <tr key={trigger.key}>
              <Td className="text-xs">
                <div className="text-text">{trigger.name}</div>
                <div className="max-w-[46ch] text-faint text-[11px] leading-normal">
                  {trigger.description}
                </div>
              </Td>
              <Td className="text-xs">
                <code className="text-muted text-[11px]">{trigger.agent_key}</code>
              </Td>
              <Td className="whitespace-nowrap text-xs">
                {trigger.last_queued_at ? (
                  <span className="text-muted">
                    {relativeAge(trigger.last_queued_at) ?? formatDateTime(trigger.last_queued_at)}
                  </span>
                ) : (
                  <span className="text-amber">Never fired</span>
                )}
              </Td>
              <Td className="whitespace-nowrap text-muted text-xs">
                {trigger.queued_30d === 0 ? <span className="text-faint">0</span> : trigger.queued_30d}
              </Td>
              <Td className="whitespace-nowrap text-right">
                {trigger.related_view ? (
                  <OpenLink
                    label={`Open ${trigger.name.toLowerCase()}`}
                    path={trigger.related_view}
                    onOpen={onOpen}
                  />
                ) : null}
              </Td>
            </tr>
          ))}
        </tbody>
      </Table>
      <p className="m-0 text-faint text-[11px] leading-normal">
        A trigger that has never fired is not broken — it means the thing it waits for has not
        happened in this business yet. Queued work only moves if the agent task runner above is
        being called.
      </p>
    </Panel>
  );
}

// ── Agent task health ────────────────────────────────────────────────────────

const HIGHLIGHTED_STATUSES = ["queued", "waiting", "failed", "skipped"] as const;

function TaskHealthSection({
  health,
  onOpen
}: {
  health: TaskHealth;
  onOpen: (path: string) => void;
}) {
  const failures = health.recent_failures;
  const bad = (health.counts.failed ?? 0) + (health.counts.skipped ?? 0);
  return (
    <Panel border={bad > 0 ? "border-amber/30" : "border-line"} className="grid gap-3">
      <SectionHeading
        icon={<Inbox className="h-3.5 w-3.5 text-teal" aria-hidden />}
        title="Agent task health"
        blurb="The queue the event triggers fill and the task runner empties."
        action={<OpenLink label="Agent tasks" path="/agents/tasks" onOpen={onOpen} />}
      />
      <dl className="m-0 grid grid-cols-2 gap-2 sm:grid-cols-4">
        {HIGHLIGHTED_STATUSES.map((status) => {
          const value = health.counts[status] ?? 0;
          return (
            <Fact
              key={status}
              label={status}
              value={String(value)}
              tone={value > 0 && (status === "failed" || status === "skipped") ? "bad" : undefined}
            />
          );
        })}
      </dl>
      {failures.length === 0 ? (
        <p className="m-0 text-muted text-xs leading-normal">
          No failed or skipped tasks. {(health.counts.completed ?? 0) === 0
            ? "No task has completed yet either."
            : `${health.counts.completed} have completed.`}
        </p>
      ) : (
        <Table>
          <thead>
            <tr>
              <Th>Status</Th>
              <Th>Task</Th>
              <Th>Reason</Th>
              <Th>When</Th>
            </tr>
          </thead>
          <tbody>
            {failures.map((failure) => (
              <tr key={failure.id}>
                <Td className="whitespace-nowrap text-xs">
                  <span className={failure.status === "failed" ? "text-red" : "text-amber"}>
                    {failure.status}
                  </span>
                </Td>
                <Td className="text-xs">
                  <div className="text-text wrap-anywhere">{failure.title}</div>
                  <code className="text-faint text-[10px]">
                    {failure.agent_name ?? failure.agent_key}
                  </code>
                </Td>
                <Td className="max-w-[320px] text-muted text-xs wrap-anywhere">
                  {failure.reason ?? <span className="text-faint">No reason recorded</span>}
                </Td>
                <Td className="whitespace-nowrap text-muted text-xs">
                  {relativeAge(failure.at) ?? formatDateTime(failure.at)}
                </Td>
              </tr>
            ))}
          </tbody>
        </Table>
      )}
    </Panel>
  );
}

// ── Promoted rules ───────────────────────────────────────────────────────────

function PromotedRulesSection({
  rules,
  onOpen
}: {
  rules: PromotedRule[];
  onOpen: (path: string) => void;
}) {
  const active = rules.filter((rule) => rule.active);
  return (
    <Panel className="grid gap-3">
      <SectionHeading
        icon={<ShieldCheck className="h-3.5 w-3.5 text-teal" aria-hidden />}
        title="Promoted rules"
        blurb="Standing permissions: decisions an agent may now make without asking, because somebody approved the same one enough times."
        action={<OpenLink label="Approvals" path="/approvals" onOpen={onOpen} />}
      />
      {rules.length === 0 ? (
        <p className="m-0 text-muted text-xs leading-normal">
          No rules have been promoted in this business, so every decision an agent wants to
          make is still asked for in Approvals.
        </p>
      ) : (
        <>
          <Table>
            <thead>
              <tr>
                <Th>Rule</Th>
                <Th>Authorised by</Th>
                <Th>Applied</Th>
                <Th>Last applied</Th>
              </tr>
            </thead>
            <tbody>
              {rules.map((rule) => (
                <tr key={rule.id}>
                  <Td className="text-xs">
                    <div className="text-text wrap-anywhere">{rule.action}</div>
                    <code className="text-faint text-[10px] wrap-anywhere">{rule.pattern_key}</code>
                    {rule.active ? null : (
                      <div className="mt-0.5 text-muted text-[10px]">
                        Revoked {formatDateTime(rule.revoked_at)}
                        {rule.revoked_by ? ` by ${rule.revoked_by}` : ""}
                      </div>
                    )}
                  </Td>
                  <Td className="text-xs">
                    <div className="text-text">
                      {rule.promoted_by ?? <span className="text-faint">Unknown</span>}
                    </div>
                    <div className="text-faint text-[10px]">
                      {formatDateTime(rule.promoted_at)}
                    </div>
                  </Td>
                  <Td className="whitespace-nowrap text-muted text-xs">
                    {rule.applications_count === 0 ? (
                      <span className="text-faint">Never</span>
                    ) : (
                      rule.applications_count
                    )}
                  </Td>
                  <Td className="whitespace-nowrap text-muted text-xs">
                    {rule.last_applied_at ? (
                      (relativeAge(rule.last_applied_at) ?? formatDateTime(rule.last_applied_at))
                    ) : (
                      <span className="text-faint">Never</span>
                    )}
                  </Td>
                </tr>
              ))}
            </tbody>
          </Table>
          <p className="m-0 text-faint text-[11px] leading-normal">
            {active.length} of {rules.length} still active. A rule that has never applied is
            standing permission nobody has used yet.
          </p>
        </>
      )}
    </Panel>
  );
}
