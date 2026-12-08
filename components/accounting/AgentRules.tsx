"use client";

import { Bot, Info, ShieldCheck, ShieldOff, Sparkles } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Pill } from "@/components/ui/Pill";

/** A pattern the agent has asked about, having seen it approved repeatedly. */
export type AgentRuleCandidate = {
  /** `reason_code:source_type:discriminator`. Never shown as the label. */
  pattern_key: string;
  /** How many times a person approved this exact pattern by hand. */
  approvals: number;
  action: string;
  parameters?: Record<string, unknown> | null;
  /** One of the rationales the user already approved, verbatim. */
  example_rationale?: string | null;
};

/** A standing authorisation a person granted for one narrow pattern. */
export type AgentRule = {
  id: string;
  pattern_key: string;
  reason_code: string;
  action: string;
  parameters?: Record<string, unknown> | null;
  approvals_observed: number;
  promoted_at: string;
  active: boolean;
  revoked_at?: string | null;
  /** Times the rule has acted without asking. The trust number. */
  applications_count: number;
  last_applied_at?: string | null;
  created_at: string;
};

export type AgentRulesProps = {
  /** Patterns the agent is asking about. Empty is the normal state. */
  candidates: AgentRuleCandidate[];
  /** Granted rules, active and revoked. Rendered in the order given. */
  rules: AgentRule[];
  onPromote: (patternKey: string) => void;
  onRevoke: (ruleId: string) => void;
  /** The `pattern_key` being promoted or the rule `id` being revoked. */
  busyKey?: string | null;
};

const STAMP = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });

function stamp(value?: string | null) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : STAMP.format(date);
}

function humanize(token: string) {
  const spaced = token.replace(/_/g, " ").trim();
  return spaced ? `${spaced.charAt(0).toUpperCase()}${spaced.slice(1)}` : "";
}

const REASON_LABELS: Record<string, string> = {
  no_tax_code: "Missing tax code",
  period_locked: "Posted into a locked period",
  no_effective_rate: "No tax rate in effect",
  ambiguous_rate: "More than one tax rate applies",
  tax_inclusive_unsupported: "Tax-inclusive amount not supported",
  no_tax_account: "No tax account configured",
  unbalanced: "Journal does not balance"
};

const SOURCE_LABELS: Record<string, string> = {
  vendor_bill: "vendor bills",
  customer_invoice: "customer invoices",
  invoice: "customer invoices",
  sales_order: "sales orders",
  order: "orders",
  journal_entry: "journal entries",
  payment: "payments"
};

/** What the narrowing segment of a pattern key actually narrows to. */
const SCOPE_LABELS: Record<string, string> = {
  vendor_bill: "one specific vendor",
  customer_invoice: "one specific customer",
  invoice: "one specific customer",
  sales_order: "one specific customer",
  order: "one specific customer"
};

const ACTION_LABELS: Record<string, string> = {
  assign_tax_code: "Apply the tax code this party is normally coded with",
  unlock_period: "Unlock the period, then post the document"
};

function actionLabel(action: string) {
  return ACTION_LABELS[action] ?? humanize(action);
}

/**
 * Turn `no_tax_code:vendor_bill:3f2a…` into
 * "Missing tax code · vendor bills · one specific vendor".
 *
 * The raw key is a support detail, not a label — nobody granting a standing
 * authorisation should have to decode a hash to know what they are granting.
 * The third segment is the whole point of the design (a rule promoted for one
 * vendor must not quietly start answering for all of them), so the scope is
 * always spelled out: either the narrowing is named, or the absence of it is.
 */
export function describePattern(patternKey: string): string {
  const segments = patternKey.split(":");
  const reason = segments[0] ?? "";
  const source = segments[1] ?? "";
  const discriminator = segments.slice(2).join(":");
  const sourceLabel = source ? (SOURCE_LABELS[source] ?? humanize(source).toLowerCase()) : "";
  const parts: string[] = [];

  if (reason) parts.push(REASON_LABELS[reason] ?? humanize(reason));

  if (sourceLabel) {
    // "any" means the pattern was never narrowed, so say so in the same
    // breath as the document type rather than adding a vague third clause.
    if (discriminator === "any" || discriminator === "") parts.push(`all ${sourceLabel}`);
    else {
      parts.push(sourceLabel);
      parts.push(SCOPE_LABELS[source] ?? "one specific record");
    }
  }

  return parts.length > 0 ? parts.join(" · ") : patternKey;
}

/** The raw key, kept reachable for support without competing with the label. */
function PatternKey({ patternKey }: { patternKey: string }) {
  return (
    <p className="m-0 mt-2 text-faint text-[11px] wrap-anywhere">
      Pattern <code className="text-muted">{patternKey}</code>
    </p>
  );
}

function Metric({ label, value, accent }: { label: string; value: string; accent?: boolean }) {
  return (
    <div>
      <div className="text-faint text-[10px] uppercase tracking-[0.06em]">{label}</div>
      <div className={`mt-0.5 text-xs font-semibold ${accent ? "text-teal" : "text-text"}`}>{value}</div>
    </div>
  );
}

