"use client";

import { useCallback, useEffect, useState } from "react";
import { Bot, ChevronRight, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import {
  formatCost,
  formatDateTime,
  getAiBudget,
  listAgents,
  messageFor,
  type AgentsClient,
  type AgentSummary,
  type AiBudget
} from "@/lib/agents";
import {
  AgentsHeader,
  ErrorPanel,
  LoadingPanel,
  PickOneBusinessForAgents,
  RiskBadge,
  Stat,
  StatusDot,
  type Navigate
} from "@/components/agents/shared";

/**
 * Every agent provisioned in a business, with what it has actually done.
 *
 * Replaces a static mockup that invented "47 runs, last run 2h ago". Each
 * number here is one the server sent; an agent that has never run says so.
 */
export function AgentRoster({
  businessId,
  businessLabel,
  client,
  navigate
}: {
  businessId: string;
  businessLabel: string;
  client: AgentsClient;
  navigate: Navigate;
}) {
  const [agents, setAgents] = useState<AgentSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (businessId === "all") return;
    let current = true;
    setAgents(null);
    setError(null);
    listAgents(client, businessId)
      .then((result) => {
        if (current) setAgents(result);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId, attempt]);

  const retry = useCallback(() => setAttempt((value) => value + 1), []);

  if (businessId === "all") {
    return <PickOneBusinessForAgents businessLabel={businessLabel} title="Agent Roster" />;
  }

  return (
    <>
      <AgentsHeader
        businessLabel={businessLabel}
        title="Agent Roster"
        subtitle="Agents provisioned in this business, the model each runs, how far it may act, and what it did in the last 30 days."
      />
      <div className="grid gap-3.5">
        <AiBudgetPanel businessId={businessId} client={client} />
        {error ? (
          <ErrorPanel
            title="Could not load agents"
            message={error}
            action={
              <Button variant="ghost" type="button" onClick={retry}>
                <RefreshCw size={14} aria-hidden /> Retry loading agents
              </Button>
            }
          />
        ) : agents === null ? (
          <LoadingPanel>Loading agents…</LoadingPanel>
        ) : agents.length === 0 ? (
          <Panel className="grid min-h-[180px] place-items-center text-center">
            <div className="grid justify-items-center gap-2">
              <Bot size={28} className="text-muted" aria-hidden />
              <strong>No agents in this business yet</strong>
              <p className="m-0 max-w-[420px] text-muted text-sm leading-normal">
                System agents are registered the first time the runtime starts for a business. Nothing has been provisioned here.
              </p>
            </div>
          </Panel>
        ) : (
          <Panel>
            <h2 className="mt-0">Agents</h2>
            <ul className="m-0 grid list-none gap-2.5 p-0">
              {agents.map((agent) => (
                <li key={agent.agent_key}>
                  <AgentCard agent={agent} onOpen={() => navigate(`/agents/${encodeURIComponent(agent.agent_key)}`, businessId)} />
                </li>
              ))}
            </ul>
          </Panel>
        )}
      </div>
    </>
  );
}

function AgentCard({ agent, onOpen }: { agent: AgentSummary; onOpen: () => void }) {
  const paused = agent.status === "paused";
  return (
    <article
      className={`p-3.5 rounded border border-teal/[0.2] border-l-[3px] bg-[#0d2029] ${
        paused ? "border-l-amber opacity-80" : "border-l-[#9b7cff]"
      }`}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-2.5">
          <span className="grid shrink-0 place-items-center w-[30px] h-[30px] rounded-[7px] border border-[#9b7cff]/[0.25] bg-[#9b7cff]/[0.12] text-[#9b7cff]">
            <Bot size={16} aria-hidden />
          </span>
          <div className="min-w-0">
            <h3 className="m-0 text-sm">{agent.name}</h3>
            <p className="m-0 mt-0.5 text-muted text-xs leading-normal">
              {agent.description || <span className="text-faint">No description</span>}
            </p>
            <code className="text-faint text-[10px]">{agent.agent_key}</code>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <StatusDot status={agent.status} />
          <Button variant="ghost" type="button" onClick={onOpen} aria-label={`Open ${agent.name}`} className="min-h-8 px-2.5 text-xs">
            Details <ChevronRight size={14} aria-hidden />
          </Button>
        </div>
      </div>
      <div className="grid grid-cols-6 gap-3.5 mt-2.5 pt-2.5 border-t border-teal/[0.07] max-[900px]:grid-cols-3 max-[520px]:grid-cols-2">
        <Stat
          label="Model"
          tone="purple"
          value={
            agent.model_name ? (
              <>
                {agent.model_name}
                {agent.version_number != null ? <span className="text-faint font-normal"> · v{agent.version_number}</span> : null}
              </>
            ) : (
              <span className="text-faint font-normal">No active version</span>
            )
          }
        />
        <Stat label="Risk ceiling" value={<RiskBadge risk={agent.risk_ceiling} />} />
        <Stat label="Runs · 30d" value={agent.runs_30d.toLocaleString("en-US")} />
        <Stat label="Failed · 30d" value={agent.failed_30d.toLocaleString("en-US")} tone={agent.failed_30d > 0 ? "red" : undefined} />
        <Stat label="Cost · 30d" value={formatCost(agent.cost_30d)} />
        <Stat label="Last run" value={agent.last_run_at ? formatDateTime(agent.last_run_at) : <span className="text-faint font-normal">Never run</span>} />
      </div>
    </article>
  );
}

/** Spend this month against the business's cap. Runs stop at the cap. */
function AiBudgetPanel({ businessId, client }: { businessId: string; client: AgentsClient }) {
  const [budget, setBudget] = useState<AiBudget | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    setBudget(null);
    setError(null);
    getAiBudget(client, businessId)
      .then((result) => {
        if (current) setBudget(result);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId]);

  if (error) {
    return (
      <Panel aria-label="AI budget">
        <h2 className="mt-0 text-sm">AI budget this month</h2>
        <p className="m-0 text-muted text-xs">Could not load the AI budget: {error}</p>
      </Panel>
    );
  }
  if (!budget) {
    return (
      <Panel aria-label="AI budget">
        <h2 className="mt-0 text-sm">AI budget this month</h2>
        <p className="m-0 text-muted text-xs" aria-live="polite">Loading budget…</p>
      </Panel>
    );
  }

  const currency = budget.currency || "USD";
  const spent = Number(budget.spent_this_month);
  const cap = Number(budget.monthly_cap);
  const ratio = cap > 0 && Number.isFinite(spent) ? Math.min(spent / cap, 1) : spent > 0 ? 1 : 0;
  const percent = Math.round(ratio * 100);
  const reached = cap > 0 ? spent >= cap : spent > 0;
  // Full class strings, so Tailwind's scanner sees each one.
  const barClass = reached
    ? "[&::-webkit-progress-value]:bg-red [&::-moz-progress-bar]:bg-red"
    : ratio >= 0.8
      ? "[&::-webkit-progress-value]:bg-amber [&::-moz-progress-bar]:bg-amber"
      : "[&::-webkit-progress-value]:bg-teal [&::-moz-progress-bar]:bg-teal";

  return (
    <Panel aria-label="AI budget">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="m-0 text-sm">AI budget this month</h2>
        <p className="m-0 text-sm">
          <strong>{formatCost(budget.spent_this_month, currency)}</strong>
          <span className="text-muted"> of {formatCost(budget.monthly_cap, currency)} cap</span>
        </p>
      </div>
      <progress
        className={`mt-2.5 block h-2 w-full appearance-none overflow-hidden rounded-full border-0 bg-white/[0.06] [&::-webkit-progress-bar]:bg-white/[0.06] ${barClass}`}
        aria-label="AI spend against monthly cap"
        value={percent}
        max={100}
      />
      <p className="m-0 mt-2 text-muted text-xs leading-normal">
        {reached
          ? "The cap is reached. Agent runs stop with “budget exceeded” until next month or until the cap is raised."
          : "When a run would go over the cap it stops, and nothing further runs until next month or the cap is raised."}
      </p>
    </Panel>
  );
}
