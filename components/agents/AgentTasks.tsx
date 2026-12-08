"use client";

import { useCallback, useEffect, useState } from "react";
import { ExternalLink, ListChecks, RefreshCw, XCircle } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Panel } from "@/components/ui/Panel";
import { Table, Td, Th } from "@/components/ui/Table";
import {
  cancelAgentTask,
  formatDateTime,
  isForbidden,
  listAgentTasks,
  messageFor,
  type AgentTask,
  type AgentTasksClient
} from "@/lib/agents";
import {
  AgentsHeader,
  ErrorPanel,
  InlineError,
  LoadingPanel,
  PickOneBusinessForAgents,
  StatusDot,
  type Navigate
} from "@/components/agents/shared";

const STATUS_FILTERS = ["queued", "waiting", "running", "completed", "failed", "skipped", "cancelled"] as const;

/**
 * The agent task queue: work that events put in front of agents.
 *
 * Every row is one the server sent. A task for an agent that is not registered
 * yet shows as skipped with the server's reason, not as an error.
 */
export function AgentTasks({
  businessId,
  businessLabel,
  client,
  navigate
}: {
  businessId: string;
  businessLabel: string;
  client: AgentTasksClient;
  navigate: Navigate;
}) {
  const [tasks, setTasks] = useState<AgentTask[] | null>(null);
  const [nextBefore, setNextBefore] = useState<string | null>(null);
  const [canCancel, setCanCancel] = useState(false);
  const [status, setStatus] = useState<string>("");
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (businessId === "all") return;
    let current = true;
    setTasks(null);
    setError(null);
    setActionError(null);
    listAgentTasks(client, businessId, { status: status || null })
      .then((page) => {
        if (!current) return;
        setTasks(page.items);
        setNextBefore(page.next_before);
        setCanCancel(page.can_cancel !== false);
      })
      .catch((caught: unknown) => {
        if (current) setError(messageFor(caught));
      });
    return () => {
      current = false;
    };
  }, [client, businessId, status, attempt]);

  const retry = useCallback(() => setAttempt((value) => value + 1), []);

  const loadMore = useCallback(async () => {
    if (!nextBefore) return;
    setLoadingMore(true);
    try {
      const page = await listAgentTasks(client, businessId, { status: status || null, before: nextBefore });
      setTasks((existing) => [...(existing ?? []), ...page.items]);
      setNextBefore(page.next_before);
    } catch (caught) {
      setActionError(messageFor(caught));
    } finally {
      setLoadingMore(false);
    }
  }, [client, businessId, status, nextBefore]);

  const cancel = useCallback(
    async (task: AgentTask) => {
      setCancelling(task.id);
      setActionError(null);
      try {
        const updated = await cancelAgentTask(client, businessId, task.id);
        setTasks((existing) => (existing ?? []).map((row) => (row.id === task.id ? { ...row, ...updated } : row)));
      } catch (caught) {
        if (isForbidden(caught)) {
          setCanCancel(false);
          setActionError("You do not have permission to cancel agent tasks. Ask someone who can configure agents.");
        } else {
          setActionError(messageFor(caught));
        }
      } finally {
        setCancelling(null);
      }
    },
    [client, businessId]
  );

  if (businessId === "all") {
    return <PickOneBusinessForAgents businessLabel={businessLabel} title="Agent Tasks" />;
  }

  return (
    <>
      <AgentsHeader
        businessLabel={businessLabel}
        title="Agent Tasks"
        subtitle="Work that events queued for agents: overdue invoices, imported bank lines, approved bills, month-end. The scheduler runs what is due."
        actions={
          <Button variant="ghost" type="button" onClick={retry}>
            <RefreshCw size={14} aria-hidden /> Refresh
          </Button>
        }
      />
      <div className="grid gap-3.5">
        <Panel className="flex flex-wrap items-center gap-2.5">
          <label htmlFor="agent-task-status" className="text-muted text-xs">
            Status
          </label>
          <select
            id="agent-task-status"
            className="min-h-8 rounded border border-line bg-[rgba(16,27,32,0.8)] px-2 text-text text-xs"
            value={status}
            onChange={(event) => setStatus(event.target.value)}
          >
            <option value="">All statuses</option>
            {STATUS_FILTERS.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </Panel>
        {actionError ? <InlineError>{actionError}</InlineError> : null}
        {error ? (
          <ErrorPanel
            title="Could not load agent tasks"
            message={error}
            action={
              <Button variant="ghost" type="button" onClick={retry}>
                <RefreshCw size={14} aria-hidden /> Retry loading tasks
              </Button>
            }
          />
        ) : tasks === null ? (
          <LoadingPanel>Loading agent tasks…</LoadingPanel>
        ) : tasks.length === 0 ? (
          <Panel className="grid min-h-[180px] place-items-center text-center">
            <div className="grid justify-items-center gap-2">
              <ListChecks size={28} className="text-muted" aria-hidden />
              <strong>{status ? `No ${status} tasks` : "No agent tasks yet"}</strong>
              <p className="m-0 max-w-[420px] text-muted text-sm leading-normal">
                Tasks appear here when something happens that an agent should follow up on.
              </p>
            </div>
          </Panel>
        ) : (
          <Panel className="overflow-x-auto">
            <Table>
              <thead>
                <tr>
                  <Th>Status</Th>
                  <Th>Agent</Th>
                  <Th>Task</Th>
                  <Th>Scheduled</Th>
                  <Th>Attempts</Th>
                  <Th>Last error</Th>
                  <Th>
                    <span className="sr-only">Actions</span>
                  </Th>
                </tr>
              </thead>
              <tbody>
                {tasks.map((task) => (
                  <TaskRow
                    key={task.id}
                    task={task}
                    canCancel={canCancel}
                    cancelling={cancelling === task.id}
                    onCancel={() => void cancel(task)}
                    onOpenRun={(runId) => navigate(`/agents/runs/${encodeURIComponent(runId)}`, businessId)}
                  />
                ))}
              </tbody>
            </Table>
            {nextBefore ? (
              <div className="mt-3">
                <Button variant="ghost" type="button" onClick={() => void loadMore()} disabled={loadingMore}>
                  {loadingMore ? "Loading…" : "Load older tasks"}
                </Button>
              </div>
            ) : null}
          </Panel>
        )}
      </div>
    </>
  );
}

