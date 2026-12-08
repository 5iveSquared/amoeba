"use client";

import { useEffect, useState } from "react";
import { ArrowLeft, ClipboardCheck, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { CloseReport, closeReportFrom } from "@/components/agents/CloseReport";
import {
  formatCost,
  formatDateTime,
  formatDuration,
  getAgentRun,
  messageFor,
  totalTokens,
  type AgentRunDetail,
  type AgentRunStep,
  type AgentsClient
} from "@/lib/agents";
import {
  AgentsHeader,
  ErrorPanel,
  JsonDisclosure,
  LoadingPanel,
  PickOneBusinessForAgents,
  Stat,
  StatusDot,
  errorText,
  type Navigate
} from "@/components/agents/shared";

/**
 * Everything one agent run did, in order.
 *
 * A step awaiting approval is a high-risk tool call that did not execute: it
 * waits in the Approval Center for a person, so it links there.
 */
export function AgentRunTrace({
  businessId,
  businessLabel,
  runId,
  client,
  navigate
}: {
  businessId: string;
  businessLabel: string;
  runId: string;
  client: AgentsClient;
  navigate: Navigate;
}) {
  const [run, setRun] = useState<AgentRunDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (businessId === "all") return;
    let current = true;
    setRun(null);
    setError(null);
    getAgentRun(client, businessId, runId)
      .then((result) => {
        if (current) setRun(result);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId, runId, attempt]);

  if (businessId === "all") {
    return <PickOneBusinessForAgents businessLabel={businessLabel} title="Agent run" />;
  }

  const back = (
    <Button
      variant="ghost"
      type="button"
      onClick={() =>
        navigate(run?.agent_key ? `/agents/${encodeURIComponent(run.agent_key)}` : "/agents", businessId)
      }
    >
      <ArrowLeft size={14} aria-hidden /> {run?.agent_key ? "Back to agent" : "Back to agents"}
    </Button>
  );

  if (error) {
    return (
      <>
        <AgentsHeader businessLabel={businessLabel} title="Agent run" actions={back} />
        <ErrorPanel
          title="Could not load this run"
          message={error}
          action={
            <Button variant="ghost" type="button" onClick={() => setAttempt((value) => value + 1)}>
              <RefreshCw size={14} aria-hidden /> Retry loading run
            </Button>
          }
        />
      </>
    );
  }

  if (!run) {
    return (
      <>
        <AgentsHeader businessLabel={businessLabel} title="Agent run" actions={back} />
        <LoadingPanel>Loading run…</LoadingPanel>
      </>
    );
  }

  const tokens = totalTokens(run.token_usage);
  const runError = errorText(run.error);
  const agentLabel = run.agent_name || run.agent_key || "Agent";
  const closeReport = run.agent_key === "month_end_close" ? closeReportFrom(run.output) : null;

  return (
    <>
      <AgentsHeader
        businessLabel={businessLabel}
        title={`${agentLabel} run`}
        subtitle={<code className="text-xs">{run.id}</code>}
        actions={back}
      />
      <div className="grid gap-3.5">
        <Panel>
          <h2 className="mt-0">Run</h2>
          <div className="grid grid-cols-4 gap-3.5 max-[900px]:grid-cols-2">
            <Stat label="Agent" value={<>{agentLabel}{run.version_number != null ? <span className="text-faint font-normal"> · v{run.version_number}</span> : null}</>} tone="purple" />
            <Stat label="Trigger" value={run.trigger_type} />
            <Stat label="Status" value={<StatusDot status={run.status} />} />
            <Stat label="Started" value={formatDateTime(run.started_at ?? run.created_at)} />
            <Stat
              label="Tokens"
              value={
                tokens === null
                  ? "—"
                  : `${tokens.toLocaleString("en-US")} (${(run.token_usage?.input_tokens ?? 0).toLocaleString("en-US")} in · ${(run.token_usage?.output_tokens ?? 0).toLocaleString("en-US")} out)`
              }
            />
            <Stat label="Cost" value={formatCost(run.cost_amount)} />
            <Stat label="Duration" value={formatDuration(run.started_at, run.completed_at)} />
            <Stat label="Finished" value={formatDateTime(run.completed_at)} />
          </div>
          {run.status === "budget_exceeded" ? (
            <p role="alert" className="m-0 mt-3 rounded border border-red/30 bg-red/5 p-3 text-xs text-text">
              This run stopped because it would have gone over the business&apos;s monthly AI budget. Nothing further runs until next month or the cap is raised.
            </p>
          ) : null}
          {runError ? (
            <p className="m-0 mt-3 rounded border border-red/30 bg-red/5 p-3 text-xs text-text wrap-anywhere">
              <strong className="text-red">Error:</strong> {runError}
            </p>
          ) : null}
          <div className="mt-3 grid gap-2">
            <JsonDisclosure label="Run input" value={run.input} />
            <JsonDisclosure label="Run output" value={run.output} />
          </div>
        </Panel>

        {closeReport ? <CloseReport report={closeReport} /> : null}

        <Panel>
          <h2 className="mt-0">Steps</h2>
          {run.steps.length === 0 ? (
            <p className="m-0 text-muted text-sm">No steps were recorded for this run.</p>
          ) : (
            <ol className="m-0 grid list-none gap-2.5 p-0">
              {run.steps.map((step) => (
                <li key={step.id}>
                  <StepCard step={step} onOpenApprovals={() =>
                      navigate(
                        step.approval_request_id ? `/approvals/approval_request/${step.approval_request_id}` : "/approvals",
                        businessId
                      )
                    } />
                </li>
              ))}
            </ol>
          )}
        </Panel>
      </div>
    </>
  );
}

function StepCard({ step, onOpenApprovals }: { step: AgentRunStep; onOpenApprovals: () => void }) {
  const awaiting = step.status === "awaiting_approval";
  const stepError = errorText(step.error);
  const tool = step.tool_name || step.tool_key;
  return (
    <article
      className={`p-3 rounded border border-l-[3px] bg-[#0d2029] ${
        awaiting ? "border-amber/30 border-l-amber" : stepError ? "border-red/30 border-l-red" : "border-teal/[0.16] border-l-teal/40"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="m-0 text-sm">
            <span className="text-faint">#{step.step_number}</span> {step.step_type.replaceAll("_", " ")}
            {tool ? <> · <code className="text-xs">{tool}</code></> : null}
          </h3>
          <p className="m-0 mt-0.5 text-muted text-xs">
            {formatDateTime(step.started_at)} · {formatDuration(step.started_at, step.completed_at)}
          </p>
        </div>
        <StatusDot status={step.status} />
      </div>
      {awaiting ? (
        <div className="mt-2.5 flex flex-wrap items-center gap-2 rounded border border-amber/30 bg-amber/5 p-2.5">
          <p className="m-0 text-xs text-text">
            This call was not executed. It is waiting for a person to approve it.
          </p>
          <Button variant="ghost" type="button" className="min-h-8 px-2.5 text-xs" onClick={onOpenApprovals}>
            <ClipboardCheck size={14} aria-hidden /> Review in Approval Center
          </Button>
        </div>
      ) : null}
      {stepError ? (
        <p className="m-0 mt-2.5 text-xs text-text wrap-anywhere">
          <strong className="text-red">Error:</strong> {stepError}
        </p>
      ) : null}
      <div className="mt-2.5 grid gap-2">
        <JsonDisclosure label="Input" value={step.input} />
        <JsonDisclosure label="Output" value={step.output} />
      </div>
    </article>
  );
}
