import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { AuditLog } from "@/components/audit/AuditLog";
import { ApiProblemError } from "@/lib/api";
import { auditExportPath, auditQuery, type AuditEvent, type AuditEventPage } from "@/lib/audit";

const BUSINESS = "11111111-2222-4333-8444-555555555555";
const BASE = `/v1/businesses/${BUSINESS}/audit-events`;

function event(overrides: Partial<AuditEvent> = {}): AuditEvent {
  return {
    id: "e-1",
    sequence: 3,
    occurred_at: "2026-09-01T12:00:00Z",
    actor_type: "user",
    actor_id: "p-1",
    actor_name: "Pat Owner",
    action_key: "invoice.void",
    resource_type: "invoice",
    resource_id: "inv-1",
    risk_level: "high",
    request_id: "req_abc",
    before_state: { status: "posted", total: "100.00" },
    after_state: { status: "void", total: "100.00" },
    metadata: {},
    ...overrides
  };
}

function page(overrides: Partial<AuditEventPage> = {}): AuditEventPage {
  return { events: [event()], next_cursor: null, limit: 50, filters: {}, can_export: false, ...overrides };
}

function client(
  get: (path: string) => AuditEventPage = () => page(),
  overrides: Partial<AmoebaApiClient> = {}
): AmoebaApiClient {
  return {
    get: vi.fn().mockImplementation((path: string) => Promise.resolve({ data: get(path) })),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    upload: vi.fn(),
    downloadBlob: vi.fn().mockResolvedValue({
      blob: new Blob(["sequence\r\n"], { type: "text/csv" }),
      filename: "audit-events.csv",
      contentType: "text/csv"
    }),
    ...overrides
  } as AmoebaApiClient;
}

function renderAudit(api: AmoebaApiClient) {
  render(<AuditLog businessId={BUSINESS} businessLabel="Audit Co" client={api} />);
  return api;
}