function times(count: number) {
  return count === 1 ? "1 time" : `${count} times`;
}

function CandidateCard({
  candidate,
  busy,
  onPromote
}: {
  candidate: AgentRuleCandidate;
  busy: boolean;
  onPromote: (patternKey: string) => void;
}) {
  const label = describePattern(candidate.pattern_key);

  return (
    <li className="p-3.5 rounded border border-teal/[0.2] border-l-[3px] border-l-[#9b7cff] bg-[#0d2029]">
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-2.5 min-w-0">
          <span className="grid place-items-center w-7 h-7 shrink-0 rounded-[6px] border border-[#9b7cff]/[0.25] bg-[#9b7cff]/[0.12] text-[#9b7cff]">
            <Bot size={14} aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <strong className="text-sm">{label}</strong>
            <p className="m-0 mt-1 text-muted text-xs leading-normal">
              You’ve approved this {times(candidate.approvals)}. Want me to handle it from now on?
            </p>
          </div>
        </div>
        <Pill className="shrink-0 text-[#9b7cff]">Asking</Pill>
      </div>

      <div className="grid grid-cols-2 gap-3.5 mt-2.5 pt-2.5 border-t border-teal/[0.07]">
        <Metric label="Approvals so far" value={times(candidate.approvals)} accent />
        <Metric label="It would" value={actionLabel(candidate.action)} />
      </div>

      {candidate.example_rationale ? (
        <p className="m-0 mt-2.5 p-2.5 rounded border border-teal/[0.12] bg-[#071013] text-muted text-xs leading-normal">
          <span className="text-faint">Last time it said: </span>
          {candidate.example_rationale}
        </p>
      ) : null}

      <PatternKey patternKey={candidate.pattern_key} />

      <div className="flex flex-wrap items-center gap-2 mt-3">
        <Button
          type="button"
          aria-label={`Yes, handle this automatically: ${label}`}
          aria-busy={busy}
          disabled={busy}
          onClick={() => onPromote(candidate.pattern_key)}
        >
          <Sparkles size={14} aria-hidden="true" /> Yes, handle this automatically
        </Button>
        {busy ? (
          <span aria-live="polite" className="text-muted text-xs">
            Promoting…
          </span>
        ) : (
          <span className="text-faint text-xs">
            Or leave it — the agent keeps asking you each time until you say yes.
          </span>
        )}
      </div>
    </li>
  );
}

