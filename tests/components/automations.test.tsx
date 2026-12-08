import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Automations } from "@/components/automations/Automations";
import type {
  AutomationsClient,
  AutomationsOverview,
  ConnectionHealth,
  EventTrigger,
  PromotedRule,
  ScheduledJob,
  TaskFailure
} from "@/lib/automations";

/**
 * The Automations screen.
 *
 * It was built after this deployment's Gmail sync stopped pulling bills for
 * forty days with 237 messages waiting, because no Cloud Scheduler job had ever
 * existed. So what these tests mostly check is that the screen distinguishes
 * states the old preview collapsed into one comfortable blank: healthy, stale,
 * failing, and never run at all — and that it invents nothing while doing it.
 */

const BUSINESS = "c7f0a6b2-9c1e-4a7f-8f31-1d2b9a4e6c05";

function minutesAgo(minutes: number): string {
  return new Date(Date.now() - minutes * 60_000).toISOString();
}

function job(overrides: Partial<ScheduledJob> = {}): ScheduledJob {
  return {
    key: "gmail_scan_all",
    name: "Gmail inbox sweep",
    description: "Scans every connected mailbox from where the last scan finished.",
    method: "POST",
    path: "/v1/connectors/gmail/scan-all",
    cadence: "Every 15 minutes",
    configured: true,
    mechanism: "external",
    in_app_scheduler: false,
    last_run: {
      started_at: minutesAgo(6),
      finished_at: minutesAgo(5),
      ok: true,
      summary: { scanned: 2, found: 1 },
      error: null,
      duration_seconds: 4
    },
    state: "healthy",
    never_run: false,
    overdue: false,
    overdue_after: "1 hour",
    runs_30d: 96,
    failed_30d: 0,
    recent_failures: [],
    related_view: "/agents/connections",
    ...overrides
  };
}

function trigger(overrides: Partial<EventTrigger> = {}): EventTrigger {
  return {
    key: "invoice_overdue",
    name: "An invoice goes overdue",
    description: "The daily sweep finds posted invoices past their due date.",
    agent_key: "collections",
    last_queued_at: minutesAgo(180),
    queued_30d: 4,
    queued_total: 9,
    never_fired: false,
    related_view: "/invoices",
    ...overrides
  };
}

function rule(overrides: Partial<PromotedRule> = {}): PromotedRule {
  return {
    id: "rule-1",
    pattern_key: "no_tax_code:vendor_bill:acme",
    reason_code: "no_tax_code",
    action: "apply_tax_code",
    active: true,
    approvals_observed: 3,
    applications_count: 7,
    last_applied_at: minutesAgo(1440),
    promoted_at: minutesAgo(20000),
    promoted_by: "Ada Owner",
    revoked_at: null,
    revoked_by: null,
    ...overrides
  };
}

function connection(overrides: Partial<ConnectionHealth> = {}): ConnectionHealth {
  return {
    gmail_address: "books@heartbeat.example",
    is_active: true,
    connected_at: minutesAgo(50000),
    inbox_synced_through: minutesAgo(10),
    stale_seconds: 600,
    state: "synced",
    stale_after_hours: 6,
    watch_expires_at: new Date(Date.now() + 5 * 86_400_000).toISOString(),
    watch_expired: false,
    watch_registered: true,
    ...overrides
  };
}

function overview(overrides: Partial<AutomationsOverview> = {}): AutomationsOverview {
  return {
    generated_at: minutesAgo(0),
    scheduler_configured: true,
    in_app_scheduler: false,
    can_control: false,
    scheduled_jobs: [job()],
    event_triggers: [trigger()],
    task_health: { counts: {}, recent_failures: [] },
    promoted_rules: [],
    connection: null,
    ...overrides
  };
}

/** The state this deployment is actually in: a token, and nothing ever run. */
function neverRunOverview(): AutomationsOverview {
  const names: Array<[string, string]> = [
    ["gmail_scan_all", "Gmail inbox sweep"],
    ["agent_tasks_run", "Agent task runner"],
    ["gmail_send_reminders", "Payment reminders"],
    ["gmail_renew_watches", "Gmail watch renewal"]
  ];
  return overview({
    scheduled_jobs: names.map(([key, name]) =>
      job({
        key,
        name,
        path: `/v1/${key}`,
        last_run: null,
        state: "never_run",
        never_run: true,
        overdue: false,
        runs_30d: 0,
        failed_30d: 0,
        mechanism: "none"
      })
    ),
    event_triggers: [
      trigger({ never_fired: true, last_queued_at: null, queued_30d: 0, queued_total: 0 })
    ]
  });
}

