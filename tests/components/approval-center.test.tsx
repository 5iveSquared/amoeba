import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { ApprovalCenter, type ApprovalDetail, type ApprovalItem } from "@/components/approvals/ApprovalCenter";
import { ApiProblemError } from "@/lib/api";

const BUSINESS = "11111111-2222-4333-8444-555555555555";
const BASE = `/v1/businesses/${BUSINESS}/approvals`;
const RUN_ID = "81000000-0000-0000-0000-0000000000a1";

function requestItem(overrides: Partial<ApprovalItem> = {}): ApprovalItem {
  return {
    kind: "approval_request",
    id: "req-1",
    title: "Send invoice",
    summary: "Send invoice INV-0042 for $120.00 to the customer.",
    risk_level: "high",
    status: "pending",
    requested_by: { type: "agent", name: "Collections agent" },
    created_at: "2026-09-19T10:00:00Z",
    expires_at: "2026-09-20T10:00:00Z",
    agent_run_id: RUN_ID,
    ...overrides
  };
}

function proposalItem(overrides: Partial<ApprovalItem> = {}): ApprovalItem {
  return {
    kind: "accounting_proposal",
    id: "prop-1",
    title: "Assign a tax code",
    summary: "This vendor was coded VAT-20 on 3 earlier bills.",
    risk_level: "high",
    status: "pending",
    requested_by: { type: "agent", name: "Accounting agent" },
    created_at: "2026-09-18T10:00:00Z",
    expires_at: "2026-09-25T10:00:00Z",
    agent_run_id: null,
    ...overrides
  };
}

function requestDetail(overrides: Partial<ApprovalDetail> = {}): ApprovalDetail {
  return {
    ...requestItem(),
    action_key: "invoices.send",
    tool_key: "invoices.send",
    input: { invoice_id: "inv-42", to: "customer@example.test" },
    request_preview: { recipient: "billing@customer.test", invoice_number: "INV-0042" },
    can_decide: true,
    blocked_reason: null,
    steps: [],
    decisions: [],
    ...overrides
  };
}

function proposalDetail(overrides: Partial<ApprovalDetail> = {}): ApprovalDetail {
  return {
    ...proposalItem(),
    action_key: "assign_tax_code",
    rationale: "This vendor was coded VAT-20 on 3 earlier bills.",
    preview: {
      tax_code: "VAT-20",
      taxable_amount: "100.00",
      tax_amount: "20.00",
      journal_lines: [{ account_name: "Input Tax", debit: "20.00" }]
    },
    can_decide: true,
    blocked_reason: null,
    ...overrides
  };
}

function client(
  { items = [requestItem(), proposalItem()], details = {} as Record<string, ApprovalDetail> } = {},
  overrides: Partial<AmoebaApiClient> = {}
): AmoebaApiClient {
  const all: Record<string, ApprovalDetail> = {
    "approval_request/req-1": requestDetail(),
    "accounting_proposal/prop-1": proposalDetail(),
    ...details
  };
  return {
    get: vi.fn().mockImplementation((path: string) => {
      if (path.startsWith(`${BASE}?`)) return Promise.resolve({ data: items });
      const key = path.slice(BASE.length + 1);
      if (all[key]) return Promise.resolve({ data: all[key] });
      return Promise.reject(new Error(`unexpected GET ${path}`));
    }),
    post: vi.fn().mockResolvedValue({ data: requestDetail({ status: "approved", can_decide: false }) }),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    upload: vi.fn(),
    downloadBlob: vi.fn(),
    ...overrides
  } as AmoebaApiClient;
}

function renderCenter(api: AmoebaApiClient = client(), navigate = vi.fn()) {
  render(<ApprovalCenter businessId={BUSINESS} businessLabel="Approvals Co" client={api} navigate={navigate} />);
  return { api, navigate };
}

async function open(name: RegExp) {
  fireEvent.click(await screen.findByRole("button", { name }));
  return screen.findByRole("article");
}

