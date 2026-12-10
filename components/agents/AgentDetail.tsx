"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowLeft, ChevronRight, Pause, Play, RefreshCw, ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { DetailRow } from "@/components/ui/DetailRow";
import { Select } from "@/components/ui/Form";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import {
  formatCost,
  formatDateTime,
  formatDuration,
  getAgent,
  isForbidden,
  listAgentRuns,
  messageFor,
  riskExceeds,
  setAgentGrants,
  totalTokens,
  updateAgent,
  type AgentDetail as AgentDetailRecord,
  type AgentRunSummary,
  type AgentsClient,
  type ToolDefinition
} from "@/lib/agents";
import {
  AgentsHeader,
  ErrorPanel,
  InlineError,
  JsonDisclosure,
  LoadingPanel,
  PickOneBusinessForAgents,
  RiskBadge,
  Stat,
  StatusDot,
  type Navigate
} from "@/components/agents/shared";

const CEILINGS = ["low", "medium", "high"] as const;
const RUN_PAGE_SIZE = 20;

/**
 * One agent: the version it runs, the tools it may call, and what it did.
 *
 * Configuration (pause, risk ceiling, grants) needs `agents.configure`. The app
 * holds no copy of the caller's permissions, so the server is the authority:
 * if the detail says `can_configure: false` the controls are hidden, and a 403
 * on any change turns the screen read-only with the server's words.
 */