function TaskRow({
  task,
  canCancel,
  cancelling,
  onCancel,
  onOpenRun
}: {
  task: AgentTask;
  canCancel: boolean;
  cancelling: boolean;
  onCancel: () => void;
  onOpenRun: (runId: string) => void;
}) {
  const cancellable = task.cancellable ?? (task.status === "queued" || task.status === "waiting");
  const next = task.status === "queued" || task.status === "waiting" ? task.next_attempt_at ?? task.scheduled_at : null;
  return (
    <tr>
      <Td>
        <StatusDot status={task.status} />
      </Td>
      <Td className="text-xs">
        <div className="text-text">{task.agent_name ?? <span className="text-faint">Not registered</span>}</div>
        <code className="text-faint text-[10px]">{task.agent_key}</code>
      </Td>
      <Td className="text-xs">
        <div className="text-text wrap-anywhere">{task.title}</div>
        <div className="text-faint text-[10px]">Queued {formatDateTime(task.created_at)}</div>
      </Td>
      <Td className="text-xs text-muted whitespace-nowrap">
        {next ? formatDateTime(next) : task.completed_at ? `Done ${formatDateTime(task.completed_at)}` : "—"}
      </Td>
      <Td className="text-xs text-muted whitespace-nowrap">
        {task.attempts}
        {task.max_attempts ? <span className="text-faint"> / {task.max_attempts}</span> : null}
      </Td>
      <Td className="text-xs text-muted max-w-[280px] wrap-anywhere">
        {task.last_error ? task.last_error : <span className="text-faint">—</span>}
      </Td>
      <Td className="text-right whitespace-nowrap">
        <div className="flex justify-end gap-2">
          {task.agent_run_id ? (
            <Button
              variant="ghost"
              type="button"
              className="min-h-8 px-2.5 text-xs"
              aria-label={`Open run trace for ${task.title}`}
              onClick={() => onOpenRun(task.agent_run_id as string)}
            >
              Run trace <ExternalLink size={12} aria-hidden />
            </Button>
          ) : null}
          {canCancel && cancellable ? (
            <Button
              variant="danger"
              type="button"
              className="min-h-8 px-2.5 text-xs"
              aria-label={`Cancel ${task.title}`}
              disabled={cancelling}
              onClick={onCancel}
            >
              <XCircle size={12} aria-hidden /> {cancelling ? "Cancelling…" : "Cancel"}
            </Button>
          ) : null}
        </div>
      </Td>
    </tr>
  );
}