describe("ApprovalCenter", () => {
  it("lists agent requests and accounting proposals in one pending queue", async () => {
    const { api } = renderCenter();

    expect(await screen.findByText("Send invoice")).toBeInTheDocument();
    expect(screen.getByText("Assign a tax code")).toBeInTheDocument();
    expect(screen.getByText("Collections agent")).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith(`${BASE}?status=pending&limit=50`);
  });

  it("says so when nothing is waiting", async () => {
    renderCenter(client({ items: [] }));
    expect(await screen.findByText(/nothing is waiting on a decision/i)).toBeInTheDocument();
  });

  it("filters by status", async () => {
    const { api } = renderCenter();
    await screen.findByText("Send invoice");

    fireEvent.click(screen.getByRole("tab", { name: "Rejected" }));

    await waitFor(() => expect(api.get).toHaveBeenCalledWith(`${BASE}?status=rejected&limit=50`));
  });

  it("shows what the agent will do and links to its run", async () => {
    const { navigate } = renderCenter();
    const panel = await open(/send invoice/i);

    expect(within(panel).getByText("customer@example.test")).toBeInTheDocument();
    expect(within(panel).getByText(/the agent's summary/i)).toBeInTheDocument();
    // What the tool checked against the records — for an email, the recipient.
    const checked = within(panel).getByRole("table", { name: "Checked against your records" });
    expect(within(checked).getByText("billing@customer.test")).toBeInTheDocument();

    fireEvent.click(within(panel).getByRole("button", { name: /view agent run/i }));
    expect(navigate).toHaveBeenCalledWith(`/agents/runs/${RUN_ID}`, BUSINESS);
  });

  it("shows a proposal's journal preview with amounts exactly as sent", async () => {
    renderCenter();
    const panel = await open(/assign a tax code/i);

    const journal = within(panel).getByRole("table", { name: /journal lines/i });
    expect(within(journal).getByText("Input Tax")).toBeInTheDocument();
    expect(within(journal).getByText("20.00")).toBeInTheDocument();
    expect(within(panel).getByText("100.00")).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: /view agent run/i })).not.toBeInTheDocument();
  });

  it("approves and reports that the action was carried out", async () => {
    const { api } = renderCenter();
    const panel = await open(/send invoice/i);

    fireEvent.click(within(panel).getByRole("button", { name: "Approve" }));

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(`${BASE}/approval_request/req-1/decision`, { decision: "approved" })
    );
    expect(await screen.findByRole("status")).toHaveTextContent(/approved and carried out/i);
  });

  it("will not reject without a reason", async () => {
    const { api } = renderCenter();
    const panel = await open(/send invoice/i);

    fireEvent.click(within(panel).getByRole("button", { name: "Reject" }));

    expect(await within(panel).findByText(/say why you are rejecting it/i)).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it("sends the reason with a rejection", async () => {
    const post = vi.fn().mockResolvedValue({ data: requestDetail({ status: "rejected", can_decide: false }) });
    const { api } = renderCenter(client({}, { post }));
    const panel = await open(/send invoice/i);

    fireEvent.change(within(panel).getByLabelText(/reason/i), { target: { value: "Customer disputed it" } });
    fireEvent.click(within(panel).getByRole("button", { name: "Reject" }));

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(`${BASE}/approval_request/req-1/decision`, {
        decision: "rejected",
        reason: "Customer disputed it"
      })
    );
    expect(await screen.findByRole("status")).toHaveTextContent(/rejected/i);
  });

  it("decides a proposal through the same decision route", async () => {
    const post = vi.fn().mockResolvedValue({ data: proposalDetail({ status: "approved", can_decide: false }) });
    const { api } = renderCenter(client({}, { post }));
    const panel = await open(/assign a tax code/i);

    fireEvent.click(within(panel).getByRole("button", { name: "Approve" }));

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(`${BASE}/accounting_proposal/prop-1/decision`, { decision: "approved" })
    );
  });

  it("shows the server's reason when a decision is refused, and keeps the item open", async () => {
    const post = vi.fn().mockRejectedValue(
      new ApiProblemError({
        type: "https://api.amoeba.app/problems/approval-execution-failed",
        title: "The approved action failed",
        status: 422,
        detail: "The action could not be carried out, so the approval was not recorded. Nothing changed."
      })
    );
    renderCenter(client({}, { post }));
    const panel = await open(/send invoice/i);

    fireEvent.click(within(panel).getByRole("button", { name: "Approve" }));

    expect(await within(panel).findByRole("alert")).toHaveTextContent(/approval was not recorded/i);
    expect(within(panel).getByRole("button", { name: "Approve" })).toBeEnabled();
  });

  it("explains why someone cannot decide instead of offering buttons", async () => {
    renderCenter(
      client({
        details: {
          "approval_request/req-1": requestDetail({
            can_decide: false,
            blocked_reason: "Approving this needs the 'invoices.send' permission."
          })
        }
      })
    );
    const panel = await open(/send invoice/i);

    expect(within(panel).getByText(/needs the 'invoices.send' permission/i)).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  });

  it("opens the item named in the link", async () => {
    const api = client();
    render(
      <ApprovalCenter
        businessId={BUSINESS}
        client={api}
        navigate={vi.fn()}
        initialItem={{ kind: "accounting_proposal", id: "prop-1" }}
      />
    );

    const panel = await screen.findByRole("article");
    expect(within(panel).getByRole("heading", { name: "Assign a tax code" })).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith(`${BASE}/accounting_proposal/prop-1`);
  });

  it("ignores a link with an unknown kind", async () => {
    const api = client();
    render(<ApprovalCenter businessId={BUSINESS} client={api} navigate={vi.fn()} initialItem={{ kind: "nonsense", id: "x" }} />);

    expect(await screen.findByText(/select an item/i)).toBeInTheDocument();
    expect(api.get).not.toHaveBeenCalledWith(`${BASE}/nonsense/x`);
  });

  it("reports a queue it cannot load", async () => {
    renderCenter(client({}, { get: vi.fn().mockRejectedValue(new Error("Network down")) }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not load approvals: network down/i);
  });
});
