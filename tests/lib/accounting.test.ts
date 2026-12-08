import { describe, expect, it, vi } from "vitest";
import { ApiHttpError, ApiProblemError, createApiClient } from "@/lib/api";
import {
  AccountingProblemError,
  accountingProblemSlug,
  approveProposal,
  createAccountingApi,
  isAccountingProblem,
  listPromotionCandidates,
  listProposals,
  listReviewItems,
  listRules,
  listTaxPeriods,
  lockTaxPeriod,
  problemSlug,
  promoteRule,
  rejectProposal,
  revokeRule,
  runAccountingAgent,
  unlockTaxPeriod,
  type Proposal,
  type Rule,
  type TaxPeriod
} from "@/lib/accounting";

const BUSINESS_ID = "business-1";
const API_URL = "https://api.example.test";

/** A real client over a mocked fetch, so URL, method, envelope and errors are all exercised. */
function clientWith(fetcher: ReturnType<typeof vi.fn>) {
  return createApiClient({
    apiUrl: API_URL,
    getSession: async () => ({ access_token: "supabase-access-token" }),
    fetcher,
    createRequestId: () => "req-client-accounting"
  });
}

function jsonFetch(data: unknown, status = 200) {
  return vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ data }), {
      status,
      headers: { "content-type": "application/json" }
    })
  );
}

function problemFetch(
  {
    slug,
    title,
    detail,
    status = 409
  }: { slug: string; title: string; detail: string; status?: number }
) {
  return vi.fn().mockResolvedValue(
    new Response(
      JSON.stringify({
        type: `https://api.amoeba.app/problems/${slug}`,
        title,
        status,
        detail,
        request_id: "req-server-accounting"
      }),
      { status, headers: { "content-type": "application/problem+json" } }
    )
  );
}

const TAX_PERIOD: TaxPeriod = {
  id: "period-1",
  period_code: "2026-Q1",
  tax_year: 2026,
  starts_on: "2026-01-01",
  ends_on: "2026-03-31",
  status: "open",
  basis: "accrual",
  created_at: "2026-01-01T00:00:00Z"
};

const PROPOSAL: Proposal = {
  id: "proposal-1",
  review_item_id: "review-1",
  source_type: "vendor_bill",
  source_id: "bill-1",
  action: "assign_tax_code",
  parameters: { tax_code_id: "tax-code-1" },
  rationale: "Every other bill from this vendor uses the standard rate.",
  preview: { lines: [] },
  confidence: "0.92",
  origin: "agent",
  status: "pending",
  expires_at: "2026-08-31T00:00:00Z",
  is_expired: false,
  created_at: "2026-08-24T00:00:00Z"
};

const RULE: Rule = {
  id: "rule-1",
  pattern_key: "no_tax_code:vendor-1",
  reason_code: "no_tax_code",
  action: "assign_tax_code",
  parameters: { tax_code_id: "tax-code-1" },
  approvals_observed: 3,
  promoted_at: "2026-08-24T00:00:00Z",
  active: true,
  applications_count: 0,
  created_at: "2026-08-24T00:00:00Z"
};

/** The URL and init the mocked fetch was called with. */
function callOf(fetcher: ReturnType<typeof vi.fn>): [string, RequestInit] {
  return fetcher.mock.calls[0] as [string, RequestInit];
}

