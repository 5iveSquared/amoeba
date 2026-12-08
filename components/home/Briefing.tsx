"use client";

import { useCallback, useEffect, useState, type ReactNode } from "react";
import {
  Activity,
  AlertTriangle,
  Bot,
  ChevronRight,
  CircleDollarSign,
  Clock,
  FileText,
  Inbox,
  Landmark,
  Loader2,
  Mail,
  Moon,
  Receipt,
  RefreshCw,
  Scale,
  ShieldCheck,
  TrendingDown,
  TrendingUp,
  Workflow,
  type LucideIcon
} from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { formatMoney } from "@/lib/money";
import {
  describeWindow,
  formatDate,
  formatDateTime,
  getBriefing,
  messageFor,
  type AttentionItem,
  type Briefing as BriefingData,
  type BriefingAmount,
  type BriefingApproval,
  type BriefingClient,
  type BriefingEvent,
  type BriefingFigure,
  type MoneyForBusiness,
  type Severity,
  type SinceLastSeen
} from "@/lib/briefing";

/** Navigate to an app path, carrying the business — AmoebaApp's `navigateToPath`. */
export type Navigate = (path: string, businessId: string) => void;

/**
 * The Captain's Briefing: the home screen, as three questions.
 *
 * It replaced four counters — products, orders, open invoices, pending
 * approvals — which reported inventory and told nobody what to do. So the
 * rules this component follows are about not softening what the server said:
 *
 * * Every line goes somewhere. A line you cannot click is a line that cannot
 *   be resolved, and there are none.
 * * A line this person has no authority over says whose it is instead of
 *   offering a button the API would refuse.
 * * A figure the server could not compute says so. `$0.00` is a claim, and
 *   this screen does not make claims nobody computed.
 * * A first visit has no window, and an empty window says the business was
 *   quiet. Neither is padded out with activity.
 */
export function Briefing({
  businessId,
  businessLabel,
  client,
  navigate
}: {
  businessId: string;
  businessLabel: string;
  client: BriefingClient;
  navigate: Navigate;
}) {
  const [briefing, setBriefing] = useState<BriefingData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    setBriefing(null);
    setError(null);
    getBriefing(client, businessId)
      .then((result) => {
        if (current) setBriefing(result);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId, attempt]);

  const retry = useCallback(() => setAttempt((value) => value + 1), []);
  const go = useCallback(
    (href: string | null) => {
      if (href) navigate(href, businessId);
    },
    [navigate, businessId]
  );

  return (
    <div className="grid gap-3.5">
      <section
        aria-label="Captain's Briefing"
        className="grid grid-cols-[minmax(0,1fr)_470px] gap-3.5 items-start overflow-hidden border border-teal/[0.42] rounded bg-[linear-gradient(90deg,rgba(40,214,192,0.055),transparent_38%),rgba(6,17,20,0.88)] shadow-[0_0_34px_rgba(40,214,192,0.1),0_22px_70px_rgba(0,0,0,0.34)] max-[1180px]:grid-cols-1"
      >
        <div className="relative min-h-[365px] p-[26px_28px] border-r border-teal/[0.12] max-[1180px]:border-r-0 max-[1180px]:border-b">
          <div
            aria-hidden="true"
            className="absolute top-[52px] right-[70px] w-[330px] h-[220px] rounded-[43%_57%_51%_49%] border border-[rgba(40,214,192,0.34)] bg-[linear-gradient(32deg,transparent_0_43%,rgba(40,214,192,0.18)_43%_44%,transparent_44%_100%),linear-gradient(142deg,transparent_0_48%,rgba(110,215,255,0.14)_48%_49%,transparent_49%_100%),rgba(40,214,192,0.035)] max-[900px]:hidden"
          />
          <div className="text-teal text-xs font-bold uppercase tracking-[0.07em]">
            {businessLabel}
          </div>
          <h1 className="m-0 mb-3 text-teal text-[22px] font-extrabold uppercase">
            Captain&apos;s Briefing
          </h1>
          {error ? (
            <BriefingError message={error} onRetry={retry} />
          ) : !briefing ? (
            <p className="m-0 flex items-center gap-2 text-muted" aria-live="polite">
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> Reading your
              workspace…
            </p>
          ) : (
            <NeedsYouList needs={briefing.needs_you} onOpen={go} />
          )}
        </div>
        <div className="p-[18px_20px]">
          <SectionHeading>Waiting on a decision</SectionHeading>
          {error || !briefing ? (
            <p className="m-0 text-muted text-sm">
              {error ? "Not read." : "Reading…"}
            </p>
          ) : (
            <ApprovalList approvals={briefing.needs_you.approvals} onOpen={go} />
          )}
        </div>
      </section>

      <section className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-3.5 items-start max-[1180px]:grid-cols-1">
        <Panel aria-label="Since you last looked">
          <SectionHeading>Since you last looked</SectionHeading>
          {error ? (
            <p className="m-0 text-muted text-sm">Not read.</p>
          ) : !briefing ? (
            <p className="m-0 text-muted text-sm" aria-live="polite">
              Reading…
            </p>
          ) : (
            <SinceList since={briefing.since_last_seen} onOpen={go} />
          )}
        </Panel>
        <Panel aria-label="Where the money stands">
          <SectionHeading>Where the money stands</SectionHeading>
          {error ? (
            <p className="m-0 text-muted text-sm">Not read.</p>
          ) : !briefing ? (
            <p className="m-0 text-muted text-sm" aria-live="polite">
              Reading…
            </p>
          ) : briefing.money.length === 0 ? (
            <p className="m-0 text-muted text-sm">
              No business in this scope, so there are no books to report on.
            </p>
          ) : (
            <div className="grid gap-3.5">
              {briefing.money.map((money) => (
                <MoneyPanel key={money.business_id} money={money} onOpen={go} />
              ))}
            </div>
          )}
        </Panel>
      </section>
    </div>
  );
}

