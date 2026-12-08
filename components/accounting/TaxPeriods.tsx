"use client";

import { CalendarDays, Info, Lock, Unlock } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Pill } from "@/components/ui/Pill";

/**
 * The statuses a period can carry. `open` and `locked` are the only two
 * reachable today; the other three belong to the Tax Prep workflow that does
 * not exist yet. `TaxPeriod.status` is typed as `string` rather than this
 * union so a caller whose API types say `string` can pass rows straight
 * through — anything unrecognised is rendered read-only, which is the safe
 * default.
 */
export type TaxPeriodStatus = "open" | "locked" | "under_review" | "frozen" | "filed";

export type TaxPeriod = {
  id: string;
  /** `YYYY-MM` for the monthly periods the backend creates on demand. */
  period_code: string;
  tax_year: number;
  /** ISO date, e.g. `2026-03-01`. */
  starts_on: string;
  /** ISO date, e.g. `2026-03-31`. */
  ends_on: string;
  /** One of `TaxPeriodStatus`; unknown values render read-only. */
  status: string;
  basis: string;
  jurisdiction?: string | null;
  locked_at?: string | null;
  created_at: string;
};

export type TaxPeriodsProps = {
  /** Newest first, as the API returns them. Rendered in the order given. */
  periods: TaxPeriod[];
  onLock: (periodId: string) => void;
  onUnlock: (periodId: string) => void;
  /** Id of the period whose lock/unlock is in flight, if any. */
  busyPeriodId?: string | null;
  /** Optional workspace name for the eyebrow above the heading. */
  businessLabel?: string;
};

/**
 * Dates arrive as plain `YYYY-MM-DD` strings, which `Date` reads as UTC
 * midnight. Formatting them in the viewer's local zone would slide a period
 * that starts on the 1st back to the last day of the previous month for
 * anyone west of Greenwich, so every date part is formatted in UTC.
 */
const MONTH_LABEL = new Intl.DateTimeFormat("en-US", { month: "long", year: "numeric", timeZone: "UTC" });
const DAY_LABEL = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const FULL_DAY_LABEL = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  year: "numeric",
  timeZone: "UTC"
});
/** Timestamps carry a zone of their own, so these read in local time. */
const STAMP_LABEL = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });

function parsed(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** "March 2026", falling back to the period code if the date is unreadable. */
function periodTitle(period: TaxPeriod) {
  const start = parsed(period.starts_on);
  return start ? MONTH_LABEL.format(start) : period.period_code;
}

/** "Mar 1 – Mar 31, 2026" — the exact bounds, always on screen. */
function periodRange(period: TaxPeriod) {
  const start = parsed(period.starts_on);
  const end = parsed(period.ends_on);
  if (!start || !end) return `${period.starts_on} – ${period.ends_on}`;
  return `${DAY_LABEL.format(start)} – ${FULL_DAY_LABEL.format(end)}`;
}

function stamp(value?: string | null) {
  const date = value ? parsed(value) : null;
  return date ? STAMP_LABEL.format(date) : null;
}

type StatusMeta = { label: string; tone: string; note: string };

const STATUS_META: Record<string, StatusMeta> = {
  open: {
    label: "Open",
    tone: "text-green",
    note: "Accepting postings normally."
  },
  locked: {
    label: "Locked",
    tone: "text-amber",
    note: "Documents dated in here are being held for review instead of posting."
  },
  under_review: {
    label: "Under review",
    tone: "text-violet",
    note: "Tax Prep owns this period. Locking is no longer the control here."
  },
  frozen: {
    label: "Frozen",
    tone: "text-cyan",
    note: "Tax Prep owns this period. It cannot be reopened from this screen."
  },
  filed: {
    label: "Filed",
    tone: "text-teal",
    note: "Tax Prep owns this period. The return for it has been filed."
  }
};

function statusMeta(status: string): StatusMeta {
  return (
    STATUS_META[status] ?? {
      label: status.replace(/_/g, " "),
      tone: "text-muted",
      note: "This period is managed outside this screen."
    }
  );
}

/**
 * Which control this period gets, if any.
 *
 * Only `open` and `locked` are toggleable. The backend refuses lock/unlock on
 * every other status, so offering a button there would be offering an action
 * that is guaranteed to fail.
 */
function toggleFor(status: string): "lock" | "unlock" | null {
  if (status === "open") return "lock";
  if (status === "locked") return "unlock";
  return null;
}

function StatusPill({ status }: { status: string }) {
  const meta = statusMeta(status);
  return (
    <span
      className={`inline-flex items-center gap-1.5 min-h-6 px-2 rounded-full text-xs capitalize bg-white/[0.06] ${meta.tone}`}
    >
      <span className="w-[7px] h-[7px] rounded-full bg-current shadow-[0_0_12px_currentColor]" />
      {meta.label}
    </span>
  );
}

function PeriodRow({
  period,
  busy,
  onLock,
  onUnlock
}: {
  period: TaxPeriod;
  busy: boolean;
  onLock: (periodId: string) => void;
  onUnlock: (periodId: string) => void;
}) {
  const meta = statusMeta(period.status);
  const toggle = toggleFor(period.status);
  const title = periodTitle(period);
  const lockedOn = stamp(period.locked_at);

  return (
    <li className="flex items-start justify-between gap-3 p-3.5 rounded border border-teal/[0.16] bg-[#0d2029] max-[720px]:flex-col">
      <div className="flex items-start gap-2.5 min-w-0">
        <span className="grid place-items-center w-7 h-7 shrink-0 rounded-[6px] bg-[#1a3040] text-teal">
          <CalendarDays size={14} aria-hidden="true" />
        </span>
        <div className="min-w-0">
          <strong className="text-sm">{title}</strong>
          <p className="m-0 mt-0.5 text-muted text-xs">
            {periodRange(period)} · {period.period_code}
          </p>
          <p className="m-0 mt-1 text-faint text-xs leading-normal">
            {meta.note}
            {period.status === "locked" && lockedOn ? ` Locked ${lockedOn}.` : ""}
          </p>
          <div className="flex flex-wrap items-center gap-1.5 mt-2">
            <Pill className="capitalize">{period.basis} basis</Pill>
            {period.jurisdiction ? <Pill>{period.jurisdiction}</Pill> : null}
          </div>
        </div>
      </div>

      <div className="flex items-center gap-2 shrink-0 max-[720px]:w-full max-[720px]:justify-between">
        {busy ? (
          <span aria-live="polite" className="text-muted text-xs">
            {toggle === "unlock" ? "Unlocking…" : "Locking…"}
          </span>
        ) : null}
        <StatusPill status={period.status} />
        {toggle === "lock" ? (
          <Button
            variant="ghost"
            type="button"
            aria-label={`Lock ${title}`}
            aria-busy={busy}
            disabled={busy}
            onClick={() => onLock(period.id)}
          >
            <Lock size={14} aria-hidden="true" /> Lock
          </Button>
        ) : toggle === "unlock" ? (
          <Button
            variant="ghost"
            type="button"
            aria-label={`Unlock ${title}`}
            aria-busy={busy}
            disabled={busy}
            onClick={() => onUnlock(period.id)}
          >
            <Unlock size={14} aria-hidden="true" /> Unlock
          </Button>
        ) : (
          <span className="text-faint text-xs">Tax Prep controls this</span>
        )}
      </div>
    </li>
  );
}

/**
 * Tax periods, and the one control anyone has over them.
 *
 * Presentational: every period comes in through `periods`, and the two
 * buttons only report intent. Nothing here fetches.
 *
 * Two ideas the screen has to carry, because getting them wrong makes locking
 * feel like a trapdoor:
 *
 * * A period is never something you configure. The backend creates the month
 *   containing a document's own date the moment it needs one, so there is no
 *   "new period" action to look for and none is offered.
 * * Locking holds, it does not reject. Posting into a locked period still
 *   works — the document lands in the review queue, and unlocking releases
 *   everything that piled up. That is said up front, before anyone clicks.
 */
export function TaxPeriods({ periods, onLock, onUnlock, busyPeriodId, businessLabel }: TaxPeriodsProps) {
  return (
    <section aria-labelledby="tax-periods-heading" className="grid gap-3.5">
      <header>
        <div className="text-teal text-xs font-bold uppercase tracking-[0.07em]">
          {businessLabel ? `Accounting · ${businessLabel}` : "Accounting"}
        </div>
        <h2 id="tax-periods-heading" className="mb-1">
          Tax Periods
        </h2>
        <p className="m-0 text-muted text-sm leading-normal">
          Periods are created for you from each document’s own date — there is nothing to set up. Locking is the one
          deliberate control, and it is reversible.
        </p>
      </header>

      <Panel>
        <div className="flex gap-2.5 p-3 mb-3.5 rounded border border-teal/[0.16] bg-teal/[0.06]">
          <Info size={15} aria-hidden="true" className="shrink-0 mt-px text-teal" />
          <p className="m-0 text-muted text-xs leading-normal">
            Locking does not block anyone. A document dated inside a locked period still posts to the system —{" "}
            <strong className="text-text font-semibold">it is held for review</strong> rather than rejected. Unlocking
            releases whatever piled up while the period was locked.
          </p>
        </div>

        {periods.length === 0 ? (
          <div className="p-4 rounded border border-dashed border-teal/[0.16] text-center">
            <strong className="text-sm">No tax periods yet</strong>
            <p className="m-0 mt-1 text-muted text-xs leading-normal">
              The first period appears on its own as soon as something is posted. Nothing to create here.
            </p>
          </div>
        ) : (
          // Rendered exactly as given — the API returns newest first, and
          // re-sorting would put the period people are actually working in
          // somewhere unexpected.
          <ul className="grid gap-2 m-0 p-0 list-none">
            {periods.map((period) => (
              <PeriodRow
                key={period.id}
                period={period}
                busy={busyPeriodId === period.id}
                onLock={onLock}
                onUnlock={onUnlock}
              />
            ))}
          </ul>
        )}
      </Panel>
    </section>
  );
}

export default TaxPeriods;
