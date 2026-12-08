"use client";

import { useCallback, useEffect, useId, useState } from "react";
import { Bot, CheckCircle2, ExternalLink, Loader2, RefreshCw, ShieldCheck, User } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ApiProblemError } from "@/lib/api";
import { Button } from "@/components/ui/Button";
import { Field, Textarea } from "@/components/ui/Form";
import { Panel } from "@/components/ui/Panel";
import { Pill } from "@/components/ui/Pill";
import { Table, Td, Th } from "@/components/ui/Table";

/**
 * The Approval Center: every agent request and accounting proposal waiting on
 * a person, in one queue.
 *
 * Amounts arrive as decimal strings and are printed as they arrive — turning
 * one into a float to show it would put rounding error into a figure someone
 * is about to approve.
 */

export type ApprovalKind = "approval_request" | "accounting_proposal";
export type ApprovalStatus = "pending" | "approved" | "rejected" | "expired" | "cancelled" | "all";

export type ApprovalItem = {
  kind: ApprovalKind;
  id: string;
  title: string;
  summary: string;
  risk_level: string;
  status: string;
  requested_by: { type: "user" | "agent"; name: string };
  created_at: string;
  expires_at?: string | null;
  agent_run_id?: string | null;
};

type JournalLine = {
  account_id?: string;
  account_code?: string;
  account_name?: string;
  account?: string;
  description?: string;
  debit?: string;
  credit?: string;
};

export type ApprovalDetail = ApprovalItem & {
  action_key: string;
  resource_type?: string | null;
  resource_id?: string | null;
  can_decide: boolean;
  blocked_reason?: string | null;
  // approval_request
  tool_key?: string | null;
  input?: Record<string, unknown>;
  /** Checked against the records when the agent asked, e.g. the recipient of an email. */
  request_preview?: Record<string, unknown> | null;
  agent_key?: string | null;
  steps?: Array<{ step_number: number; required_role_key?: string | null; required_approvals: number; status: string }>;
  decisions?: Array<{ decision: string; reason?: string | null; decided_at: string; decided_by?: string | null }>;
  execution_result?: Record<string, unknown> | null;
  // accounting_proposal
  rationale?: string;
  preview?: {
    tax_code?: string;
    rate?: string;
    taxable_amount?: string;
    tax_amount?: string;
    journal_lines?: JournalLine[];
    note?: string;
  };
  confidence?: string | null;
  origin?: string | null;
  review_item?: { reason_code?: string | null; detail?: string | null };
  decision_note?: string | null;
  decided_by?: string | null;
  decided_at?: string | null;
};

const TABS: { key: ApprovalStatus; label: string }[] = [
  { key: "pending", label: "Pending" },
  { key: "approved", label: "Approved" },
  { key: "rejected", label: "Rejected" },
  { key: "expired", label: "Expired" },
  { key: "all", label: "All" }
];

const RISK_STYLES: Record<string, string> = {
  low: "border-green/30 bg-green/10 text-green",
  medium: "border-amber/30 bg-amber/10 text-amber",
  high: "border-red/30 bg-red/10 text-red"
};

const KIND_LABELS: Record<ApprovalKind, string> = {
  approval_request: "Agent request",
  accounting_proposal: "Accounting proposal"
};

const PAGE_SIZE = 50;

function isKind(value: string): value is ApprovalKind {
  return value === "approval_request" || value === "accounting_proposal";
}

function messageFor(error: unknown): string {
  if (error instanceof ApiProblemError && error.detail) return error.detail;
  if (error instanceof Error && error.message) return error.message;
  return "Something went wrong.";
}

function formatWhen(value?: string | null) {
  if (!value) return null;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return null;
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit"
  }).format(parsed);
}