export function AgentDetail({
  businessId,
  businessLabel,
  agentKey,
  client,
  navigate
}: {
  businessId: string;
  businessLabel: string;
  agentKey: string;
  client: AgentsClient;
  navigate: Navigate;
}) {
  const [agent, setAgent] = useState<AgentDetailRecord | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [forbidden, setForbidden] = useState<string | null>(null);

  useEffect(() => {
    if (businessId === "all") return;
    let current = true;
    setAgent(null);
    setLoadError(null);
    getAgent(client, businessId, agentKey)
      .then((result) => {
        if (current) setAgent(result);
      })
      .catch((caught: unknown) => {
        if (current) setLoadError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId, agentKey, attempt]);

  const reload = useCallback(() => setAttempt((value) => value + 1), []);

  /** Shared handling for a refused change: say why, and stop offering controls. */
  const onMutationError = useCallback((caught: unknown): string => {
    const message = messageFor(caught);
    if (isForbidden(caught)) setForbidden(message);
    return message;
  }, []);

  if (businessId === "all") {
    return <PickOneBusinessForAgents businessLabel={businessLabel} title="Agent" />;
  }

  const back = (
    <Button variant="ghost" type="button" onClick={() => navigate("/agents", businessId)}>
      <ArrowLeft size={14} aria-hidden /> Back to agents
    </Button>
  );

  if (loadError) {
    return (
      <>
        <AgentsHeader businessLabel={businessLabel} title={agentKey} actions={back} />
        <ErrorPanel
          title="Could not load this agent"
          message={loadError}
          action={
            <Button variant="ghost" type="button" onClick={reload}>
              <RefreshCw size={14} aria-hidden /> Retry loading agent
            </Button>
          }
        />
      </>
    );
  }

  if (!agent) {
    return (
      <>
        <AgentsHeader businessLabel={businessLabel} title={agentKey} actions={back} />
        <LoadingPanel>Loading agent…</LoadingPanel>
      </>
    );
  }

  const canConfigure = agent.can_configure !== false && forbidden === null;

  return (
    <>
      <AgentsHeader
        businessLabel={businessLabel}
        title={agent.name}
        subtitle={agent.description || undefined}
        actions={back}
      />
      <div className="grid gap-3.5">
        {forbidden !== null ? (
          <Panel border="border-amber/30" className="flex items-start gap-2" role="alert">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-amber" aria-hidden />
            <div className="text-xs leading-normal">
              <p className="m-0 text-text">{forbidden}</p>
              <p className="m-0 mt-1 text-muted">
                Changing an agent needs <code>agents.configure</code>. This screen is read-only for you.
              </p>
            </div>
          </Panel>
        ) : null}

        <OverviewPanel
          agent={agent}
          canConfigure={canConfigure}
          onChange={async (changes) => {
            try {
              const updated = await updateAgent(client, businessId, agent.agent_key, changes);
              setAgent((current) => (current ? { ...current, ...pickSummary(updated), ...changes } : current));
              return null;
            } catch (caught) {
              return onMutationError(caught);
            }
          }}
        />

        <VersionPanel agent={agent} />

        <GrantsPanel
          agent={agent}
          canConfigure={canConfigure}
          onSave={async (grants) => {
            try {
              await setAgentGrants(client, businessId, agent.agent_key, grants);
              const fresh = await getAgent(client, businessId, agent.agent_key);
              setAgent(fresh);
              return null;
            } catch (caught) {
              return onMutationError(caught);
            }
          }}
        />

        <RunsPanel
          businessId={businessId}
          agentKey={agent.agent_key}
          client={client}
          onOpenRun={(runId) => navigate(`/agents/runs/${encodeURIComponent(runId)}`, businessId)}
        />
      </div>
    </>
  );
}

/** Only the summary fields a PATCH response may carry; ignore anything else. */
function pickSummary(value: unknown): Partial<AgentDetailRecord> {
  if (!value || typeof value !== "object") return {};
  const record = value as Record<string, unknown>;
  const picked: Partial<AgentDetailRecord> = {};
  if (typeof record.status === "string") picked.status = record.status;
  if (typeof record.risk_ceiling === "string") picked.risk_ceiling = record.risk_ceiling;
  return picked;
}

function OverviewPanel({
  agent,
  canConfigure,
  onChange
}: {
  agent: AgentDetailRecord;
  canConfigure: boolean;
  onChange: (changes: { status?: "active" | "paused"; risk_ceiling?: string }) => Promise<string | null>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ceiling, setCeiling] = useState(agent.risk_ceiling);
  // Follow the saved ceiling when it changes, without a mount-time effect that
  // could overwrite a choice the user made before effects flushed.
  const [savedCeiling, setSavedCeiling] = useState(agent.risk_ceiling);
  if (savedCeiling !== agent.risk_ceiling) {
    setSavedCeiling(agent.risk_ceiling);
    setCeiling(agent.risk_ceiling);
  }

  const paused = agent.status === "paused";

  async function apply(changes: { status?: "active" | "paused"; risk_ceiling?: string }) {
    setBusy(true);
    setError(null);
    const failure = await onChange(changes);
    if (failure) setError(failure);
    setBusy(false);
  }

  return (
    <Panel>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <h2 className="m-0">Overview</h2>
        {canConfigure ? (
          <Button
            variant={paused ? "primary" : "ghost"}
            type="button"
            disabled={busy}
            onClick={() => void apply({ status: paused ? "active" : "paused" })}
          >
            {paused ? <Play size={14} aria-hidden /> : <Pause size={14} aria-hidden />}
            {paused ? "Resume agent" : "Pause agent"}
          </Button>
        ) : null}
      </div>
      <div className="grid grid-cols-6 gap-3.5 mt-3 max-[900px]:grid-cols-3 max-[520px]:grid-cols-2">
        <Stat label="Status" value={<StatusDot status={agent.status} />} />
        <Stat label="Risk ceiling" value={<RiskBadge risk={agent.risk_ceiling} />} />
        <Stat label="Runs · 30d" value={agent.runs_30d.toLocaleString("en-US")} />
        <Stat label="Failed · 30d" value={agent.failed_30d.toLocaleString("en-US")} tone={agent.failed_30d > 0 ? "red" : undefined} />
        <Stat label="Cost · 30d" value={formatCost(agent.cost_30d)} />
        <Stat label="Last run" value={agent.last_run_at ? formatDateTime(agent.last_run_at) : <span className="text-faint font-normal">Never run</span>} />
      </div>
      {canConfigure ? (
        <div className="mt-3.5 flex flex-wrap items-end gap-2 border-t border-teal/[0.07] pt-3">
          <label className="grid gap-1.5 text-muted text-xs font-semibold" htmlFor="agent-risk-ceiling">
            Risk ceiling
            <Select
              id="agent-risk-ceiling"
              value={ceiling}
              onChange={(event) => setCeiling(event.target.value)}
              className="min-w-[160px]"
              disabled={busy}
            >
              {CEILINGS.map((level) => (
                <option key={level} value={level}>
                  {level}
                </option>
              ))}
            </Select>
          </label>
          <Button
            variant="ghost"
            type="button"
            disabled={busy || ceiling === agent.risk_ceiling}
            onClick={() => void apply({ risk_ceiling: ceiling })}
          >
            Save risk ceiling
          </Button>
          <p className="m-0 basis-full text-faint text-xs leading-normal">
            A tool call above the ceiling is refused. A <strong>high</strong> call never runs inline — it becomes an approval request.
          </p>
        </div>
      ) : null}
      {error ? <div className="mt-3"><InlineError>{error}</InlineError></div> : null}
    </Panel>
  );
}

function VersionPanel({ agent }: { agent: AgentDetailRecord }) {
  const version = agent.active_version;
  return (
    <Panel>
      <h2 className="mt-0">Active version</h2>
      {version ? (
        <div className="grid gap-3">
          <div>
            <DetailRow label="Model">
              {version.model_provider ? `${version.model_provider} · ` : ""}
              {version.model_name}
            </DetailRow>
            <DetailRow label="Version">v{version.version_number}</DetailRow>
            {version.created_at ? <DetailRow label="Since">{formatDateTime(version.created_at)}</DetailRow> : null}
          </div>
          <JsonDisclosure label="System prompt (read-only)" value={version.system_prompt} />
        </div>
      ) : (
        <p className="m-0 text-muted text-sm">This agent has no active version, so it cannot run.</p>
      )}
    </Panel>
  );
}

type GrantDraft = Record<string, string>; // tool_key → max_risk_level

function GrantsPanel({
  agent,
  canConfigure,
  onSave
}: {
  agent: AgentDetailRecord;
  canConfigure: boolean;
  onSave: (grants: { tool_key: string; max_risk_level: string }[]) => Promise<string | null>;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<GrantDraft>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  /** Every tool this agent could be granted: the registry plus anything already granted. */
  const tools = useMemo<ToolDefinition[]>(() => {
    const byKey = new Map<string, ToolDefinition>();
    for (const tool of agent.available_tools ?? []) byKey.set(tool.tool_key, tool);
    for (const grant of agent.grants) {
      if (!byKey.has(grant.tool_key)) {
        byKey.set(grant.tool_key, {
          tool_key: grant.tool_key,
          name: grant.name,
          description: grant.description,
          risk_level: grant.risk_level
        });
      }
    }
    return [...byKey.values()].sort((a, b) => a.tool_key.localeCompare(b.tool_key));
  }, [agent]);

  function startEditing() {
    setDraft(
      Object.fromEntries(agent.grants.filter((grant) => grant.enabled).map((grant) => [grant.tool_key, grant.max_risk_level]))
    );
    setError(null);
    setEditing(true);
  }

  async function save() {
    setSaving(true);
    setError(null);
    // The endpoint replaces the whole set: send every grant that should exist.
    const grants = Object.entries(draft).map(([tool_key, max_risk_level]) => ({ tool_key, max_risk_level }));
    const failure = await onSave(grants);
    setSaving(false);
    if (failure) setError(failure);
    else setEditing(false);
  }

  const enabledCount = agent.grants.filter((grant) => grant.enabled).length;

  return (
    <Panel>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="m-0">Tool grants</h2>
          <p className="m-0 mt-1 text-muted text-xs leading-normal">
            A call is allowed only when the tool is granted, and its risk is within both the grant&apos;s maximum and the agent&apos;s ceiling.
          </p>
        </div>
        {canConfigure && !editing ? (
          <Button variant="ghost" type="button" onClick={startEditing}>
            Edit grants
          </Button>
        ) : null}
      </div>

      {!editing ? (
        agent.grants.length === 0 ? (
          <p className="m-0 mt-3 text-muted text-sm">No tools granted. This agent cannot call anything.</p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <Table>
              <thead>
                <tr>
                  <Th scope="col">Tool</Th>
                  <Th scope="col">Tool risk</Th>
                  <Th scope="col">Grant allows up to</Th>
                  <Th scope="col">State</Th>
                </tr>
              </thead>
              <tbody>
                {agent.grants.map((grant) => {
                  const blocked = riskExceeds(grant.risk_level, grant.max_risk_level) || riskExceeds(grant.risk_level, agent.risk_ceiling);
                  return (
                    <tr key={grant.tool_key}>
                      <Td>
                        <span className="block text-sm">{grant.name || grant.tool_key}</span>
                        <code className="text-faint text-[10px]">{grant.tool_key}</code>
                        {grant.description ? <span className="block text-muted text-xs">{grant.description}</span> : null}
                      </Td>
                      <Td><RiskBadge risk={grant.risk_level} /></Td>
                      <Td><RiskBadge risk={grant.max_risk_level} /></Td>
                      <Td>
                        {!grant.enabled ? (
                          <span className="text-faint text-xs">disabled</span>
                        ) : blocked ? (
                          <span className="text-amber text-xs">granted, but above the ceiling — refused</span>
                        ) : grant.risk_level === "high" ? (
                          <span className="text-amber text-xs">needs approval each call</span>
                        ) : (
                          <span className="text-green text-xs">callable</span>
                        )}
                      </Td>
                    </tr>
                  );
                })}
              </tbody>
            </Table>
          </div>
        )
      ) : (
        <div className="mt-3 grid gap-3">
          {tools.length === 0 ? (
            <p className="m-0 text-muted text-sm">No tools are registered.</p>
          ) : (
            <div className="overflow-x-auto">
              <Table>
                <thead>
                  <tr>
                    <Th scope="col">Grant</Th>
                    <Th scope="col">Tool</Th>
                    <Th scope="col">Tool risk</Th>
                    <Th scope="col">Allow up to</Th>
                  </tr>
                </thead>
                <tbody>
                  {tools.map((tool) => {
                    const granted = tool.tool_key in draft;
                    const prohibited = tool.risk_level === "prohibited";
                    const label = tool.name || tool.tool_key;
                    return (
                      <tr key={tool.tool_key}>
                        <Td className="text-center">
                          <label className="inline-flex items-center justify-center">
                            <span className="sr-only">Grant {label}</span>
                            <input
                              type="checkbox"
                              className="accent-teal"
                              checked={granted}
                              disabled={prohibited && !granted}
                              onChange={() =>
                                setDraft((current) => {
                                  const next = { ...current };
                                  if (granted) delete next[tool.tool_key];
                                  else next[tool.tool_key] = tool.risk_level;
                                  return next;
                                })
                              }
                            />
                          </label>
                        </Td>
                        <Td>
                          <span className="block text-sm">{label}</span>
                          <code className="text-faint text-[10px]">{tool.tool_key}</code>
                          {prohibited ? <span className="block text-red text-xs">Prohibited — never callable by an agent.</span> : null}
                        </Td>
                        <Td><RiskBadge risk={tool.risk_level} /></Td>
                        <Td>
                          <Select
                            aria-label={`Maximum risk for ${label}`}
                            value={draft[tool.tool_key] ?? ""}
                            disabled={!granted}
                            onChange={(event) =>
                              setDraft((current) => ({ ...current, [tool.tool_key]: event.target.value }))
                            }
                            className="min-w-[120px]"
                          >
                            {!granted ? <option value="">—</option> : null}
                            {CEILINGS.map((level) => (
                              <option key={level} value={level}>
                                {level}
                              </option>
                            ))}
                          </Select>
                        </Td>
                      </tr>
                    );
                  })}
                </tbody>
              </Table>
            </div>
          )}
          {error ? <InlineError>{error}</InlineError> : null}
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" disabled={saving} onClick={() => void save()}>
              {saving ? "Saving…" : "Save grants"}
            </Button>
            <Button variant="ghost" type="button" disabled={saving} onClick={() => setEditing(false)}>
              Cancel editing grants
            </Button>
            <span className="text-muted text-xs">
              {Object.keys(draft).length} of {tools.length} tools granted · was {enabledCount}. Anything unticked is revoked.
            </span>
          </div>
        </div>
      )}
    </Panel>
  );
}

function RunsPanel({
  businessId,
  agentKey,
  client,
  onOpenRun
}: {
  businessId: string;
  agentKey: string;
  client: AgentsClient;
  onOpenRun: (runId: string) => void;
}) {
  const [runs, setRuns] = useState<AgentRunSummary[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    setRuns(null);
    setError(null);
    listAgentRuns(client, businessId, agentKey, { limit: RUN_PAGE_SIZE })
      .then((page) => {
        if (!current) return;
        setRuns(page.items);
        setCursor(page.next_before);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId, agentKey]);

  async function loadOlder() {
    if (!cursor) return;
    setLoadingMore(true);
    setError(null);
    try {
      const page = await listAgentRuns(client, businessId, agentKey, { limit: RUN_PAGE_SIZE, before: cursor });
      setRuns((current) => [...(current ?? []), ...page.items]);
      setCursor(page.next_before);
    } catch (caught) {
      setError(messageFor(caught));
    } finally {
      setLoadingMore(false);
    }
  }

  return (
    <Panel>
      <h2 className="mt-0">Recent runs</h2>
      {runs === null && !error ? (
        <p className="m-0 text-muted text-sm" aria-live="polite">Loading runs…</p>
      ) : null}
      {runs !== null && runs.length === 0 ? (
        <p className="m-0 text-muted text-sm">This agent has not run yet.</p>
      ) : null}
      {runs !== null && runs.length > 0 ? (
        <div className="overflow-x-auto">
          <Table>
            <thead>
              <tr>
                <Th scope="col">Started</Th>
                <Th scope="col">Status</Th>
                <Th scope="col">Trigger</Th>
                <Th scope="col" className="text-right">Tokens</Th>
                <Th scope="col" className="text-right">Cost</Th>
                <Th scope="col" className="text-right">Duration</Th>
                <Th scope="col"><span className="sr-only">Open</span></Th>
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => {
                const tokens = totalTokens(run.token_usage);
                const when = formatDateTime(run.started_at ?? run.created_at);
                return (
                  <tr key={run.id}>
                    <Td className="whitespace-nowrap text-xs">{when}</Td>
                    <Td><StatusDot status={run.status} /></Td>
                    <Td className="text-xs">{run.trigger_type}</Td>
                    <Td className="text-right text-xs">{tokens === null ? "—" : tokens.toLocaleString("en-US")}</Td>
                    <Td className="text-right text-xs">{formatCost(run.cost_amount)}</Td>
                    <Td className="text-right text-xs">{formatDuration(run.started_at, run.completed_at)}</Td>
                    <Td className="text-right">
                      <Button
                        variant="ghost"
                        type="button"
                        className="min-h-8 px-2.5 text-xs"
                        aria-label={`Open run from ${when}`}
                        onClick={() => onOpenRun(run.id)}
                      >
                        Trace <ChevronRight size={14} aria-hidden />
                      </Button>
                    </Td>
                  </tr>
                );
              })}
            </tbody>
          </Table>
        </div>
      ) : null}
      {error ? <div className="mt-3"><InlineError>{error}</InlineError></div> : null}
      {cursor && runs && runs.length > 0 ? (
        <div className="mt-3">
          <Button variant="ghost" type="button" disabled={loadingMore} onClick={() => void loadOlder()}>
            {loadingMore ? "Loading…" : "Load older runs"}
          </Button>
        </div>
      ) : null}
    </Panel>
  );
}