function SectionHeading({ children }: { children: ReactNode }) {
  return (
    <h2 className="flex items-center justify-between gap-3 mt-0 mb-3 text-[#f0f6f5] text-sm font-extrabold uppercase">
      {children}
    </h2>
  );
}

function BriefingError({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className="grid gap-2 justify-items-start">
      <div className="flex items-start gap-2">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-red" aria-hidden />
        <div className="text-sm leading-normal">
          <p className="m-0 font-semibold">We could not read your briefing.</p>
          <p className="m-0 mt-1 text-muted">{message}</p>
        </div>
      </div>
      <Button variant="ghost" type="button" onClick={onRetry}>
        <RefreshCw size={14} aria-hidden /> Retry briefing
      </Button>
    </div>
  );
}

// ── What needs you ──────────────────────────────────────────────────────────

/** Left border and dot colour per severity. Full strings, for the scanner. */
const SEVERITY_BORDER: Record<Severity, string> = {
  critical: "border-l-red",
  high: "border-l-amber",
  medium: "border-l-teal",
  low: "border-l-line"
};

const SEVERITY_TEXT: Record<Severity, string> = {
  critical: "text-red",
  high: "text-amber",
  medium: "text-teal",
  low: "text-faint"
};

/** What each kind of line is about, at a glance. */
const ITEM_ICONS: Record<string, LucideIcon> = {
  approvals: ShieldCheck,
  approvals_others: ShieldCheck,
  invoices_overdue: FileText,
  bills_overdue: Receipt,
  bills_due_soon: Receipt,
  review_items: Inbox,
  bank_lines_unmatched: Scale,
  reconciliations_open: Scale,
  email_pending: Mail,
  gmail_stale: Mail,
  gmail_never_synced: Mail,
  gmail_inactive: Mail,
  job_never_run: Workflow,
  job_overdue: Workflow,
  agents_paused: Bot,
  budget_exceeded: CircleDollarSign
};

