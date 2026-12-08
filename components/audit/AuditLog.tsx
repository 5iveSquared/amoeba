"use client";

import { type FormEvent, Fragment, useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Download, Loader2, RefreshCw, ShieldAlert, X } from "lucide-react";
import { ApiProblemError } from "@/lib/api";
import {
  exportAuditEvents,
  listAuditEvents,
  type AuditClient,
  type AuditEvent,
  type AuditFilters
} from "@/lib/audit";
import { Button } from "@/components/ui/Button";
import { Field, Input, Select } from "@/components/ui/Form";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";

const PAGE_SIZE = 50;

const RISK_STYLES: Record<string, string> = {
  low: "border-green/30 bg-green/10 text-green",
  medium: "border-amber/30 bg-amber/10 text-amber",
  high: "border-red/30 bg-red/10 text-red",
  critical: "border-red/50 bg-red/20 text-red"
};

type Draft = {
  actor_type: string;
  action: string;
  resource_type: string;
  risk: string;
  from: string;
  to: string;
};

const EMPTY_DRAFT: Draft = { actor_type: "", action: "", resource_type: "", risk: "", from: "", to: "" };

function messageFor(error: unknown): string {
  if (error instanceof ApiProblemError && error.detail) return error.detail;
  if (error instanceof Error && error.message) return error.message;
  return "Something went wrong.";
}

function statusOf(error: unknown): number | undefined {
  if (error && typeof error === "object" && "status" in error) {
    const status = (error as { status?: unknown }).status;
    if (typeof status === "number") return status;
  }
  return undefined;
}

/** A calendar day in the viewer's timezone, as the instant it starts. */
function startOfDay(day: string, offsetDays = 0): string | undefined {
  if (!day) return undefined;
  const date = new Date(`${day}T00:00:00`);
  if (Number.isNaN(date.getTime())) return undefined;
  date.setDate(date.getDate() + offsetDays);
  return date.toISOString();
}

function toFilters(draft: Draft, actor: { id: string; name: string } | null): AuditFilters {
  return {
    actor: actor?.id,
    actor_type: (draft.actor_type || undefined) as AuditFilters["actor_type"],
    action: draft.action || undefined,
    resource_type: draft.resource_type || undefined,
    risk: (draft.risk || undefined) as AuditFilters["risk"],
    from: startOfDay(draft.from),
    // The picker names a day; "to" on the server is exclusive, so send the
    // start of the following day to include all of the one chosen.
    to: startOfDay(draft.to, 1)
  };
}