describe("AuditLog", () => {
  it("lists events with actor, action and risk under one page heading", async () => {
    renderAudit(client());

    expect(await screen.findByText("invoice.void")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Audit Logs" })).toBeInTheDocument();
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Show only events by Pat Owner" })).toBeInTheDocument();
    expect(screen.getByText("high")).toBeInTheDocument();
  });

  it("names an agent actor the same way as a person", async () => {
    renderAudit(
      client(() =>
        page({ events: [event({ actor_type: "agent", actor_id: "a-1", actor_name: "Gmail Bill Classifier" })] })
      )
    );

    expect(await screen.findByText("Gmail Bill Classifier")).toBeInTheDocument();
    expect(screen.getByText("agent")).toBeInTheDocument();
  });

  it("expands an event to show what changed, field by field", async () => {
    renderAudit(client());

    const toggle = await screen.findByRole("button", { name: /show changes for invoice.void/i });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const detail = document.getElementById("audit-detail-e-1") as HTMLElement;
    expect(within(detail).getByText("posted")).toBeInTheDocument();
    expect(within(detail).getByText("void")).toBeInTheDocument();
    const rows = within(detail).getAllByRole("row");
    const status = rows.find((row) => row.textContent?.startsWith("status"));
    const total = rows.find((row) => row.textContent?.startsWith("total"));
    expect(status).toHaveAttribute("data-changed", "true");
    expect(total).toHaveAttribute("data-changed", "false");
  });

  it("says when an event recorded no state rather than showing an empty table", async () => {
    renderAudit(client(() => page({ events: [event({ before_state: null, after_state: null })] })));

    fireEvent.click(await screen.findByRole("button", { name: /show changes/i }));

    expect(screen.getByText(/recorded no before or after state/i)).toBeInTheDocument();
  });

  it("sends the filters only when applied", async () => {
    const api = renderAudit(client());
    await screen.findByText("invoice.void");
    expect(api.get).toHaveBeenLastCalledWith(`${BASE}?limit=50`);

    fireEvent.change(screen.getByLabelText("Action"), { target: { value: "invoice" } });
    fireEvent.change(screen.getByLabelText("Risk"), { target: { value: "high" } });
    fireEvent.change(screen.getByLabelText("Actor"), { target: { value: "agent" } });
    expect(api.get).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));

    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    const path = (api.get as ReturnType<typeof vi.fn>).mock.calls[1][0] as string;
    const params = new URL(path, "http://x").searchParams;
    expect(params.get("action")).toBe("invoice");
    expect(params.get("risk")).toBe("high");
    expect(params.get("actor_type")).toBe("agent");
  });

  it("makes the chosen 'to' day inclusive", async () => {
    const api = renderAudit(client());
    await screen.findByText("invoice.void");

    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-09-01" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-09-01" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply filters" }));

    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
    const path = (api.get as ReturnType<typeof vi.fn>).mock.calls[1][0] as string;
    const params = new URL(path, "http://x").searchParams;
    const from = new Date(params.get("from") as string).getTime();
    const to = new Date(params.get("to") as string).getTime();
    expect(to - from).toBe(24 * 60 * 60 * 1000);
  });

  it("filters by an actor when their name is clicked, and can drop it again", async () => {
    const api = renderAudit(client());

    fireEvent.click(await screen.findByRole("button", { name: "Show only events by Pat Owner" }));

    await waitFor(() => expect(api.get).toHaveBeenLastCalledWith(`${BASE}?actor=p-1&limit=50`));
    fireEvent.click(screen.getByRole("button", { name: "Stop filtering by Pat Owner" }));
    await waitFor(() => expect(api.get).toHaveBeenLastCalledWith(`${BASE}?limit=50`));
  });

  it("loads older events with the cursor and appends them", async () => {
    const api = renderAudit(
      client((path) =>
        path.includes("before=")
          ? page({ events: [event({ id: "e-0", sequence: 1, action_key: "invoice.create" })] })
          : page({ next_cursor: "3" })
      )
    );

    fireEvent.click(await screen.findByRole("button", { name: "Load more" }));

    expect(await screen.findByText("invoice.create")).toBeInTheDocument();
    expect(screen.getByText("invoice.void")).toBeInTheDocument();
    expect(api.get).toHaveBeenLastCalledWith(`${BASE}?before=3&limit=50`);
    expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
  });

  it("offers no export to someone without audit.export", async () => {
    renderAudit(client());
    await screen.findByText("invoice.void");

    expect(screen.queryByRole("button", { name: /export csv/i })).not.toBeInTheDocument();
  });

  it("exports the applied filters for someone with audit.export", async () => {
    const api = renderAudit(client(() => page({ can_export: true })));

    fireEvent.click(await screen.findByRole("button", { name: /export csv/i }));

    await waitFor(() => expect(api.downloadBlob).toHaveBeenCalledWith(`${BASE}/export.csv`));
    expect(await screen.findByRole("status")).toHaveTextContent("Export downloaded.");
  });

  it("says when the export stopped at the row cap", async () => {
    renderAudit(
      client(() => page({ can_export: true }), {
        downloadBlob: vi.fn().mockResolvedValue({
          blob: new Blob(["sequence\r\n# Truncated: this export stops at 10,000 rows\r\n"]),
          filename: "a.csv",
          contentType: "text/csv"
        })
      })
    );

    fireEvent.click(await screen.findByRole("button", { name: /export csv/i }));

    expect(await screen.findByRole("status")).toHaveTextContent(/row cap/i);
  });

  it("handles a refused export cleanly and withdraws the button", async () => {
    renderAudit(
      client(() => page({ can_export: true }), {
        downloadBlob: vi.fn().mockRejectedValue(
          new ApiProblemError({
            type: "https://amoeba/problems/permission-denied",
            title: "Permission denied",
            status: 403,
            detail: "The active membership does not have the required permission.",
            request_id: "req_1"
          })
        )
      })
    );

    fireEvent.click(await screen.findByRole("button", { name: /export csv/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/audit\.export/);
    expect(screen.queryByRole("button", { name: /export csv/i })).not.toBeInTheDocument();
  });

  it("shows a load failure with a retry", async () => {
    let fail = true;
    const api = client();
    (api.get as ReturnType<typeof vi.fn>).mockImplementation(() =>
      fail ? Promise.reject(new Error("Network down")) : Promise.resolve({ data: page() })
    );
    renderAudit(api);

    expect(await screen.findByRole("alert")).toHaveTextContent("Network down");
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(await screen.findByText("invoice.void")).toBeInTheDocument();
  });

  it("says so when nothing matches", async () => {
    renderAudit(client(() => page({ events: [] })));

    expect(await screen.findByText("No audit events match these filters.")).toBeInTheDocument();
  });
});

describe("audit query helpers", () => {
  it("drops blank filters and encodes the rest", () => {
    expect(auditQuery({ action: " ", risk: "", resource_type: "vendor bill" })).toBe(
      "?resource_type=vendor+bill"
    );
    expect(auditQuery({})).toBe("");
  });

  it("builds the export path with the same filters", () => {
    expect(auditExportPath(BUSINESS, { risk: "high" })).toBe(`${BASE}/export.csv?risk=high`);
  });
});