function RuleCard({
  rule,
  busy,
  onRevoke
}: {
  rule: AgentRule;
  busy: boolean;
  onRevoke: (ruleId: string) => void;
}) {
  const label = describePattern(rule.pattern_key);
  const promoted = stamp(rule.promoted_at);
  const revoked = stamp(rule.revoked_at);
  const lastApplied = stamp(rule.last_applied_at);

  return (
    <li
      className={`p-3.5 rounded border bg-[#0d2029] border-l-[3px] ${
        rule.active ? "border-teal/[0.2] border-l-teal" : "border-line border-l-[#91a6a8] opacity-70"
      }`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-2.5 min-w-0">
          <span
            className={`grid place-items-center w-7 h-7 shrink-0 rounded-[6px] bg-[#1a3040] ${
              rule.active ? "text-teal" : "text-muted"
            }`}
          >
            {rule.active ? <ShieldCheck size={14} aria-hidden="true" /> : <ShieldOff size={14} aria-hidden="true" />}
          </span>
          <div className="min-w-0">
            <strong className="text-sm">{label}</strong>
            <p className="m-0 mt-1 text-muted text-xs leading-normal">{actionLabel(rule.action)}</p>
          </div>
        </div>
        <span
          className={`inline-flex items-center gap-1.5 shrink-0 min-h-6 px-2 rounded-full text-xs bg-white/[0.06] ${
            rule.active ? "text-green" : "text-muted"
          }`}
        >
          <span className="w-[7px] h-[7px] rounded-full bg-current shadow-[0_0_12px_currentColor]" />
          {rule.active ? "Active" : "Revoked"}
        </span>
      </div>

      <div className="grid grid-cols-4 gap-3.5 mt-2.5 pt-2.5 border-t border-teal/[0.07] max-[720px]:grid-cols-2">
        <Metric
          label={rule.active ? "Handled on its own" : "Handled before revoke"}
          value={times(rule.applications_count)}
          accent={rule.active}
        />
        <Metric label="You approved it" value={times(rule.approvals_observed)} />
        <Metric label="Granted" value={promoted ?? "—"} />
        <Metric
          label={rule.active ? "Last used" : "Revoked on"}
          value={rule.active ? lastApplied ?? "Not yet" : revoked ?? "—"}
        />
      </div>

      <PatternKey patternKey={rule.pattern_key} />

      {rule.active ? (
        <div className="flex flex-wrap items-center gap-2 mt-3">
          {/* Revoke is a plain button, on the card, always. Withdrawing a
              delegation is the safety valve for the whole feature — hiding it
              behind a menu or dressing it in red would make the user hesitate
              over the one action they should never hesitate over. */}
          <Button
            variant="ghost"
            type="button"
            aria-label={`Revoke: ${label}`}
            aria-busy={busy}
            disabled={busy}
            onClick={() => onRevoke(rule.id)}
          >
            <ShieldOff size={14} aria-hidden="true" /> Revoke
          </Button>
          {busy ? (
            <span aria-live="polite" className="text-muted text-xs">
              Revoking…
            </span>
          ) : (
            <span className="text-faint text-xs">
              Takes effect immediately. The agent goes back to asking you about this pattern.
            </span>
          )}
        </div>
      ) : (
        <p className="m-0 mt-3 text-faint text-xs leading-normal">
          No longer acting. Kept here as history — what it did while active stays in the audit log.
        </p>
      )}
    </li>
  );
}

/**
 * Where the accounting agent earns — and can lose — its autonomy.
 *
 * Presentational: `candidates` and `rules` come in as props, and the two
 * buttons only report intent.
 *
 * The screen exists to make one relationship legible. The agent cannot grant
 * itself anything; it can only ask, after a person has approved the same
 * narrow pattern enough times to be evidence. So candidates are phrased as
 * questions, the approval count is shown as the evidence behind the question,
 * and revoke sits in the open on every active rule.
 */
export function AgentRules({ candidates, rules, onPromote, onRevoke, busyKey }: AgentRulesProps) {
  const activeCount = rules.filter((rule) => rule.active).length;

  return (
    <section aria-labelledby="agent-rules-heading" className="grid gap-3.5">
      <header>
        <div className="text-[#9b7cff] text-xs font-bold uppercase tracking-[0.07em]">Accounting Agent</div>
        <h2 id="agent-rules-heading" className="mb-1">
          Standing Rules
        </h2>
        <p className="m-0 text-muted text-sm leading-normal">
          The agent never gives itself permission. It proposes a fix, you approve it, and once you’ve approved the same
          narrow pattern enough times it asks whether to keep doing that one thing on its own. You can take that back
          whenever you like.
        </p>
      </header>

      <Panel aria-labelledby="agent-rules-candidates-heading">
        <h3 id="agent-rules-candidates-heading" className="mb-1">
          Asking for permission
        </h3>
        <p className="m-0 mb-3 text-muted text-xs leading-normal">
          Patterns the agent has noticed you approving over and over. Nothing here is in effect.
        </p>

        {candidates.length === 0 ? (
          <div className="p-4 rounded border border-dashed border-teal/[0.16] text-center">
            <strong className="text-sm">Nothing to decide right now</strong>
            <p className="m-0 mt-1 text-muted text-xs leading-normal">
              The agent only asks once it has seen you approve the same narrow pattern several times. Until then it
              brings every fix to you individually.
            </p>
          </div>
        ) : (
          <ul className="grid gap-2 m-0 p-0 list-none">
            {candidates.map((candidate) => (
              <CandidateCard
                key={candidate.pattern_key}
                candidate={candidate}
                busy={busyKey === candidate.pattern_key}
                onPromote={onPromote}
              />
            ))}
          </ul>
        )}
      </Panel>

      <Panel aria-labelledby="agent-rules-granted-heading">
        <h3 id="agent-rules-granted-heading" className="mb-1">
          What you’ve delegated
        </h3>
        <p className="m-0 mb-3 text-muted text-xs leading-normal">
          {activeCount === 0
            ? "Nothing is delegated. Every fix still comes to you."
            : `${activeCount === 1 ? "One pattern is" : `${activeCount} patterns are`} being handled without asking. Revoke any of them at any time.`}
        </p>

        {rules.length === 0 ? (
          <div className="p-4 rounded border border-dashed border-teal/[0.16] text-center">
            <strong className="text-sm">No rules granted yet</strong>
            <p className="m-0 mt-1 text-muted text-xs leading-normal">
              Rules appear here after you promote one. Revoked rules stay listed as history.
            </p>
          </div>
        ) : (
          <ul className="grid gap-2 m-0 p-0 list-none">
            {rules.map((rule) => (
              <RuleCard key={rule.id} rule={rule} busy={busyKey === rule.id} onRevoke={onRevoke} />
            ))}
          </ul>
        )}

        <div className="flex gap-2.5 p-3 mt-3.5 rounded border border-teal/[0.16] bg-teal/[0.06]">
          <Info size={15} aria-hidden="true" className="shrink-0 mt-px text-teal" />
          <p className="m-0 text-muted text-xs leading-normal">
            A rule only ever answers the exact pattern it was granted for. Promoting one for a single vendor does not
            let the agent decide for any other vendor.
          </p>
        </div>
      </Panel>
    </section>
  );
}

export default AgentRules;