describe("accounting routes", () => {
  it("lists tax periods and unwraps the data envelope", async () => {
    const fetcher = jsonFetch([TAX_PERIOD]);

    await expect(listTaxPeriods(clientWith(fetcher), BUSINESS_ID)).resolves.toEqual([TAX_PERIOD]);

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${API_URL}/v1/businesses/business-1/tax-periods`);
    expect(init.method).toBe("GET");
  });

  it("locks and unlocks a period with an empty POST body", async () => {
    const lockFetch = jsonFetch({ ...TAX_PERIOD, status: "locked", locked_at: "2026-08-24T10:00:00Z" });
    await expect(lockTaxPeriod(clientWith(lockFetch), BUSINESS_ID, "period-1")).resolves.toMatchObject({
      status: "locked"
    });
    const [lockUrl, lockInit] = callOf(lockFetch);
    expect(lockUrl).toBe(`${API_URL}/v1/businesses/business-1/tax-periods/period-1/lock`);
    expect(lockInit.method).toBe("POST");
    expect(lockInit.body).toBe("{}");

    const unlockFetch = jsonFetch(TAX_PERIOD);
    await expect(unlockTaxPeriod(clientWith(unlockFetch), BUSINESS_ID, "period-1")).resolves.toEqual(
      TAX_PERIOD
    );
    const [unlockUrl, unlockInit] = callOf(unlockFetch);
    expect(unlockUrl).toBe(`${API_URL}/v1/businesses/business-1/tax-periods/period-1/unlock`);
    expect(unlockInit.method).toBe("POST");
  });

  it("lists review items, defaulting to the open queue", async () => {
    const fetcher = jsonFetch([]);

    await listReviewItems(clientWith(fetcher), BUSINESS_ID);

    expect(callOf(fetcher)[0]).toBe(
      `${API_URL}/v1/businesses/business-1/accounting/review-items?status=open`
    );
  });

  it("passes an explicit review item status through", async () => {
    const fetcher = jsonFetch([]);

    await listReviewItems(clientWith(fetcher), BUSINESS_ID, "resolved");

    expect(callOf(fetcher)[0]).toContain("status=resolved");
  });

  it("runs the agent and returns the pending proposals it drafted", async () => {
    const fetcher = jsonFetch([PROPOSAL]);

    await expect(runAccountingAgent(clientWith(fetcher), BUSINESS_ID)).resolves.toEqual([PROPOSAL]);

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${API_URL}/v1/businesses/business-1/accounting/agent/run`);
    expect(init.method).toBe("POST");
  });

  it("lists proposals, defaulting to pending", async () => {
    const fetcher = jsonFetch([PROPOSAL]);

    await listProposals(clientWith(fetcher), BUSINESS_ID);

    expect(callOf(fetcher)[0]).toBe(
      `${API_URL}/v1/businesses/business-1/accounting/proposals?status=pending`
    );
  });

  it("approves a proposal, sending a note only when one was given", async () => {
    const withNote = jsonFetch({ ...PROPOSAL, status: "approved", decision_note: "Checked the invoice." });
    await expect(
      approveProposal(clientWith(withNote), BUSINESS_ID, "proposal-1", "Checked the invoice.")
    ).resolves.toMatchObject({ status: "approved" });
    const [url, init] = callOf(withNote);
    expect(url).toBe(`${API_URL}/v1/businesses/business-1/accounting/proposals/proposal-1/approve`);
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ note: "Checked the invoice." }));

    const withoutNote = jsonFetch({ ...PROPOSAL, status: "approved" });
    await approveProposal(clientWith(withoutNote), BUSINESS_ID, "proposal-1");
    expect(callOf(withoutNote)[1].body).toBe("{}");
  });

  it("rejects a proposal", async () => {
    const fetcher = jsonFetch({ ...PROPOSAL, status: "rejected" });

    await expect(
      rejectProposal(clientWith(fetcher), BUSINESS_ID, "proposal-1", "Wrong vendor.")
    ).resolves.toMatchObject({ status: "rejected" });

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${API_URL}/v1/businesses/business-1/accounting/proposals/proposal-1/reject`);
    expect(init.body).toBe(JSON.stringify({ note: "Wrong vendor." }));
  });

  it("lists promotion candidates and rules", async () => {
    const candidates = jsonFetch([
      { pattern_key: "no_tax_code:vendor-1", approvals: 3, action: "assign_tax_code" }
    ]);
    await expect(listPromotionCandidates(clientWith(candidates), BUSINESS_ID)).resolves.toHaveLength(1);
    expect(callOf(candidates)[0]).toBe(
      `${API_URL}/v1/businesses/business-1/accounting/rules/candidates`
    );

    const rules = jsonFetch([RULE]);
    await expect(listRules(clientWith(rules), BUSINESS_ID)).resolves.toEqual([RULE]);
    expect(callOf(rules)[0]).toBe(`${API_URL}/v1/businesses/business-1/accounting/rules`);
    expect(callOf(rules)[1].method).toBe("GET");
  });

  it("promotes a rule by pattern key", async () => {
    const fetcher = jsonFetch(RULE, 201);

    await expect(promoteRule(clientWith(fetcher), BUSINESS_ID, "no_tax_code:vendor-1")).resolves.toEqual(
      RULE
    );

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${API_URL}/v1/businesses/business-1/accounting/rules`);
    expect(init.method).toBe("POST");
    expect(init.body).toBe(JSON.stringify({ pattern_key: "no_tax_code:vendor-1" }));
  });

  it("revokes a rule", async () => {
    const fetcher = jsonFetch({ ...RULE, active: false, revoked_at: "2026-08-24T12:00:00Z" });

    await expect(revokeRule(clientWith(fetcher), BUSINESS_ID, "rule-1")).resolves.toMatchObject({
      active: false
    });

    const [url, init] = callOf(fetcher);
    expect(url).toBe(`${API_URL}/v1/businesses/business-1/accounting/rules/rule-1/revoke`);
    expect(init.method).toBe("POST");
  });

  it("sends the Supabase bearer token on accounting calls", async () => {
    const fetcher = jsonFetch([]);

    await listRules(clientWith(fetcher), BUSINESS_ID);

    expect(callOf(fetcher)[1].headers).toMatchObject({
      Authorization: "Bearer supabase-access-token",
      "X-Request-ID": "req-client-accounting"
    });
  });

  it("escapes path segments rather than splicing them into the URL raw", async () => {
    const fetcher = jsonFetch(RULE);

    await revokeRule(clientWith(fetcher), "biz/../other", "rule 1");

    expect(callOf(fetcher)[0]).toBe(
      `${API_URL}/v1/businesses/biz%2F..%2Fother/accounting/rules/rule%201/revoke`
    );
  });
});