function client(data: AutomationsOverview | null, error?: unknown) {
  const get = vi.fn().mockImplementation((path: string) => {
    if (path.endsWith("/automations")) {
      return error ? Promise.reject(error) : Promise.resolve({ data });
    }
    return Promise.reject(new Error(`unexpected ${path}`));
  });
  return { get } satisfies AutomationsClient;
}

function renderScreen(data: AutomationsOverview | null = overview(), businessId = BUSINESS) {
  const api = client(data);
  const navigate = vi.fn();
  render(
    <Automations
      businessId={businessId}
      businessLabel="Heartbeat Co"
      client={api}
      navigate={navigate}
    />
  );
  return { api, navigate };
}

describe("Automations", () => {
  it("reads the screen for the business and titles itself once", async () => {
    const { api } = renderScreen();

    expect(await screen.findByRole("heading", { level: 1, name: "Automations" })).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith(`/v1/businesses/${BUSINESS}/automations`);
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByText(/Heartbeat Co/)).toBeInTheDocument();
  });

  // ── Never run ──────────────────────────────────────────────────────────────

  it("says a job has never run, and what would make it run", async () => {
    renderScreen(neverRunOverview());

    expect(await screen.findByText("None of these jobs has ever run.")).toBeInTheDocument();
    expect(screen.getAllByText("Never run")).toHaveLength(4);
    // Each card says what creates the thing that is missing, and shows the
    // route to point it at.
    expect(screen.getAllByText(/Create a Cloud Scheduler job for it/)).toHaveLength(4);
    expect(screen.getByText("POST /v1/gmail_scan_all")).toBeInTheDocument();
    // "Never" where a date would be, not a soft blank.
    expect(screen.getAllByText("Never").length).toBeGreaterThan(0);
    expect(screen.getAllByText("None").length).toBeGreaterThan(0);
  });

  it("invents nothing — the old preview's fake library and numbers are gone", async () => {
    renderScreen(neverRunOverview());

    await screen.findByText("None of these jobs has ever run.");
    expect(screen.queryByText(/2h ago/)).not.toBeInTheDocument();
    expect(screen.queryByText("Automation Library")).not.toBeInTheDocument();
    expect(screen.queryByText("Run History")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Run automation/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/Preview · Read-only/)).not.toBeInTheDocument();
  });

  it("counts the never-run jobs when only some of them have never run", async () => {
    const data = neverRunOverview();
    data.scheduled_jobs[0] = job({ key: "gmail_scan_all", name: "Gmail inbox sweep" });

    renderScreen(data);

    expect(await screen.findByText("3 of these jobs has never run.")).toBeInTheDocument();
  });

  // ── Healthy, stale, failing ────────────────────────────────────────────────

  it("shows a healthy job with the counts the run actually recorded", async () => {
    renderScreen();

    expect(await screen.findByText("Running on schedule")).toBeInTheDocument();
    expect(screen.getByText("scanned 2 · found 1")).toBeInTheDocument();
    expect(screen.getByText("Every 15 minutes")).toBeInTheDocument();
    expect(screen.getByText("96")).toBeInTheDocument();
    expect(screen.queryByText("Never run")).not.toBeInTheDocument();
    expect(screen.queryByText("Overdue")).not.toBeInTheDocument();
  });

  it("shows an overdue job as overdue, with the window it missed", async () => {
    renderScreen(
      overview({
        scheduled_jobs: [
          job({
            state: "stale",
            overdue: true,
            last_run: {
              started_at: minutesAgo(200),
              finished_at: minutesAgo(199),
              ok: true,
              summary: { scanned: 1 },
              error: null,
              duration_seconds: 2
            }
          })
        ]
      })
    );

    expect(await screen.findByText("Overdue")).toBeInTheDocument();
    expect(
      screen.getByText(/the last run finished more than 1 hour ago/)
    ).toBeInTheDocument();
    expect(screen.getByText(/has stopped calling it/)).toBeInTheDocument();
    expect(screen.queryByText("Never run")).not.toBeInTheDocument();
  });

  it("shows a failing job with the server's own reason", async () => {
    renderScreen(
      overview({
        scheduled_jobs: [
          job({
            state: "failing",
            failed_30d: 2,
            last_run: {
              started_at: minutesAgo(3),
              finished_at: minutesAgo(2),
              ok: false,
              summary: {},
              error: "Gmail returned 401 for books@heartbeat.example",
              duration_seconds: 1
            },
            recent_failures: [
              {
                started_at: minutesAgo(2),
                finished_at: minutesAgo(2),
                ok: false,
                summary: {},
                error: "Gmail returned 401 for books@heartbeat.example",
                duration_seconds: 1
              },
              {
                started_at: minutesAgo(90),
                finished_at: minutesAgo(90),
                ok: false,
                summary: {},
                error: "Connection reset",
                duration_seconds: 1
              }
            ]
          })
        ]
      })
    );

    expect(await screen.findByText("Last run failed")).toBeInTheDocument();
    expect(
      screen.getByText(/Last run failed: Gmail returned 401 for books@heartbeat\.example/)
    ).toBeInTheDocument();
    expect(screen.getByText("2 recent failures")).toBeInTheDocument();
    expect(screen.getByText(/Connection reset/)).toBeInTheDocument();
  });

  it("reports a run that started and never finished without calling it a success", async () => {
    renderScreen(
      overview({
        scheduled_jobs: [
          job({
            state: "running",
            last_run: {
              started_at: minutesAgo(2),
              finished_at: null,
              ok: null,
              summary: {},
              error: null,
              duration_seconds: null
            }
          })
        ]
      })
    );

    expect(await screen.findByText("In progress")).toBeInTheDocument();
    expect(screen.getByText(/never finished/)).toBeInTheDocument();
  });

  it("leads with the missing scheduler token when the deployment has none", async () => {
    renderScreen(
      overview({
        scheduler_configured: false,
        scheduled_jobs: [job({ configured: false, last_run: null, state: "never_run", never_run: true })]
      })
    );

    expect(
      await screen.findByText(/no scheduler token, so none of these jobs can run/)
    ).toBeInTheDocument();
    expect(screen.getByText(/AMOEBA_GOOGLE_SCHEDULER_TOKEN/)).toBeInTheDocument();
  });

  // ── Which mechanism is driving ─────────────────────────────────────────────

  it("says what drove a job's last run", async () => {
    renderScreen();

    expect(
      await screen.findByText(/Last run was driven by a call from outside Amoeba/)
    ).toBeInTheDocument();
  });

  it("says when the in-app scheduler is the thing driving a job", async () => {
    renderScreen(
      overview({
        in_app_scheduler: true,
        scheduled_jobs: [job({ mechanism: "in_app", in_app_scheduler: true })]
      })
    );

    expect(
      await screen.findByText(/Last run was driven by Amoeba’s in-app scheduler/)
    ).toBeInTheDocument();
    expect(screen.getByText(/This deployment runs the schedule itself/)).toBeInTheDocument();
  });

  it("does not call a job healthy because the in-app scheduler is switched on", async () => {
    // The distinction the whole screen exists for, in its newest form: a
    // switch being on is not a run, and this is the combination that means the
    // loop is not actually ticking here.
    const data = neverRunOverview();
    data.in_app_scheduler = true;
    data.scheduled_jobs = data.scheduled_jobs.map((entry) => ({
      ...entry,
      in_app_scheduler: true
    }));
    renderScreen(data);

    expect(await screen.findByText("None of these jobs has ever run.")).toBeInTheDocument();
    expect(screen.getAllByText("Never run")).toHaveLength(4);
    expect(screen.queryByText("Running on schedule")).toBeNull();
    expect(
      screen.getAllByText(/in-app scheduler is switched on for this deployment, and has still never recorded a run/)
    ).toHaveLength(4);
    // And the advice is the one that fits the mechanism: a Cloud Scheduler job
    // is not what is missing here.
    expect(screen.getByText(/this process is not ticking/)).toBeInTheDocument();
    expect(screen.queryByText(/Each job below needs a\s+Cloud Scheduler job of its own/)).toBeNull();
  });

  it("does not raise the missing-token alarm when nothing external needs to call in", async () => {
    // The token authenticates callers from outside. With the schedule running
    // in-process there is nothing to authenticate, so the red banner would be
    // telling a self-hoster to fix something that is not broken.
    renderScreen(
      overview({
        scheduler_configured: false,
        in_app_scheduler: true,
        scheduled_jobs: [job({ configured: false, mechanism: "in_app", in_app_scheduler: true })]
      })
    );

    expect(await screen.findByText(/This deployment runs the schedule itself/)).toBeInTheDocument();
    expect(screen.queryByText(/no scheduler token, so none of these jobs can run/)).toBeNull();
  });

  it("tells a deployment that waits to be called that it is waiting", async () => {
    renderScreen();

    expect(await screen.findByText(/This deployment waits to be called/)).toBeInTheDocument();
  });

  // ── Event triggers ─────────────────────────────────────────────────────────

  it("distinguishes a trigger that has fired from one that never has", async () => {
    renderScreen(
      overview({
        event_triggers: [
          trigger(),
          trigger({
            key: "month_end",
            name: "A month ends",
            agent_key: "month_end_close",
            last_queued_at: null,
            queued_30d: 0,
            queued_total: 0,
            never_fired: true
          })
        ]
      })
    );

    expect(await screen.findByText("An invoice goes overdue")).toBeInTheDocument();
    expect(screen.getByText("Never fired")).toBeInTheDocument();
    expect(screen.getByText("4")).toBeInTheDocument();
    expect(screen.getByText("3h ago")).toBeInTheDocument();
    expect(screen.getByText(/is not broken/)).toBeInTheDocument();
  });

  // ── Task health ────────────────────────────────────────────────────────────

  it("shows the task queue's failures with their reasons, skipped included", async () => {
    const failures: TaskFailure[] = [
      {
        id: "t1",
        agent_key: "collections",
        agent_name: "Collections",
        title: "Follow up overdue invoice INV-7",
        status: "failed",
        attempts: 4,
        reason: "The model refused: budget exceeded",
        at: minutesAgo(30)
      },
      {
        id: "t2",
        agent_key: "month_end_close",
        agent_name: null,
        title: "Close the books for August 2026",
        status: "skipped",
        attempts: 0,
        reason: "No agent is registered for month_end_close",
        at: minutesAgo(120)
      }
    ];

    renderScreen(
      overview({
        task_health: {
          counts: { queued: 3, waiting: 1, failed: 1, skipped: 1, completed: 12, running: 0, cancelled: 0 },
          recent_failures: failures
        }
      })
    );

    expect(await screen.findByText("The model refused: budget exceeded")).toBeInTheDocument();
    expect(screen.getByText("No agent is registered for month_end_close")).toBeInTheDocument();
    // Twice each: once as the count's label, once as the failing row's status.
    expect(screen.getAllByText("failed")).toHaveLength(2);
    expect(screen.getAllByText("skipped")).toHaveLength(2);
    // A task whose agent does not exist shows the key, not a blank.
    expect(screen.getByText("month_end_close")).toBeInTheDocument();
  });

  it("says plainly when nothing has failed and nothing has completed", async () => {
    renderScreen(
      overview({
        task_health: { counts: { queued: 0, waiting: 0, failed: 0, skipped: 0, completed: 0 }, recent_failures: [] }
      })
    );

    expect(
      await screen.findByText(/No failed or skipped tasks\. No task has completed yet either\./)
    ).toBeInTheDocument();
  });

  // ── Promoted rules ─────────────────────────────────────────────────────────

  it("names who authorised each promoted rule, and flags one never used", async () => {
    renderScreen(
      overview({
        promoted_rules: [
          rule(),
          rule({
            id: "rule-2",
            pattern_key: "no_tax_code:vendor_bill:unused",
            applications_count: 0,
            last_applied_at: null
          })
        ]
      })
    );

    expect(await screen.findAllByText("Ada Owner")).toHaveLength(2);
    expect(screen.getByText("7")).toBeInTheDocument();
    expect(screen.getAllByText("Never")).toHaveLength(2);
    expect(screen.getByText(/2 of 2 still active/)).toBeInTheDocument();
  });

  it("says nothing has been promoted rather than showing an empty table", async () => {
    renderScreen();
    expect(
      await screen.findByText(/No rules have been promoted in this business/)
    ).toBeInTheDocument();
  });

  // ── Connection health ──────────────────────────────────────────────────────

  it("shows a healthy mailbox as syncing", async () => {
    renderScreen(overview({ connection: connection() }));

    expect(await screen.findByText("books@heartbeat.example")).toBeInTheDocument();
    expect(screen.getByText("Syncing")).toBeInTheDocument();
    expect(screen.queryByText(/has not moved in over/)).not.toBeInTheDocument();
  });

  it("shows a stalled mailbox, and an expired push watch, as the problems they are", async () => {
    renderScreen(
      overview({
        connection: connection({
          state: "stale",
          inbox_synced_through: minutesAgo(40 * 24 * 60),
          stale_seconds: 40 * 24 * 3600,
          watch_expires_at: minutesAgo(30 * 24 * 60),
          watch_expired: true
        })
      })
    );

    expect(await screen.findByText("Sync stalled")).toBeInTheDocument();
    expect(screen.getByText(/has not moved in over 6 hours/)).toBeInTheDocument();
    expect(screen.getByText(/push watch has expired/)).toBeInTheDocument();
  });

  it("says a mailbox has never synced, and that no watch was ever registered", async () => {
    renderScreen(
      overview({
        connection: connection({
          state: "never_synced",
          inbox_synced_through: null,
          stale_seconds: null,
          watch_expires_at: null,
          watch_expired: false,
          watch_registered: false
        })
      })
    );

    expect(await screen.findByText("Never synced")).toBeInTheDocument();
    expect(screen.getByText("Never registered")).toBeInTheDocument();
    expect(screen.getByText(/No scan has ever completed for this mailbox/)).toBeInTheDocument();
    expect(screen.getByText(/never notified Amoeba about new mail/)).toBeInTheDocument();
    // Push itself is configured here, so the answer is a job that runs daily
    // rather than a setting somebody has to go and enter.
    expect(screen.getByText(/renewal job arms it/)).toBeInTheDocument();
    expect(screen.queryByText(/no Gmail push topic/)).not.toBeInTheDocument();
  });

  it("separates a deployment with no push topic from a mailbox nobody armed", async () => {
    renderScreen(
      overview({
        connection: connection({
          push_configured: false,
          watch_expires_at: null,
          watch_expired: false,
          watch_registered: false
        })
      })
    );

    expect(await screen.findByText("Not set up for this deployment")).toBeInTheDocument();
    // Settings → Setup, because this is the one of the three that no job can
    // fix by itself. (The scheduler blurb above names the same screen, hence
    // the assertion on this paragraph rather than on the document.)
    expect(screen.getByText(/no Gmail push topic/)).toHaveTextContent("Settings → Setup");
    // Not the other two sentences: nothing here is waiting on a job.
    expect(screen.queryByText(/never notified Amoeba about new mail/)).not.toBeInTheDocument();
    expect(screen.queryByText(/push watch has expired/)).not.toBeInTheDocument();
  });

  it("says nothing about push when an older server did not mention it", async () => {
    renderScreen(overview({ connection: connection() }));

    expect(await screen.findByText("books@heartbeat.example")).toBeInTheDocument();
    expect(screen.queryByText(/no Gmail push topic/)).not.toBeInTheDocument();
    expect(screen.queryByText("Not set up for this deployment")).not.toBeInTheDocument();
  });

  it("says there is no mailbox rather than rendering an empty one", async () => {
    renderScreen();
    expect(await screen.findByText(/No Gmail account is connected/)).toBeInTheDocument();
  });

  // ── Links and plumbing ─────────────────────────────────────────────────────

  it("links to the screens that can act on each problem", async () => {
    const { navigate } = renderScreen(
      overview({
        task_health: { counts: { failed: 1 }, recent_failures: [] },
        promoted_rules: [rule()]
      })
    );

    const connections = await screen.findAllByRole("button", { name: "Connections" });
    fireEvent.click(connections[0]);
    expect(navigate).toHaveBeenCalledWith("/agents/connections", BUSINESS);

    fireEvent.click(screen.getAllByRole("button", { name: "Agent tasks" })[0]);
    expect(navigate).toHaveBeenCalledWith("/agents/tasks", BUSINESS);

    fireEvent.click(screen.getByRole("button", { name: "Approvals" }));
    expect(navigate).toHaveBeenCalledWith("/approvals", BUSINESS);
  });

  it("shows the server's error and retries", async () => {
    const api = client(null, { detail: "The automations read model is down." });
    const navigate = vi.fn();
    render(
      <Automations businessId={BUSINESS} businessLabel="Heartbeat Co" client={api} navigate={navigate} />
    );

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("The automations read model is down.")).toBeInTheDocument();

    api.get.mockResolvedValueOnce({ data: overview() });
    fireEvent.click(screen.getByRole("button", { name: /Retry/ }));

    expect(await screen.findByText("Running on schedule")).toBeInTheDocument();
  });

  it("asks for one business when the switcher is on all of them", async () => {
    const { api } = renderScreen(overview(), "all");

    expect(
      await screen.findByText(/Automation is reported per business/)
    ).toBeInTheDocument();
    expect(api.get).not.toHaveBeenCalled();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  });
});