function formatWhen(value: string) {
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit"
  }).format(new Date(value));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function show(value: unknown): string {
  if (value === undefined) return "—";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

/**
 * Before and after, field by field. Changed fields are marked; unchanged ones
 * stay visible so the change can be read in context.
 */
function StateDiff({ before, after }: { before: unknown; after: unknown }) {
  if (before == null && after == null) {
    return <p className="m-0 text-muted text-xs">This event recorded no before or after state.</p>;
  }
  if ((before == null || isRecord(before)) && (after == null || isRecord(after))) {
    const b = (before ?? {}) as Record<string, unknown>;
    const a = (after ?? {}) as Record<string, unknown>;
    const keys = Array.from(new Set([...Object.keys(b), ...Object.keys(a)])).sort();
    return (
      <Table className="text-xs">
        <thead>
          <tr>
            <Th>Field</Th>
            <Th>Before</Th>
            <Th>After</Th>
          </tr>
        </thead>
        <tbody>
          {keys.map((key) => {
            const changed = JSON.stringify(b[key]) !== JSON.stringify(a[key]);
            return (
              <tr key={key} data-changed={changed ? "true" : "false"}>
                <Td className="font-mono">
                  {key}
                  {changed ? <span className="ml-1.5 text-amber">changed</span> : null}
                </Td>
                <Td className={`font-mono break-all ${changed && key in b ? "text-red" : "text-muted"}`}>
                  {key in b ? show(b[key]) : "—"}
                </Td>
                <Td className={`font-mono break-all ${changed && key in a ? "text-green" : "text-muted"}`}>
                  {key in a ? show(a[key]) : "—"}
                </Td>
              </tr>
            );
          })}
        </tbody>
      </Table>
    );
  }
  return (
    <div className="grid grid-cols-2 gap-3 max-[720px]:grid-cols-1">
      {[
        ["Before", before],
        ["After", after]
      ].map(([label, value]) => (
        <div key={label as string}>
          <div className="text-muted text-xs font-semibold mb-1">{label as string}</div>
          <pre className="m-0 overflow-x-auto rounded border border-line bg-[#071013] p-2.5 text-[11px]">
            {value == null ? "—" : JSON.stringify(value, null, 2)}
          </pre>
        </div>
      ))}
    </div>
  );
}

/**
 * The business's audit trail: filterable, paged newest first, with each
 * event's before and after state one click away.
 *
 * Read-only by construction — the trail is append-only in the database and
 * nothing here offers to change it. Export is offered only when the server says
 * the caller holds `audit.export`, and a refusal is still handled in case the
 * grant is revoked while the screen is open.
 */
export function AuditLog({
  businessId,
  businessLabel = "",
  client
}: {
  businessId: string;
  businessLabel?: string;
  client: AuditClient;
}) {
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT);
  const [actor, setActor] = useState<{ id: string; name: string } | null>(null);
  const [applied, setApplied] = useState<AuditFilters>({});
  const [events, setEvents] = useState<AuditEvent[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [canExport, setCanExport] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [exporting, setExporting] = useState(false);
  const [exportMessage, setExportMessage] = useState<{ tone: "error" | "info"; text: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const page = await listAuditEvents(client, businessId, applied, { limit: PAGE_SIZE });
      setEvents(page.events);
      setCursor(page.next_cursor);
      setCanExport(page.can_export);
      setExpanded(new Set());
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoading(false);
    }
  }, [client, businessId, applied]);

  useEffect(() => {
    void load();
  }, [load]);

  async function loadMore() {
    if (!cursor) return;
    setLoadingMore(true);
    setError(null);
    try {
      const page = await listAuditEvents(client, businessId, applied, { before: cursor, limit: PAGE_SIZE });
      setEvents((current) => [...(current ?? []), ...page.events]);
      setCursor(page.next_cursor);
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoadingMore(false);
    }
  }

  function apply(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setApplied(toFilters(draft, actor));
  }

  function clearAll() {
    setDraft(EMPTY_DRAFT);
    setActor(null);
    setApplied({});
  }

  function filterByActor(next: { id: string; name: string } | null) {
    setActor(next);
    setApplied(toFilters(draft, next));
  }

  function toggle(id: string) {
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function exportCsv() {
    setExporting(true);
    setExportMessage(null);
    try {
      const { blob, filename, truncated } = await exportAuditEvents(client, businessId, applied);
      if (typeof URL.createObjectURL === "function") {
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement("a");
        anchor.href = url;
        anchor.download = filename;
        anchor.click();
        URL.revokeObjectURL(url);
      }
      setExportMessage({
        tone: "info",
        text: truncated
          ? "Export downloaded, but it stops at the row cap. Narrow the filters to export the rest."
          : "Export downloaded."
      });
    } catch (caught) {
      if (statusOf(caught) === 403) {
        setCanExport(false);
        setExportMessage({
          tone: "error",
          text: "Exporting the audit log needs the audit.export permission, which your role does not hold."
        });
      } else {
        setExportMessage({ tone: "error", text: `Could not export: ${messageFor(caught)}` });
      }
    } finally {
      setExporting(false);
    }
  }

  const update = (key: keyof Draft) => (event: { target: { value: string } }) =>
    setDraft((current) => ({ ...current, [key]: event.target.value }));

  return (
    <>
      <div className="flex items-start justify-between gap-4 mb-[18px]">
        <div>
          <div className="text-teal text-xs font-bold uppercase">{businessLabel}</div>
          <h1>Audit Logs</h1>
          <p className="text-muted leading-normal">
            Every recorded change in this business, by people and agents, newest first. The trail is append-only.
          </p>
        </div>
        {canExport ? (
          <div className="mt-3.5">
            <Button variant="primary" type="button" onClick={() => void exportCsv()} disabled={exporting}>
              {exporting ? <Loader2 size={14} className="animate-spin" aria-hidden /> : <Download size={14} aria-hidden />}
              Export CSV
            </Button>
          </div>
        ) : null}
      </div>

      {exportMessage ? (
        <Panel as="div" className="mb-3.5">
          <p role={exportMessage.tone === "error" ? "alert" : "status"} className={`m-0 flex items-start gap-2 text-sm ${exportMessage.tone === "error" ? "text-red" : "text-muted"}`}>
            {exportMessage.tone === "error" ? <ShieldAlert size={14} className="mt-0.5 shrink-0" aria-hidden /> : null}
            {exportMessage.text}
          </p>
        </Panel>
      ) : null}

      <Panel className="mb-3.5">
        <form aria-label="Filter audit events" onSubmit={apply} className="grid gap-3">
          <div className="grid grid-cols-6 gap-3 max-[1200px]:grid-cols-3 max-[640px]:grid-cols-1">
            <Field htmlFor="audit-actor-type" label="Actor">
              <Select id="audit-actor-type" value={draft.actor_type} onChange={update("actor_type")}>
                <option value="">Anyone</option>
                <option value="user">People</option>
                <option value="agent">Agents</option>
                <option value="system">System</option>
              </Select>
            </Field>
            <Field htmlFor="audit-action" label="Action">
              <Input id="audit-action" placeholder="e.g. invoice" value={draft.action} onChange={update("action")} />
            </Field>
            <Field htmlFor="audit-resource" label="Resource type">
              <Input id="audit-resource" placeholder="e.g. vendor_bill" value={draft.resource_type} onChange={update("resource_type")} />
            </Field>
            <Field htmlFor="audit-risk" label="Risk">
              <Select id="audit-risk" value={draft.risk} onChange={update("risk")}>
                <option value="">Any</option>
                <option value="low">Low</option>
                <option value="medium">Medium</option>
                <option value="high">High</option>
                <option value="critical">Critical</option>
              </Select>
            </Field>
            <Field htmlFor="audit-from" label="From">
              <Input id="audit-from" type="date" value={draft.from} onChange={update("from")} />
            </Field>
            <Field htmlFor="audit-to" label="To">
              <Input id="audit-to" type="date" value={draft.to} onChange={update("to")} />
            </Field>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" type="submit">Apply filters</Button>
            <Button variant="ghost" type="button" onClick={clearAll}>Clear filters</Button>
            {actor ? (
              <span className="inline-flex items-center gap-1.5 min-h-[30px] pl-2.5 pr-1 rounded-full border border-teal/30 bg-teal/10 text-teal text-xs">
                Actor: {actor.name}
                <button
                  type="button"
                  className="grid place-items-center w-5 h-5 rounded-full hover:bg-teal/20"
                  aria-label={`Stop filtering by ${actor.name}`}
                  onClick={() => filterByActor(null)}
                >
                  <X size={12} aria-hidden />
                </button>
              </span>
            ) : null}
          </div>
        </form>
      </Panel>

      {loading ? (
        <Panel as="div" aria-live="polite">
          <p className="m-0 flex items-center gap-2 text-muted text-sm">
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
            Loading audit events…
          </p>
        </Panel>
      ) : error && events === null ? (
        <Panel as="div">
          <p className="text-red mb-3" role="alert">{error}</p>
          <Button variant="ghost" type="button" onClick={() => void load()}>
            <RefreshCw size={14} aria-hidden /> Retry
          </Button>
        </Panel>
      ) : events !== null ? (
        <Panel>
          {events.length === 0 ? (
            <p className="m-0 py-10 text-center text-muted">No audit events match these filters.</p>
          ) : (
            <Table>
              <thead>
                <tr>
                  <Th className="w-[34px]"><span className="sr-only">Details</span></Th>
                  <Th>When</Th>
                  <Th>Actor</Th>
                  <Th>Action</Th>
                  <Th>Resource</Th>
                  <Th>Risk</Th>
                </tr>
              </thead>
              <tbody>
                {events.map((event) => {
                  const open = expanded.has(event.id);
                  return (
                    <Fragment key={event.id}>
                      <tr>
                        <Td>
                          <button
                            type="button"
                            className="grid place-items-center w-6 h-6 rounded text-muted hover:text-text hover:bg-white/[0.05]"
                            aria-expanded={open}
                            aria-controls={`audit-detail-${event.id}`}
                            aria-label={`${open ? "Hide" : "Show"} changes for ${event.action_key} #${event.sequence}`}
                            onClick={() => toggle(event.id)}
                          >
                            {open ? <ChevronDown size={14} aria-hidden /> : <ChevronRight size={14} aria-hidden />}
                          </button>
                        </Td>
                        <Td className="whitespace-nowrap text-muted text-xs">{formatWhen(event.occurred_at)}</Td>
                        <Td>
                          {event.actor_id ? (
                            <button
                              type="button"
                              className="text-left text-text hover:text-teal hover:underline"
                              aria-label={`Show only events by ${event.actor_name}`}
                              onClick={() => filterByActor({ id: event.actor_id as string, name: event.actor_name })}
                            >
                              {event.actor_name}
                            </button>
                          ) : (
                            <span>{event.actor_name}</span>
                          )}
                          <div className="text-muted text-xs">{event.actor_type}</div>
                        </Td>
                        <Td className="font-mono text-sm">{event.action_key}</Td>
                        <Td>
                          <div>{event.resource_type ?? <span className="text-muted">—</span>}</div>
                          {event.resource_id ? <div className="font-mono text-muted text-[11px]">{event.resource_id}</div> : null}
                        </Td>
                        <Td>
                          <span className={`inline-flex items-center px-2 py-0.5 rounded-full border text-xs ${RISK_STYLES[event.risk_level] ?? RISK_STYLES.low}`}>
                            {event.risk_level}
                          </span>
                        </Td>
                      </tr>
                      {open ? (
                        <tr id={`audit-detail-${event.id}`}>
                          <Td colSpan={6} className="p-[4px_10px_16px_44px] bg-white/[0.02]">
                            <StateDiff before={event.before_state} after={event.after_state} />
                            {event.request_id ? (
                              <p className="m-0 mt-2 text-muted text-[11px]">Request {event.request_id}</p>
                            ) : null}
                          </Td>
                        </tr>
                      ) : null}
                    </Fragment>
                  );
                })}
              </tbody>
            </Table>
          )}
          {error ? <p className="text-red mt-3 mb-0" role="alert">{error}</p> : null}
          {cursor ? (
            <div className="flex justify-center mt-3.5">
              <Button variant="ghost" type="button" onClick={() => void loadMore()} disabled={loadingMore}>
                {loadingMore ? <Loader2 size={14} className="animate-spin" aria-hidden /> : null}
                Load more
              </Button>
            </div>
          ) : null}
        </Panel>
      ) : null}
    </>
  );
}