describe("problemSlug", () => {
  it("takes the slug off a problem type URI", () => {
    expect(problemSlug("https://api.amoeba.app/problems/proposal-expired")).toBe("proposal-expired");
  });

  it("ignores a trailing slash, query and fragment", () => {
    expect(problemSlug("https://api.amoeba.app/problems/proposal-stale/")).toBe("proposal-stale");
    expect(problemSlug("https://api.amoeba.app/problems/proposal-stale?x=1")).toBe("proposal-stale");
  });

  it("falls back to the raw value when the type is not a URI", () => {
    expect(problemSlug("about:blank")).toBe("about:blank");
  });

  it("returns null for anything that is not a problem+json error", () => {
    expect(accountingProblemSlug(new Error("offline"))).toBeNull();
    expect(accountingProblemSlug(null)).toBeNull();
  });
});

describe("accounting problem responses", () => {
  const cases: { slug: string; title: string; detail: string; status: number }[] = [
    {
      slug: "proposal-already-decided",
      title: "Proposal already decided",
      detail: "This proposal is approved and can no longer be acted on.",
      status: 409
    },
    {
      slug: "proposal-expired",
      title: "Proposal has expired",
      detail: "This proposal is stale. Re-run the agent to diagnose the document as it stands now.",
      status: 409
    },
    {
      slug: "proposal-stale",
      title: "The document changed",
      detail: "This proposal was written against an earlier version of the document.",
      status: 409
    },
    {
      slug: "proposal-needs-manual-action",
      title: "Unlock the period yourself",
      detail: "Locking is a deliberate control, so the agent will not undo it.",
      status: 422
    }
  ];

  it.each(cases)("carries the slug, title and detail of $slug", async (problem) => {
    const client = clientWith(problemFetch(problem));

    const error = await approveProposal(client, BUSINESS_ID, "proposal-1").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(AccountingProblemError);
    expect(error).toMatchObject({
      name: "AccountingProblemError",
      slug: problem.slug,
      title: problem.title,
      detail: problem.detail,
      status: problem.status,
      requestId: "req-server-accounting"
    });
    // The detail is written for a person to read, so it must survive as the
    // error message rather than being replaced by something generic.
    expect((error as AccountingProblemError).message).toBe(problem.detail);
    expect(accountingProblemSlug(error)).toBe(problem.slug);
  });

  it("stays an ApiProblemError so existing error handling keeps working", async () => {
    const client = clientWith(
      problemFetch({
        slug: "tax-period-not-lockable",
        title: "Tax period is in a Tax Prep state",
        detail: "Period 2026-Q1 is filed and cannot be locked or unlocked directly.",
        status: 409
      })
    );

    const error = await lockTaxPeriod(client, BUSINESS_ID, "period-1").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiProblemError);
    expect(isAccountingProblem(error, "tax-period-not-lockable")).toBe(true);
    expect(isAccountingProblem(error, "proposal-expired")).toBe(false);
  });

  it("reports a rule that is not ready to promote", async () => {
    const client = clientWith(
      problemFetch({
        slug: "pattern-not-promotable",
        title: "Pattern is not ready to promote",
        detail: "'no_tax_code:vendor-1' has not been approved consistently enough yet.",
        status: 422
      })
    );

    const error = await promoteRule(client, BUSINESS_ID, "no_tax_code:vendor-1").catch((e: unknown) => e);

    expect(accountingProblemSlug(error)).toBe("pattern-not-promotable");
    expect((error as AccountingProblemError).detail).toContain("approved consistently enough");
  });

  it("leaves a non-problem HTTP failure as ApiHttpError", async () => {
    const client = clientWith(
      vi.fn().mockResolvedValue(
        new Response("<html>502 Bad Gateway</html>", {
          status: 502,
          headers: { "content-type": "text/html" }
        })
      )
    );

    const error = await listProposals(client, BUSINESS_ID).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiHttpError);
    expect(error).not.toBeInstanceOf(AccountingProblemError);
    expect(accountingProblemSlug(error)).toBeNull();
  });

  it("does not silently resolve when the network fails", async () => {
    const fetcher = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    const client = clientWith(fetcher);

    // A resolved promise here would render an empty queue as if it were real.
    await expect(listReviewItems(client, BUSINESS_ID)).rejects.toThrow("Failed to fetch");
    await expect(runAccountingAgent(client, BUSINESS_ID)).rejects.toBeInstanceOf(TypeError);
  });
});

describe("createAccountingApi", () => {
  it("binds the client and business id", async () => {
    const fetcher = jsonFetch([PROPOSAL]);
    const accounting = createAccountingApi(clientWith(fetcher), BUSINESS_ID);

    await expect(accounting.listProposals()).resolves.toEqual([PROPOSAL]);

    expect(callOf(fetcher)[0]).toBe(
      `${API_URL}/v1/businesses/business-1/accounting/proposals?status=pending`
    );
  });
});