describe("Automations scheduled job controls", () => {
  const REMINDERS = "gmail_send_reminders";
  const CHANGER_ID = "5b1f0c1e-8a52-4a39-9d57-2f6f0f1d7c11";

  function controlled(jobs: ScheduledJob[], canControl = true) {
    return overview({ can_control: canControl, scheduled_jobs: jobs });
  }

  function controlClient(
    first: AutomationsOverview,
    after: AutomationsOverview = first,
    extra: { patch?: unknown; post?: unknown } = {}
  ) {
    let reads = 0;
    const get = vi.fn().mockImplementation(() => Promise.resolve({ data: reads++ === 0 ? first : after }));
    const patch = vi.fn().mockImplementation(() =>
      Promise.resolve({
        data: { job_key: "x", enabled: false, version: 1, changed_at: null, changed_by: null }
      })
    );
    const post = vi.fn().mockResolvedValue({ data: { ran: true, summary: { scanned: 3 }, result: {} } });
    const api = { get, patch, post, ...extra } as unknown as AutomationsClient & {
      get: typeof get;
      patch: typeof patch;
      post: typeof post;
    };
    render(
      <Automations businessId={BUSINESS} businessLabel="Heartbeat Co" client={api} navigate={vi.fn()} />
    );
    return api;
  }

  const wouldSend = {
    item_id: "ar:7d3c",
    business_id: BUSINESS,
    business_name: "Heartbeat Co",
    kind: "ar",
    document_number: "INV-0042",
    recipient: "pat@customer.example",
    sender: "books@heartbeat.example",
    to_own_mailbox: false,
    amount_due: "120.50",
    currency: "EUR",
    due_date: "2026-10-01"
  };
  const otherBusinessBill = {
    item_id: "ap:91aa",
    business_id: "other-business",
    business_name: "Second Shop",
    kind: "ap",
    document_number: null,
    recipient: "owner@second.example",
    sender: "owner@second.example",
    to_own_mailbox: true,
    amount_due: null,
    currency: "USD",
    due_date: null
  };

  it("renders a switch that reflects the job and turns it off on click, then re-reads", async () => {
    const off = job({ enabled: false, version: 1, state: "paused", changed_at: minutesAgo(30), changed_by: CHANGER_ID, changed_by_name: "Ada Owner" });
    const api = controlClient(controlled([job({ enabled: true, version: 0 })]), controlled([off]));

    const toggle = await screen.findByRole("switch");
    expect(toggle).toHaveAttribute("aria-checked", "true");
    fireEvent.click(toggle);

    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith("/v1/scheduled-jobs/gmail_scan_all", {
        enabled: false,
        expected_version: 0
      })
    );
    await waitFor(() => expect(screen.getByRole("switch")).toHaveAttribute("aria-checked", "false"));
    expect(api.get).toHaveBeenCalledTimes(2);
    expect(screen.getByText(/Paused since .* by Ada Owner/)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain(CHANGER_ID);
  });

  it("falls back gracefully when nobody is recorded as having paused it", async () => {
    controlClient(controlled([job({ enabled: false, version: 1, state: "paused", changed_at: minutesAgo(30), changed_by: CHANGER_ID, changed_by_name: null })]));

    const line = await screen.findByText(/^Paused since/);
    expect(line.textContent).toMatch(/^Paused since [^.]*\. Nothing will run it/);
    expect(line.textContent).not.toMatch(/ by /);
    expect(document.body.textContent).not.toContain(CHANGER_ID);
  });

  it("asks before switching payment reminders on, and only then switches", async () => {
    const api = controlClient(controlled([job({ key: REMINDERS, name: "Payment reminders", enabled: false, version: 2, state: "paused" })]));

    fireEvent.click(await screen.findByRole("switch"));
    expect(api.patch).not.toHaveBeenCalled();
    const dialog = screen.getByRole("alertdialog");
    expect(within(dialog).getByText(/next run, which can be within a minute/)).toBeInTheDocument();
    // Held until the preview has been read.
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Turn on" })).toBeEnabled());

    fireEvent.click(within(dialog).getByRole("button", { name: "Turn on" }));
    await waitFor(() =>
      expect(api.patch).toHaveBeenCalledWith("/v1/scheduled-jobs/gmail_send_reminders", {
        enabled: true,
        expected_version: 2
      })
    );
  });

  it("shows who would be emailed inside the turn-on question, before anything is switched", async () => {
    const api = controlClient(controlled([job({ key: REMINDERS, name: "Payment reminders", enabled: false, version: 2, state: "paused" })]));
    api.post.mockResolvedValueOnce({
      data: { preview: true, would_send: [wouldSend, otherBusinessBill], preview_token: "tok" }
    });

    fireEvent.click(await screen.findByRole("switch"));

    const dialog = screen.getByRole("alertdialog", { name: "Turn on payment reminders" });
    // The preview is read while the job is still off; nothing is sent by it.
    expect(api.post).toHaveBeenCalledWith("/v1/scheduled-jobs/gmail_send_reminders/run", {});
    expect(await within(dialog).findByText(/pat@customer\.example/)).toBeInTheDocument();
    expect(within(dialog).getByText("Heartbeat Co")).toBeInTheDocument();
    expect(within(dialog).getByText("Second Shop")).toBeInTheDocument();
    expect(api.patch).not.toHaveBeenCalled();

    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Turn on" })).toBeEnabled());
    fireEvent.click(within(dialog).getByRole("button", { name: "Turn on" }));
    await waitFor(() => expect(api.patch).toHaveBeenCalled());
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("does not ask when switching reminders off", async () => {
    const api = controlClient(controlled([job({ key: REMINDERS, name: "Payment reminders", enabled: true, version: 1 })]));

    fireEvent.click(await screen.findByRole("switch"));
    await waitFor(() => expect(api.patch).toHaveBeenCalled());
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("disables Run now while the job is off or running", async () => {
    controlClient(
      controlled([
        job({ key: "a_off", name: "Off job", enabled: false, state: "paused" }),
        job({ key: "b_run", name: "Running job", state: "running" }),
        job({ key: "c_ok", name: "Ready job" })
      ])
    );

    expect(await screen.findByRole("button", { name: "Run Off job now" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Run Running job now" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Run Ready job now" })).toBeEnabled();
  });

  it("runs a job and refreshes the row", async () => {
    const api = controlClient(controlled([job()]));

    fireEvent.click(await screen.findByRole("button", { name: "Run Gmail inbox sweep now" }));

    await waitFor(() => expect(api.post).toHaveBeenCalledWith("/v1/scheduled-jobs/gmail_scan_all/run", {}));
    expect(await screen.findByText(/Ran just now: scanned 3/)).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledTimes(2);
  });

  it("shows who would be emailed and sends only after confirm, quoting the preview", async () => {
    const api = controlClient(controlled([job({ key: REMINDERS, name: "Payment reminders" })]));
    api.post.mockResolvedValueOnce({
      data: { preview: true, would_send: [wouldSend], preview_token: "tok-1" }
    });

    fireEvent.click(await screen.findByRole("button", { name: "Run Payment reminders now" }));

    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText(/pat@customer\.example/)).toBeInTheDocument();
    expect(within(dialog).getByText(/INV-0042, 120\.50 EUR, due 2026-10-01/)).toBeInTheDocument();
    expect(within(dialog).getByText("Heartbeat Co")).toBeInTheDocument();
    expect(within(dialog).getByText(/from books@heartbeat\.example/)).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(api.post).toHaveBeenLastCalledWith("/v1/scheduled-jobs/gmail_send_reminders/run", {});

    fireEvent.click(within(dialog).getByRole("button", { name: /Send this reminder/ }));
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
    expect(api.post).toHaveBeenLastCalledWith("/v1/scheduled-jobs/gmail_send_reminders/run", {
      confirm: true,
      preview_token: "tok-1"
    });
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });

  it("groups the preview by business and says a bill reminder goes to the business's own mailbox", async () => {
    const api = controlClient(controlled([job({ key: REMINDERS, name: "Payment reminders" })]));
    api.post.mockResolvedValueOnce({
      data: { preview: true, would_send: [wouldSend, otherBusinessBill], preview_token: "tok-2" }
    });

    fireEvent.click(await screen.findByRole("button", { name: "Run Payment reminders now" }));

    const dialog = await screen.findByRole("alertdialog");
    const groups = within(dialog).getAllByRole("group");
    expect(groups.map((group) => group.getAttribute("aria-label"))).toEqual(["Heartbeat Co", "Second Shop"]);
    const bill = within(groups[1]).getByRole("listitem");
    expect(bill.textContent).toMatch(/own mailbox/);
    // No number and no amount: a dash each, never a dangling currency.
    expect(bill.textContent).toContain("—, —");
    expect(bill.textContent).not.toMatch(/—,? USD|null|undefined/);
  });

  it("sends nothing when the preview is cancelled", async () => {
    const api = controlClient(controlled([job({ key: REMINDERS, name: "Payment reminders" })]));
    api.post.mockResolvedValueOnce({ data: { preview: true, would_send: [wouldSend] } });

    fireEvent.click(await screen.findByRole("button", { name: "Run Payment reminders now" }));
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Cancel" }));

    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("is read-only when the caller cannot control jobs", async () => {
    const api = controlClient(controlled([job()], false));

    const toggle = await screen.findByRole("switch");
    expect(toggle).toBeDisabled();
    expect(screen.getByRole("button", { name: "Run Gmail inbox sweep now" })).toBeDisabled();
    fireEvent.click(toggle);
    expect(api.patch).not.toHaveBeenCalled();
  });

  it("treats an absent can_control as read-only", async () => {
    const data = controlled([job()]) as Partial<AutomationsOverview>;
    delete data.can_control;
    controlClient(data as AutomationsOverview);

    expect(await screen.findByRole("switch")).toBeDisabled();
  });

  it("shows the server's detail inline on a 409", async () => {
    const api = controlClient(controlled([job()]));
    api.post.mockRejectedValueOnce({ status: 409, detail: "Gmail inbox sweep is switched off." });

    fireEvent.click(await screen.findByRole("button", { name: "Run Gmail inbox sweep now" }));

    expect(await screen.findByText("Gmail inbox sweep is switched off.")).toBeInTheDocument();
  });

  it("shows a version conflict on the switch inline", async () => {
    const api = controlClient(controlled([job()]));
    api.patch.mockRejectedValueOnce({ status: 409, detail: "Someone else changed this job." });

    fireEvent.click(await screen.findByRole("switch"));

    expect(await screen.findByText("Someone else changed this job.")).toBeInTheDocument();
  });

  it("re-reads after a version conflict so the retry quotes the new version", async () => {
    const api = controlClient(
      controlled([job({ enabled: true, version: 0 })]),
      controlled([job({ enabled: true, version: 1 })])
    );
    api.patch.mockRejectedValueOnce({ status: 409, detail: "Someone else changed this job." });

    fireEvent.click(await screen.findByRole("switch"));
    expect(await screen.findByText("Someone else changed this job.")).toBeInTheDocument();
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));

    fireEvent.click(screen.getByRole("switch"));
    await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(2));
    expect(api.patch).toHaveBeenLastCalledWith("/v1/scheduled-jobs/gmail_scan_all", {
      enabled: false,
      expected_version: 1
    });
  });

  it("labels a manual run", async () => {
    controlClient(controlled([job({ mechanism: "manual" })]));

    expect(await screen.findByText(/someone pressing Run now/)).toBeInTheDocument();
  });
});
