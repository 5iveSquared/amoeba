import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import { WorkspaceSearch } from "@/components/WorkspaceSearch";
import { ApiProblemError } from "@/lib/api";
import { formatCost, type AskAnswer } from "@/lib/ask";
import type { SearchResponse } from "@/components/WorkspaceSearch";

const BUSINESS = "11111111-2222-4333-8444-555555555555";

const SEARCH: SearchResponse = {
  query: "acme",
  groups: [
    {
      label: "Customers and vendors",
      view: "customers",
      results: [{ id: "party-1", title: "Acme Software Ltd", subtitle: "organization" }]
    }
  ],
  total: 1,
  per_group_limit: 5
};

function answer(overrides: Partial<AskAnswer> = {}): AskAnswer {
  return {
    conversation_id: "conv-1",
    run_id: "run-1",
    status: "completed",
    answer: "You spent 1,204.50 USD on software in Q3 (Profit and loss, 2026-07-01 to 2026-09-30).",
    citations: [
      { type: "report", id: "profit-loss:2026-07-01:2026-09-30", label: "Profit and loss, 2026-07-01 to 2026-09-30", view: "accounting" },
      { type: "bill", id: "bill-1", label: "BILL-0001", view: "bills" }
    ],
    cost_amount: "0.015000",
    ...overrides
  };
}

function client(overrides: Partial<AmoebaApiClient> = {}): AmoebaApiClient {
  return {
    get: vi.fn().mockResolvedValue({ data: SEARCH }),
    post: vi.fn().mockResolvedValue({ data: answer() }),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    upload: vi.fn(),
    downloadBlob: vi.fn(),
    ...overrides
  } as AmoebaApiClient;
}

function renderSearch(api: AmoebaApiClient = client()) {
  const navigate = vi.fn();
  render(<WorkspaceSearch businessId={BUSINESS} client={api} navigate={navigate} />);
  return { api, navigate, input: screen.getByLabelText("Search this workspace") };
}

function type(input: HTMLElement, value: string) {
  fireEvent.change(input, { target: { value } });
}

