import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AgentTasks } from "@/components/agents/AgentTasks";
import type { AgentTask, AgentTaskPage, AgentTasksClient } from "@/lib/agents";

const BUSINESS = "11111111-2222-4333-8444-555555555555";
const RUN_ID = "7a0e0000-0000-0000-0000-000000000009";

function task(overrides: Partial<AgentTask> = {}): AgentTask {
  return {
    id: "task-1",
    agent_key: "collections",
    agent_name: "Collections",
    title: "Follow up overdue invoice INV-1",
    status: "queued",
    scheduled_at: null,
    next_attempt_at: "2026-09-21T15:00:00Z",
    attempts: 1,
    max_attempts: 4,
    last_error: "RuntimeError: provider fell over",
    agent_run_id: RUN_ID,
    created_at: "2026-09-21T14:00:00Z",
    completed_at: null,
    cancellable: true,
    ...overrides
  };
}

function client({
  page = { items: [task()], next_before: null, can_cancel: true },
  cancel
}: {
  page?: AgentTaskPage;
  cancel?: () => Promise<unknown>;
} = {}) {
  const get = vi.fn().mockImplementation((path: string) => {
    if (path.startsWith(`/v1/businesses/${BUSINESS}/agent-tasks?`)) return Promise.resolve({ data: page });
    return Promise.reject(new Error(`unexpected ${path}`));
  });
  const post = vi.fn().mockImplementation(
    cancel ?? (() => Promise.resolve({ data: { ...task(), status: "cancelled", cancellable: false } }))
  );
  return { get, put: vi.fn(), patch: vi.fn(), post } satisfies AgentTasksClient;
}

function renderTasks(api = client(), businessId = BUSINESS) {
  const navigate = vi.fn();
  render(<AgentTasks businessId={businessId} businessLabel="First Business" client={api} navigate={navigate} />);
  return { api, navigate };
}

describe("AgentTasks", () => {
  it("lists each task with status, agent, attempts and last error", async () => {
    const { api } = renderTasks();

    expect(await screen.findByText("Follow up overdue invoice INV-1")).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith(`/v1/businesses/${BUSINESS}/agent-tasks?limit=50`);
    expect(screen.getByRole("heading", { level: 1, name: "Agent Tasks" })).toBeInTheDocument();
    expect(screen.getByText("Collections")).toBeInTheDocument();
    expect(screen.getByText("collections")).toBeInTheDocument();
    expect(within(screen.getByRole("table")).getByText("queued")).toBeInTheDocument();
    expect(screen.getByText("RuntimeError: provider fell over")).toBeInTheDocument();
    expect(screen.getByText("/ 4")).toBeInTheDocument();
  });

  it("links to the run trace", async () => {
    const { navigate } = renderTasks();

    fireEvent.click(await screen.findByRole("button", { name: /Open run trace/ }));

    expect(navigate).toHaveBeenCalledWith(`/agents/runs/${RUN_ID}`, BUSINESS);
  });

  it("says when a task's agent is not registered yet", async () => {
    renderTasks(
      client({
        page: {
          items: [task({ agent_name: null, status: "skipped", agent_run_id: null, cancellable: false, last_error: "No agent called collections is registered in this business." })],
          next_before: null,
          can_cancel: true
        }
      })
    );

    expect(await screen.findByText("Not registered")).toBeInTheDocument();
    expect(screen.getByText(/No agent called collections/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Cancel/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Open run trace/ })).not.toBeInTheDocument();
  });

  it("cancels a queued task for someone who can configure agents", async () => {
    const { api } = renderTasks();

    fireEvent.click(await screen.findByRole("button", { name: "Cancel Follow up overdue invoice INV-1" }));

    await waitFor(() => expect(within(screen.getByRole("table")).getByText("cancelled")).toBeInTheDocument());
    expect(api.post).toHaveBeenCalledWith(`/v1/businesses/${BUSINESS}/agent-tasks/task-1/cancel`, {});
    expect(screen.queryByRole("button", { name: /^Cancel / })).not.toBeInTheDocument();
  });

  it("hides Cancel when the server says the caller cannot cancel", async () => {
    renderTasks(client({ page: { items: [task()], next_before: null, can_cancel: false } }));

    expect(await screen.findByText("Follow up overdue invoice INV-1")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Cancel / })).not.toBeInTheDocument();
  });

  it("turns a 403 into a read-only screen with an explanation", async () => {
    renderTasks(client({ cancel: () => Promise.reject({ status: 403, detail: "Permission denied" }) }));

    fireEvent.click(await screen.findByRole("button", { name: "Cancel Follow up overdue invoice INV-1" }));

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText(/do not have permission to cancel/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Cancel / })).not.toBeInTheDocument();
    expect(within(screen.getByRole("table")).getByText("queued")).toBeInTheDocument();
  });

  it("shows the server's words when a cancel is refused for another reason", async () => {
    renderTasks(client({ cancel: () => Promise.reject({ status: 409, detail: "This task is running." }) }));

    fireEvent.click(await screen.findByRole("button", { name: "Cancel Follow up overdue invoice INV-1" }));

    expect(await screen.findByText("This task is running.")).toBeInTheDocument();
  });

  it("filters by status", async () => {
    const { api } = renderTasks();
    await screen.findByText("Follow up overdue invoice INV-1");

    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "failed" } });

    await waitFor(() =>
      expect(api.get).toHaveBeenLastCalledWith(`/v1/businesses/${BUSINESS}/agent-tasks?limit=50&status=failed`)
    );
  });

  it("pages older tasks with the cursor", async () => {
    const api = client({ page: { items: [task()], next_before: "2026-09-21T14:00:00Z", can_cancel: true } });
    api.get
      .mockResolvedValueOnce({ data: { items: [task()], next_before: "2026-09-21T14:00:00Z", can_cancel: true } })
      .mockResolvedValueOnce({ data: { items: [task({ id: "task-0", title: "Older task" })], next_before: null } });
    renderTasks(api);

    fireEvent.click(await screen.findByRole("button", { name: "Load older tasks" }));
    expect(await screen.findByText("Older task")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load older tasks" })).not.toBeInTheDocument();

    await waitFor(() =>
      expect(api.get).toHaveBeenLastCalledWith(
        `/v1/businesses/${BUSINESS}/agent-tasks?limit=50&before=2026-09-21T14%3A00%3A00Z`
      )
    );
  });

  it("says so when there are no tasks", async () => {
    renderTasks(client({ page: { items: [], next_before: null, can_cancel: true } }));

    expect(await screen.findByText("No agent tasks yet")).toBeInTheDocument();
  });

  it("shows a load error with a retry", async () => {
    const api = client();
    api.get.mockRejectedValueOnce({ status: 500, detail: "Database unavailable" });
    renderTasks(api);

    expect(await screen.findByText("Database unavailable")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Retry loading tasks/ }));
    expect(await screen.findByText("Follow up overdue invoice INV-1")).toBeInTheDocument();
  });

  it("asks for one business in the rollup", () => {
    const api = client();
    renderTasks(api, "all");

    expect(screen.getByText(/Choose one business/)).toBeInTheDocument();
    expect(api.get).not.toHaveBeenCalled();
  });
});