/** Groups a decimal string for reading without going through a float. */
function money(value?: string | null) {
  if (value == null || value === "") return null;
  const parts = /^(-?)(\d+)(?:\.(\d+))?$/.exec(value.trim());
  if (!parts) return value;
  const [, sign, whole, fraction = ""] = parts;
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${sign}${grouped}.${fraction.length >= 2 ? fraction : fraction.padEnd(2, "0")}`;
}

function show(value: unknown): string {
  if (value === undefined || value === null) return "—";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

function accountLabel(line: JournalLine) {
  return line.account_name ?? line.account ?? line.account_code ?? (line.account_id ? `${line.account_id.slice(0, 8)}…` : "Unassigned");
}

function RiskPill({ risk }: { risk: string }) {
  return (
    <span className={`inline-flex items-center min-h-6 px-2 rounded-full border text-xs ${RISK_STYLES[risk] ?? "border-line text-muted"}`}>
      {risk} risk
    </span>
  );
}

function Requester({ requestedBy }: { requestedBy: ApprovalItem["requested_by"] }) {
  const Icon = requestedBy.type === "agent" ? Bot : User;
  return (
    <span className="inline-flex items-center gap-1.5 text-muted text-xs">
      <Icon className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      {requestedBy.name}
    </span>
  );
}

function JournalPreview({ preview }: { preview: NonNullable<ApprovalDetail["preview"]> }) {
  const lines = preview.journal_lines ?? [];
  const figures = [
    ["Tax code", preview.tax_code],
    ["Taxable amount", money(preview.taxable_amount)],
    ["Tax", money(preview.tax_amount)]
  ].filter((entry): entry is [string, string] => Boolean(entry[1]));
  if (lines.length === 0 && figures.length === 0) {
    return preview.note ? <p className="m-0 text-[13px] leading-normal">{preview.note}</p> : null;
  }
  return (
    <div className="grid gap-3 p-3 border border-[rgba(117,205,197,0.14)] rounded bg-[rgba(5,9,11,0.45)]">
      <h3 className="m-0 text-muted text-xs font-bold tracking-[0.08em] uppercase">Journal preview</h3>
      {figures.length ? (
        <div className="flex flex-wrap gap-x-8 gap-y-3">
          {figures.map(([label, value]) => (
            <div className="grid gap-0.5" key={label}>
              <span className="text-muted text-xs">{label}</span>
              <strong className="text-[17px] tabular-nums">{value}</strong>
            </div>
          ))}
        </div>
      ) : null}
      {lines.length ? (
        <Table aria-label="Journal lines this would post">
          <thead>
            <tr>
              <Th>Account</Th>
              <Th>Description</Th>
              <Th className="text-right">Debit</Th>
              <Th className="text-right">Credit</Th>
            </tr>
          </thead>
          <tbody>
            {lines.map((line, index) => (
              <tr key={`${line.account_id ?? "line"}-${index}`}>
                <Td className="font-mono text-xs">{accountLabel(line)}</Td>
                <Td>{line.description ?? "—"}</Td>
                <Td className="text-right tabular-nums">{money(line.debit) ?? "—"}</Td>
                <Td className="text-right tabular-nums">{money(line.credit) ?? "—"}</Td>
              </tr>
            ))}
          </tbody>
        </Table>
      ) : null}
    </div>
  );
}

function RequestInput({
  input,
  label = "What the agent will do"
}: {
  input: Record<string, unknown>;
  label?: string;
}) {
  const keys = Object.keys(input);
  if (keys.length === 0) return <p className="m-0 text-muted text-xs">This request carries no input.</p>;
  return (
    <Table aria-label={label} className="text-xs">
      <thead>
        <tr>
          <Th>Field</Th>
          <Th>Value</Th>
        </tr>
      </thead>
      <tbody>
        {keys.map((key) => (
          <tr key={key}>
            <Td className="font-mono">{key}</Td>
            <Td className="font-mono break-all">{show(input[key])}</Td>
          </tr>
        ))}
      </tbody>
    </Table>
  );
}

function DecisionForm({
  detail,
  busy,
  onDecide
}: {
  detail: ApprovalDetail;
  busy: boolean;
  onDecide: (decision: "approved" | "rejected", reason: string) => void;
}) {
  const [reason, setReason] = useState("");
  const [reasonError, setReasonError] = useState<string | null>(null);
  const reasonId = `${useId()}-reason`;

  function reject() {
    if (!reason.trim()) {
      setReasonError("Say why you are rejecting it — the agent and the audit trail both need the reason.");
      return;
    }
    setReasonError(null);
    onDecide("rejected", reason.trim());
  }

  return (
    <div className="grid gap-3">
      <Field label="Reason (required to reject)" htmlFor={reasonId} error={reasonError ?? undefined}>
        <Textarea
          id={reasonId}
          value={reason}
          onChange={(event) => {
            setReason(event.target.value);
            if (reasonError) setReasonError(null);
          }}
          aria-invalid={reasonError ? true : undefined}
          aria-describedby={reasonError ? `${reasonId}-error` : undefined}
          disabled={busy}
          placeholder="What should the next person know about this decision?"
          className="min-h-[64px]"
        />
      </Field>
      <p className="m-0 text-muted text-xs leading-normal">
        {detail.kind === "accounting_proposal"
          ? "Approving applies this fix to the books. Rejecting leaves the document held for someone to resolve by hand."
          : "Approving runs this action now, as you. If it fails, nothing is approved and nothing changes."}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button type="button" variant="primary" disabled={busy} onClick={() => onDecide("approved", reason.trim())}>
          {busy ? <Loader2 size={14} className="animate-spin" aria-hidden /> : <CheckCircle2 size={14} aria-hidden />}
          Approve
        </Button>
        <Button type="button" variant="danger" disabled={busy} onClick={reject}>
          Reject
        </Button>
      </div>
    </div>
  );
}

function DetailPanel({
  detail,
  busy,
  decisionError,
  notice,
  onDecide,
  onOpenRun
}: {
  detail: ApprovalDetail;
  busy: boolean;
  decisionError: string | null;
  notice: string | null;
  onDecide: (decision: "approved" | "rejected", reason: string) => void;
  onOpenRun: (runId: string) => void;
}) {
  const created = formatWhen(detail.created_at);
  const expires = formatWhen(detail.expires_at);
  return (
    <Panel as="article" aria-label={`Approval: ${detail.title}`} className="grid gap-4 content-start">
      <div className="grid gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Pill>{KIND_LABELS[detail.kind]}</Pill>
          <RiskPill risk={detail.risk_level} />
          <Pill className="capitalize">{detail.status}</Pill>
        </div>
        <h2 className="m-0">{detail.title}</h2>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <Requester requestedBy={detail.requested_by} />
          {created ? <span className="text-muted text-xs">Asked {created}</span> : null}
          {expires && detail.status === "pending" ? <span className="text-amber text-xs">Expires {expires}</span> : null}
        </div>
      </div>

      <div className="grid gap-1.5">
        <h3 className="m-0 text-muted text-xs font-bold tracking-[0.08em] uppercase">
          {detail.requested_by.type === "agent" ? "The agent's summary" : "Summary"}
        </h3>
        <p className="m-0 leading-normal">{detail.rationale ?? (detail.summary || "No summary was given.")}</p>
        {detail.review_item?.detail ? (
          <p className="m-0 text-muted text-xs leading-normal">Held because: {detail.review_item.detail}</p>
        ) : null}
      </div>

      {detail.agent_run_id ? (
        <div>
          <Button type="button" variant="ghost" onClick={() => onOpenRun(detail.agent_run_id as string)}>
            <ExternalLink size={14} aria-hidden /> View agent run
          </Button>
        </div>
      ) : null}

      {detail.kind === "accounting_proposal" && detail.preview ? <JournalPreview preview={detail.preview} /> : null}

      {detail.kind === "approval_request" ? (
        <div className="grid gap-2">
          <h3 className="m-0 text-muted text-xs font-bold tracking-[0.08em] uppercase">
            What it will do{detail.tool_key ? <span className="ml-2 font-mono normal-case tracking-normal">{detail.tool_key}</span> : null}
          </h3>
          {detail.request_preview && Object.keys(detail.request_preview).length > 0 ? (
            <>
              <p className="m-0 text-muted text-xs">Checked against your records when the agent asked:</p>
              <RequestInput input={detail.request_preview} label="Checked against your records" />
            </>
          ) : null}
          <RequestInput input={detail.input ?? {}} />
        </div>
      ) : null}

      {detail.steps && detail.steps.length > 0 ? (
        <ol className="grid gap-1 m-0 p-0 list-none text-xs">
          {detail.steps.map((step) => (
            <li key={step.step_number} className="flex flex-wrap gap-2 text-muted">
              <span>Step {step.step_number}</span>
              <span>{step.required_role_key ? `needs ${step.required_role_key}` : "needs the matching permission"}</span>
              <span>· {step.required_approvals} approval{step.required_approvals === 1 ? "" : "s"}</span>
              <span className="text-text">· {step.status}</span>
            </li>
          ))}
        </ol>
      ) : null}

      {detail.decisions && detail.decisions.length > 0 ? (
        <ul className="grid gap-1 m-0 p-0 list-none text-xs">
          {detail.decisions.map((decision, index) => (
            <li key={index} className="text-muted">
              <span className="text-text">{decision.decided_by ?? "Someone"}</span> {decision.decision}
              {decision.reason ? ` — ${decision.reason}` : ""} · {formatWhen(decision.decided_at)}
            </li>
          ))}
        </ul>
      ) : null}

      {detail.decision_note ? (
        <p className="m-0 text-muted text-xs">
          {detail.decided_by ? `${detail.decided_by}: ` : "Note: "}
          <span className="text-text">{detail.decision_note}</span>
        </p>
      ) : null}

      {notice ? (
        <p role="status" className="m-0 p-2.5 rounded border border-green/30 bg-green/10 text-green text-[13px]">
          {notice}
        </p>
      ) : null}
      {decisionError ? (
        <p role="alert" className="m-0 p-2.5 rounded border border-red/[0.38] bg-red/[0.12] text-[#ffe9e8] text-[13px]">
          {decisionError}
        </p>
      ) : null}

      {detail.can_decide ? (
        <DecisionForm key={`${detail.kind}-${detail.id}`} detail={detail} busy={busy} onDecide={onDecide} />
      ) : detail.blocked_reason ? (
        <p className="m-0 text-muted text-[13px] leading-normal">{detail.blocked_reason}</p>
      ) : null}
    </Panel>
  );
}

export function ApprovalCenter({
  businessId,
  businessLabel = "",
  client,
  navigate,
  initialItem
}: {
  businessId: string;
  businessLabel?: string;
  client: AmoebaApiClient;
  navigate: (path: string, businessId: string) => void;
  /** Opened on arrival, from a `/approvals/<kind>/<id>` link. Unknown kinds are ignored. */
  initialItem?: { kind: string; id: string };
}) {
  const [status, setStatus] = useState<ApprovalStatus>("pending");
  const [items, setItems] = useState<ApprovalItem[] | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [selected, setSelected] = useState<{ kind: ApprovalKind; id: string } | null>(null);
  const [detail, setDetail] = useState<ApprovalDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const base = `/v1/businesses/${businessId}/approvals`;

  const loadList = useCallback(
    async (cursor?: string) => {
      const params = new URLSearchParams({ status, limit: String(PAGE_SIZE) });
      if (cursor) params.set("before", cursor);
      const response = await client.get<ApprovalItem[]>(`${base}?${params.toString()}`);
      const next = response.meta?.next_cursor;
      return { data: response.data, next: typeof next === "string" ? next : null };
    },
    [base, client, status]
  );

  const refresh = useCallback(async () => {
    setListError(null);
    try {
      const page = await loadList();
      setItems(page.data);
      setNextCursor(page.next);
    } catch (error) {
      setItems([]);
      setNextCursor(null);
      setListError(messageFor(error));
    }
  }, [loadList]);

  useEffect(() => {
    setItems(null);
    void refresh();
  }, [refresh]);

  const loadDetail = useCallback(
    async (target: { kind: ApprovalKind; id: string }) => {
      setDetailError(null);
      try {
        const response = await client.get<ApprovalDetail>(`${base}/${target.kind}/${target.id}`);
        setDetail(response.data);
      } catch (error) {
        setDetail(null);
        setDetailError(messageFor(error));
      }
    },
    [base, client]
  );

  const initialKind = initialItem && isKind(initialItem.kind) ? initialItem.kind : null;
  const initialId = initialItem?.id ?? null;
  useEffect(() => {
    if (!initialKind || !initialId) return;
    setSelected({ kind: initialKind, id: initialId });
    void loadDetail({ kind: initialKind, id: initialId });
  }, [initialKind, initialId, loadDetail]);

  function select(item: ApprovalItem) {
    setSelected({ kind: item.kind, id: item.id });
    setDetail(null);
    setDecisionError(null);
    setNotice(null);
    void loadDetail({ kind: item.kind, id: item.id });
  }

  async function loadMore() {
    if (!nextCursor) return;
    setLoadingMore(true);
    try {
      const page = await loadList(nextCursor);
      setItems((current) => [...(current ?? []), ...page.data]);
      setNextCursor(page.next);
    } catch (error) {
      setListError(messageFor(error));
    } finally {
      setLoadingMore(false);
    }
  }

  async function decide(decision: "approved" | "rejected", reason: string) {
    if (!selected) return;
    setBusy(true);
    setDecisionError(null);
    setNotice(null);
    try {
      const body: { decision: string; reason?: string } = { decision };
      if (reason) body.reason = reason;
      const response = await client.post<ApprovalDetail>(`${base}/${selected.kind}/${selected.id}/decision`, body);
      setDetail(response.data);
      setNotice(
        decision === "rejected"
          ? "Rejected. Nothing was changed."
          : response.data.status === "approved"
            ? "Approved and carried out."
            : "Your approval is recorded. It still needs another approver."
      );
      void refresh();
    } catch (error) {
      setDecisionError(messageFor(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="flex items-start justify-between gap-4 mb-[18px]">
        <div>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1>Approval Center</h1>
          <p className="text-muted leading-normal">
            Everything an agent or the accounting queue needs a person to decide. Approving carries the action out;
            rejecting records why.
          </p>
        </div>
        <div className="mt-3.5">
          <Button variant="ghost" type="button" onClick={() => void refresh()} aria-label="Refresh approvals">
            <RefreshCw size={14} aria-hidden /> Refresh
          </Button>
        </div>
      </div>

      <div role="tablist" aria-label="Filter by status" className="flex flex-wrap gap-1.5 mb-3.5">
        {TABS.map((tab) => (
          <button
            key={tab.key}
            type="button"
            role="tab"
            aria-selected={status === tab.key}
            onClick={() => {
              setStatus(tab.key);
              setSelected(null);
              setDetail(null);
            }}
            className={`min-h-[32px] px-3 rounded-full border text-xs ${
              status === tab.key ? "border-teal/60 bg-teal/[0.12] text-teal" : "border-line bg-transparent text-muted hover:text-text"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      <div className="grid gap-3.5 items-start grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)] max-[1100px]:grid-cols-1">
        <Panel aria-label="Approval queue" className="grid gap-2 content-start">
          {listError ? (
            <p role="alert" className="m-0 p-2.5 rounded border border-red/[0.38] bg-red/[0.12] text-[#ffe9e8] text-[13px]">
              Could not load approvals: {listError}
            </p>
          ) : null}
          {items === null ? (
            <p className="m-0 text-muted" aria-live="polite">
              Loading approvals…
            </p>
          ) : items.length === 0 && !listError ? (
            <div className="grid place-items-center gap-2 min-h-[160px] text-center text-muted">
              <ShieldCheck size={20} aria-hidden />
              <p className="m-0">{status === "pending" ? "Nothing is waiting on a decision." : `No ${status} approvals.`}</p>
            </div>
          ) : (
            <ul className="grid gap-2 m-0 p-0 list-none">
              {items.map((item) => {
                const active = selected?.id === item.id && selected.kind === item.kind;
                return (
                  <li key={`${item.kind}-${item.id}`}>
                    <button
                      type="button"
                      onClick={() => select(item)}
                      aria-current={active ? "true" : undefined}
                      className={`grid gap-1.5 w-full p-3 text-left rounded border bg-[rgba(16,27,32,0.72)] ${
                        active ? "border-teal/60" : "border-line hover:border-teal/30"
                      }`}
                    >
                      <span className="flex flex-wrap items-center justify-between gap-2">
                        <strong className="text-text">{item.title}</strong>
                        <RiskPill risk={item.risk_level} />
                      </span>
                      {item.summary ? <span className="text-muted text-[13px] leading-normal line-clamp-2">{item.summary}</span> : null}
                      <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
                        <Requester requestedBy={item.requested_by} />
                        <span className="text-muted text-xs">{KIND_LABELS[item.kind]}</span>
                        <span className="text-muted text-xs">{formatWhen(item.created_at)}</span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
          {nextCursor ? (
            <Button type="button" variant="ghost" onClick={() => void loadMore()} disabled={loadingMore}>
              {loadingMore ? "Loading…" : "Load more"}
            </Button>
          ) : null}
        </Panel>

        {detailError ? (
          <Panel>
            <p role="alert" className="m-0 text-[13px] text-[#ffe9e8]">
              Could not load this approval: {detailError}
            </p>
          </Panel>
        ) : detail ? (
          <DetailPanel
            detail={detail}
            busy={busy}
            decisionError={decisionError}
            notice={notice}
            onDecide={(decision, reason) => void decide(decision, reason)}
            onOpenRun={(runId) => navigate(`/agents/runs/${runId}`, businessId)}
          />
        ) : selected ? (
          <Panel className="grid min-h-[220px] place-items-center text-muted" aria-live="polite">
            Loading…
          </Panel>
        ) : (
          <Panel className="grid min-h-[220px] place-items-center text-muted">Select an item to see what it would do.</Panel>
        )}
      </div>
    </>
  );
}

export default ApprovalCenter;