describe("Ask Amoeba in the workspace search box", () => {
  it("still shows record matches while typing, without asking", async () => {
    const { api, input, navigate } = renderSearch();
    type(input, "acme");

    fireEvent.click(await screen.findByText("Acme Software Ltd"));

    expect(navigate).toHaveBeenCalledWith("customers", "party-1");
    expect(api.get).toHaveBeenCalledWith(`/v1/businesses/${BUSINESS}/search?q=acme`);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("asks the question on Enter and shows the answer, sources and cost", async () => {
    const { api, input } = renderSearch();
    type(input, "What did we spend on software in Q3?");
    fireEvent.submit(input.closest("form")!);

    expect(await screen.findByText(/You spent 1,204.50 USD/)).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith(`/v1/businesses/${BUSINESS}/ask`, {
      question: "What did we spend on software in Q3?"
    });
    expect(screen.getByText("What did we spend on software in Q3?")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "BILL-0001" })).toBeInTheDocument();
    expect(screen.getByText("Cost $0.015")).toBeInTheDocument();
    // Cleared, so the follow-up can be typed straight away.
    expect(input).toHaveValue("");
  });

  it("asks from the Ask button too", async () => {
    const { api, input } = renderSearch();
    type(input, "Which invoices are overdue?");
    fireEvent.click(screen.getByRole("button", { name: /^ask$/i }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  });

  it("opens a cited record like a search hit, and a report by its screen", async () => {
    const { input, navigate } = renderSearch();
    type(input, "Q3 software?");
    fireEvent.submit(input.closest("form")!);

    fireEvent.click(await screen.findByRole("button", { name: "BILL-0001" }));
    expect(navigate).toHaveBeenCalledWith("bills", "bill-1");

    fireEvent.click(screen.getByRole("button", { name: /Profit and loss, 2026-07-01/ }));
    expect(navigate).toHaveBeenCalledWith("accounting", undefined);
  });

  it("links to the run's trace", async () => {
    const { input, navigate } = renderSearch();
    type(input, "Q3 software?");
    fireEvent.submit(input.closest("form")!);

    fireEvent.click(await screen.findByRole("button", { name: /view trace/i }));
    expect(navigate).toHaveBeenCalledWith("agents/runs", "run-1");
  });

  it("sends a follow-up in the same conversation, and starts fresh on request", async () => {
    const post = vi
      .fn()
      .mockResolvedValueOnce({ data: answer() })
      .mockResolvedValueOnce({ data: answer({ run_id: "run-2", answer: "In Q2 it was 900.00 USD.", citations: [] }) })
      .mockResolvedValueOnce({ data: answer({ conversation_id: "conv-2", run_id: "run-3", answer: "New.", citations: [] }) });
    const { input } = renderSearch(client({ post }));

    type(input, "Q3 software?");
    fireEvent.submit(input.closest("form")!);
    await screen.findByText(/You spent/);

    type(input, "And Q2?");
    fireEvent.submit(input.closest("form")!);
    expect(await screen.findByText("In Q2 it was 900.00 USD.")).toBeInTheDocument();
    expect(post.mock.calls[1][1]).toEqual({ question: "And Q2?", conversation_id: "conv-1" });
    // Both turns stay on screen.
    expect(screen.getByText(/You spent/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /new question/i }));
    type(input, "Something else");
    fireEvent.submit(input.closest("form")!);
    await screen.findByText("New.");
    expect(post.mock.calls[2][1]).toEqual({ question: "Something else" });
  });

  it("shows that it is working while the answer is on its way", async () => {
    let resolve: (value: { data: AskAnswer }) => void = () => undefined;
    const post = vi.fn().mockReturnValue(new Promise((done) => (resolve = done)));
    const { input } = renderSearch(client({ post }));

    type(input, "Which invoices are overdue?");
    fireEvent.submit(input.closest("form")!);

    expect(await screen.findByText(/looking through your records/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^ask$/i })).toBeDisabled();
    resolve({ data: answer({ answer: "None are overdue.", citations: [] }) });
    expect(await screen.findByText("None are overdue.")).toBeInTheDocument();
  });

  it("says plainly when the AI budget is spent", async () => {
    const post = vi.fn().mockRejectedValue(
      new ApiProblemError({
        type: "https://amoeba.dev/problems/ai-budget-exceeded",
        title: "AI budget reached",
        status: 402,
        detail: "This business has spent 50.00 of its 50.00 monthly AI budget. Raise the budget or wait for next month."
      })
    );
    const { input } = renderSearch(client({ post }));

    type(input, "Anything?");
    fireEvent.submit(input.closest("form")!);

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/monthly AI budget reached/i);
    expect(alert).toHaveTextContent(/Raise the budget/);
  });

  it("shows other failures as they come", async () => {
    const post = vi.fn().mockRejectedValue(new Error("Network down."));
    const { input } = renderSearch(client({ post }));

    type(input, "Anything?");
    fireEvent.submit(input.closest("form")!);

    expect(await screen.findByRole("alert")).toHaveTextContent("Network down.");
  });

  it("will not send a question over the length cap", () => {
    const { api, input } = renderSearch();
    type(input, "x".repeat(2001));

    expect(screen.getByText(/up to 2,000 characters/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^ask$/i })).toBeDisabled();
    fireEvent.submit(input.closest("form")!);
    expect(api.post).not.toHaveBeenCalled();
  });

  it("does not ask an empty question", () => {
    const { api, input } = renderSearch();
    fireEvent.submit(input.closest("form")!);
    expect(api.post).not.toHaveBeenCalled();
  });
});

describe("formatCost", () => {
  it("formats money as strings, never through Number", () => {
    expect(formatCost("0.015000")).toBe("$0.015");
    expect(formatCost("1.200000")).toBe("$1.20");
    expect(formatCost("0")).toBe("$0.00");
    expect(formatCost("12.345678")).toBe("$12.345678");
  });
});