function NeedsYouList({
  needs,
  onOpen
}: {
  needs: BriefingData["needs_you"];
  onOpen: (href: string | null) => void;
}) {
  if (needs.items.length === 0) {
    return (
      <div className="grid gap-2 max-w-[560px]">
        <p className="m-0 leading-[1.55]">
          <strong>Nothing is waiting on you.</strong> No approvals, no overdue money, no
          documents held, and nothing broken that would stop work arriving.
        </p>
        <p className="m-0 text-muted text-sm leading-normal">
          Everything below is what Amoeba has been doing instead.
        </p>
      </div>
    );
  }
  return (
    <>
      <p className="m-0 mb-3.5 max-w-[560px] leading-[1.55]">
        <strong>
          {needs.actionable === 0
            ? "Nothing here is yours to decide"
            : `${needs.actionable} ${needs.actionable === 1 ? "thing needs" : "things need"} you`}
        </strong>
        {needs.total > needs.actionable ? (
          <span className="text-muted">
            {" "}
            · {needs.total - needs.actionable} waiting on somebody else
          </span>
        ) : null}
      </p>
      <div className="w-[58px] h-0.5 my-4 bg-teal" aria-hidden />
      <ul className="grid gap-2 max-w-[760px] m-0 p-0 list-none">
        {needs.items.map((item, index) => (
          <li key={`${item.key}-${item.business_id}-${index}`}>
            <AttentionRow item={item} onOpen={onOpen} />
          </li>
        ))}
      </ul>
    </>
  );
}

function AttentionRow({
  item,
  onOpen
}: {
  item: AttentionItem;
  onOpen: (href: string | null) => void;
}) {
  const Icon = ITEM_ICONS[item.key] ?? AlertTriangle;
  return (
    <button
      type="button"
      onClick={() => onOpen(item.href)}
      aria-label={`${item.title} — ${item.business_name}`}
      className={`grid grid-cols-[28px_minmax(0,1fr)_auto] gap-3 items-center w-full p-[11px_12px] text-left border border-[rgba(117,205,197,0.14)] border-l-[3px] rounded bg-[rgba(12,20,24,0.88)] hover:border-teal/40 ${SEVERITY_BORDER[item.severity]}`}
    >
      <Icon size={20} className={SEVERITY_TEXT[item.severity]} aria-hidden />
      <span className="min-w-0">
        <strong className="block wrap-anywhere">{item.title}</strong>
        <span className="block mt-0.5 text-muted text-xs leading-normal">
          {item.detail}
        </span>
        {item.amounts.length > 0 ? (
          <span className="block mt-1 text-sm">
            <Amounts amounts={item.amounts} />
          </span>
        ) : null}
        {item.blocked_reason ? (
          <span className="block mt-1 text-faint text-xs">{item.blocked_reason}</span>
        ) : null}
      </span>
      <span className="grid justify-items-end gap-1 min-w-[112px] text-right">
        <span className="text-muted text-xs">{item.business_name}</span>
        {item.oldest_on || item.oldest_at ? (
          <span className="flex items-center gap-1 text-faint text-xs">
            <Clock size={12} aria-hidden /> oldest{" "}
            {item.oldest_on ? formatDate(item.oldest_on) : formatDateTime(item.oldest_at)}
          </span>
        ) : null}
        <ChevronRight size={16} className="text-muted" aria-hidden />
      </span>
    </button>
  );
}

const RISK_TEXT: Record<string, string> = {
  high: "text-red",
  medium: "text-amber",
  low: "text-green"
};

/**
 * The workspace status pill, for an approval's risk level.
 *
 * Same markup as `Status` in `AmoebaApp.tsx`, rather than an import of it:
 * that module imports this one, and a shared pill is not worth a cycle. The
 * tone mapping is explicit here because a risk level is a closed set, not a
 * string to be guessed at.
 */
function RiskPill({ risk }: { risk: string }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 min-h-6 px-2 rounded-full text-xs bg-white/[0.06] before:content-[''] before:w-[7px] before:h-[7px] before:rounded-full before:bg-current before:shadow-[0_0_12px_currentColor] ${
        RISK_TEXT[risk] ?? "text-teal"
      }`}
    >
      {risk}
    </span>
  );
}

/** Each currency on its own, because Amoeba does not convert between them. */
function Amounts({ amounts }: { amounts: BriefingAmount[] }) {
  if (amounts.length === 0) return <span className="text-faint">—</span>;
  return (
    <>
      {amounts.map((entry, index) => (
        <span key={entry.currency}>
          {index > 0 ? <span className="text-faint"> · </span> : null}
          <strong>{formatMoney(entry.amount, entry.currency)}</strong>
        </span>
      ))}
    </>
  );
}

/** A figure, or the reason the server had none to give. */
function Figure({ figure }: { figure: BriefingFigure }) {
  if (!figure.available) {
    return (
      <span className="text-faint text-xs leading-normal">
        {figure.unavailable_reason ?? "Not computed."}
      </span>
    );
  }
  if (figure.amounts.length === 0) {
    return <span className="text-faint">Nothing outstanding</span>;
  }
  return <Amounts amounts={figure.amounts} />;
}

function ApprovalList({
  approvals,
  onOpen
}: {
  approvals: BriefingApproval[];
  onOpen: (href: string | null) => void;
}) {
  if (approvals.length === 0) {
    return (
      <p className="m-0 text-muted leading-normal">
        Nothing is waiting for a decision in this scope.
      </p>
    );
  }
  return (
    <ul className="grid gap-[9px] m-0 p-0 list-none">
      {approvals.map((approval) => (
        <li key={`${approval.kind}-${approval.id}`}>
          <button
            type="button"
            onClick={() => onOpen(approval.href)}
            aria-label={`Open ${approval.title} in ${approval.business_name}`}
            className={`grid grid-cols-[28px_minmax(0,1fr)_auto] gap-3 items-center w-full p-[12px_12px_12px_14px] text-left border border-[rgba(117,205,197,0.14)] border-l-[3px] rounded bg-[rgba(12,20,24,0.88)] hover:border-teal/40 ${
              approval.can_decide ? "border-l-teal" : "border-l-line"
            }`}
          >
            <ShieldCheck
              size={20}
              className={approval.can_decide ? "text-teal" : "text-faint"}
              aria-hidden
            />
            <span className="min-w-0">
              <strong className="block wrap-anywhere">{approval.title}</strong>
              {approval.summary ? (
                <span className="block mt-0.5 text-muted text-xs leading-normal">
                  {approval.summary}
                </span>
              ) : null}
              <span className="block mt-1 text-faint text-xs">
                {approval.can_decide
                  ? `Yours to decide · ${approval.business_name}`
                  : approval.blocked_reason}
              </span>
            </span>
            <span className="grid justify-items-end gap-1.5 min-w-[96px] text-right">
              <RiskPill risk={approval.risk_level} />
              <span className="text-muted text-xs">{formatDate(approval.created_at)}</span>
              {approval.expires_at ? (
                <span className="text-faint text-xs">
                  expires {formatDate(approval.expires_at)}
                </span>
              ) : null}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

// ── Since you last looked ───────────────────────────────────────────────────

const EVENT_ICONS: Record<string, LucideIcon> = {
  agent_runs: Bot,
  proposals_drafted: ShieldCheck,
  matches_proposed: Scale,
  bills_drafted: Receipt,
  email_classified: Mail,
  documents_posted: FileText,
  payments_recorded: CircleDollarSign,
  approvals_decided: ShieldCheck
};

function SinceList({
  since,
  onOpen
}: {
  since: SinceLastSeen;
  onOpen: (href: string | null) => void;
}) {
  const windowLabel = describeWindow(since);
  if (since.first_visit) {
    return (
      <div className="grid gap-2">
        <p className="m-0 leading-normal">
          <strong>This is the first briefing you have read.</strong>
        </p>
        <p className="m-0 text-muted text-sm leading-normal">
          There is no earlier visit to compare against, so there is nothing to report as
          new. From now on this is where Amoeba says what it did while you were away.
        </p>
      </div>
    );
  }
  if (since.quiet) {
    return (
      <div className="grid gap-2">
        <p className="m-0 flex items-center gap-2 leading-normal">
          <Moon size={18} className="text-muted" aria-hidden />
          <strong>The business was quiet.</strong>
        </p>
        <p className="m-0 text-muted text-sm leading-normal">
          Nothing was run, drafted, classified, posted, paid or decided in {windowLabel}.
        </p>
      </div>
    );
  }
  return (
    <>
      <p className="m-0 mb-2.5 text-muted text-sm">
        What happened in {windowLabel}, since {formatDateTime(since.window_start)}.
      </p>
      <ul className="grid gap-0.5 m-0 p-0 list-none">
        {since.events.map((event, index) => (
          <li key={`${event.key}-${event.business_id}-${index}`}>
            <EventRow event={event} onOpen={onOpen} />
          </li>
        ))}
      </ul>
    </>
  );
}

function EventRow({
  event,
  onOpen
}: {
  event: BriefingEvent;
  onOpen: (href: string | null) => void;
}) {
  const Icon = EVENT_ICONS[event.key] ?? Activity;
  return (
    <button
      type="button"
      onClick={() => onOpen(event.href)}
      aria-label={`${event.title} — ${event.business_name}`}
      className="grid grid-cols-[22px_minmax(0,1fr)_auto] gap-3 items-start w-full py-2.5 pl-3 pr-1 text-left border-0 border-l border-teal/[0.22] bg-transparent hover:bg-white/[0.03]"
    >
      <Icon size={16} className="mt-0.5 text-muted" aria-hidden />
      <span className="min-w-0">
        <strong className="block wrap-anywhere">{event.title}</strong>
        <span className="block text-muted text-xs leading-normal">{event.detail}</span>
        {event.amounts.length > 0 ? (
          <span className="block mt-1 text-sm">
            <Amounts amounts={event.amounts} />
          </span>
        ) : null}
      </span>
      <span className="grid justify-items-end gap-1 text-right">
        <span className="text-muted text-xs">{event.business_name}</span>
        {event.at ? (
          <span className="text-faint text-xs">{formatDateTime(event.at)}</span>
        ) : null}
      </span>
    </button>
  );
}

// ── Where the money stands ──────────────────────────────────────────────────

function MoneyPanel({
  money,
  onOpen
}: {
  money: MoneyForBusiness;
  onOpen: (href: string | null) => void;
}) {
  return (
    <article
      aria-label={`Money · ${money.business_name}`}
      className="grid gap-2.5 p-3.5 rounded border border-teal/[0.2] bg-[#0d2029]"
    >
      <h3 className="m-0 flex items-center gap-2 text-sm">
        <Landmark size={16} className="text-teal" aria-hidden />
        {money.business_name}
      </h3>
      <div className="grid grid-cols-4 gap-3.5 max-[900px]:grid-cols-2">
        <MoneyStat label="Cash in the bank" figure={money.cash} />
        <MoneyStat label="Owed to you" figure={money.receivable_outstanding} />
        <MoneyStat label="Of that, overdue" figure={money.receivable_overdue} tone="amber" />
        <MoneyStat label="You owe" figure={money.payable_outstanding} />
      </div>
      {money.cash_accounts.length > 0 ? (
        <ul className="grid gap-1 m-0 p-0 list-none">
          {money.cash_accounts.map((account) => (
            <li
              key={account.bank_account_id}
              className="flex flex-wrap items-baseline justify-between gap-2 text-xs"
            >
              <button
                type="button"
                onClick={() => onOpen("/bank-accounts")}
                aria-label={`Open bank accounts for ${account.account_name}`}
                className="border-0 p-0 text-left text-muted bg-transparent hover:text-text"
              >
                {account.account_name}
                {account.bank_name ? (
                  <span className="text-faint"> · {account.bank_name}</span>
                ) : null}
              </button>
              <span className="flex items-center gap-2">
                {account.ledger_balance === null ? (
                  <span className="text-faint">
                    Not read in {account.currency} on this screen
                  </span>
                ) : (
                  <strong>{formatMoney(account.ledger_balance, account.currency)}</strong>
                )}
                <span className={account.ties ? "text-green" : "text-faint"}>
                  {account.has_statement_data
                    ? account.ties
                      ? "ties to the statement"
                      : "does not tie"
                    : "no statement imported"}
                </span>
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {money.months.map((month) => (
        <MonthRow
          key={month.currency}
          currency={month.currency}
          thisMonth={month.this_month}
          lastMonth={month.last_month}
          onOpen={onOpen}
        />
      ))}
    </article>
  );
}

function MoneyStat({
  label,
  figure,
  tone
}: {
  label: string;
  figure: BriefingFigure;
  tone?: "amber";
}) {
  return (
    <div className="grid gap-1">
      <span className="text-muted text-xs">{label}</span>
      <span className={`text-sm ${tone === "amber" ? "text-amber" : ""}`}>
        <Figure figure={figure} />
      </span>
    </div>
  );
}

function MonthRow({
  currency,
  thisMonth,
  lastMonth,
  onOpen
}: {
  currency: string;
  thisMonth: MoneyForBusiness["months"][number]["this_month"];
  lastMonth: MoneyForBusiness["months"][number]["last_month"];
  onOpen: (href: string | null) => void;
}) {
  const nothingPosted = thisMonth.posted_lines === 0 && lastMonth.posted_lines === 0;
  return (
    <button
      type="button"
      onClick={() => onOpen("/accounting")}
      aria-label={`Open the books for ${currency}`}
      className="grid gap-1.5 w-full p-2.5 text-left rounded border border-teal/[0.12] bg-transparent hover:border-teal/40"
    >
      <span className="flex items-center justify-between gap-2 text-muted text-xs">
        <span>This month against last · {currency}</span>
        <span className="text-faint">
          {formatDate(thisMonth.date_from)} – {formatDate(thisMonth.date_to)}
        </span>
      </span>
      {nothingPosted ? (
        <span className="text-faint text-xs leading-normal">
          Nothing has been posted in {currency} in either month, so there is nothing to
          compare.
        </span>
      ) : (
        <span className="grid grid-cols-3 gap-3 text-sm max-[900px]:grid-cols-1">
          <span className="grid gap-0.5">
            <span className="text-muted text-xs">Income</span>
            <strong>{formatMoney(thisMonth.income, currency)}</strong>
            <span className="text-faint text-xs">
              was {formatMoney(lastMonth.income, currency)}
            </span>
          </span>
          <span className="grid gap-0.5">
            <span className="text-muted text-xs">Expenses</span>
            <strong>{formatMoney(thisMonth.expenses, currency)}</strong>
            <span className="text-faint text-xs">
              was {formatMoney(lastMonth.expenses, currency)}
            </span>
          </span>
          <span className="grid gap-0.5">
            <span className="text-muted text-xs">Net</span>
            <strong className="flex items-center gap-1.5">
              {thisMonth.net_profit.trim().startsWith("-") ? (
                <TrendingDown size={15} className="text-red" aria-hidden />
              ) : (
                <TrendingUp size={15} className="text-green" aria-hidden />
              )}
              {formatMoney(thisMonth.net_profit, currency)}
            </strong>
            <span className="text-faint text-xs">
              was {formatMoney(lastMonth.net_profit, currency)}
            </span>
          </span>
        </span>
      )}
    </button>
  );
}
