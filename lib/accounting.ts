/**
 * Typed client for the accounting review queue, the accounting agent, and the
 * tax periods it works inside.
 *
 * Every call goes through the shared {@link AmoebaApiClient} from `lib/api.ts`,
 * so the backend base URL, the Supabase bearer token, `X-Request-ID` and the
 * `{ data: ... }` envelope are all handled there. These functions add the route
 * shapes, the response types, and one thing the generic client cannot give the
 * UI: the problem slug behind a failed accounting mutation.
 */

import { ApiProblemError, type ApiMutationOptions, type ApiResponse } from "@/lib/api";

// ---------------------------------------------------------------------------
// The client this module needs
// ---------------------------------------------------------------------------

/**
 * The slice of the app's API client these calls use.
 *
 * Structural, so both `createApiClient()` from `lib/api.ts` and the
 * `AmoebaApiClient` context value satisfy it without `lib/` importing
 * from `components/`.
 */
export type AccountingClient = {
  get<T>(path: string): Promise<ApiResponse<T>>;
  post<T>(path: string, body: unknown, options?: ApiMutationOptions): Promise<ApiResponse<T>>;
  put<T>(path: string, body: unknown, options?: ApiMutationOptions): Promise<ApiResponse<T>>;
  upload<T>(path: string, formData: FormData): Promise<ApiResponse<T>>;
};

// ---------------------------------------------------------------------------
// Types — mirroring backend/src/amoeba_api/schemas/tax.py
// ---------------------------------------------------------------------------

/**
 * `open` accepts postings and `locked` holds them for review. The Tax Prep
 * states are declared because the backend can return them, but nothing
 * reaches them yet.
 */
export type TaxPeriodStatus = "open" | "locked" | "under_review" | "frozen" | "filed";

export type TaxPeriod = {
  id: string;
  period_code: string;
  tax_year: number;
  starts_on: string;
  ends_on: string;
  status: TaxPeriodStatus;
  basis: string;
  jurisdiction?: string;
  locked_at?: string;
  created_at: string;
};

/** Why a document is being held out of the ledger. */
export type ReviewReasonCode =
  | "period_locked"
  | "no_tax_code"
  | "no_effective_rate"
  | "ambiguous_rate"
  | "tax_inclusive_unsupported"
  | "no_tax_account";

export type ReviewItemStatus = "open" | "resolved" | "dismissed";

export type ReviewItem = {
  id: string;
  source_type: string;
  source_id: string;
  source_line_id?: string;
  reason_code: ReviewReasonCode;
  /** Plain-language explanation, written to be shown to a person. */
  detail: string;
  status: ReviewItemStatus;
  resolution?: string;
  resolved_at?: string;
  created_at: string;
};

export type ProposalAction =
  | "assign_tax_code"
  | "correct_tax_rate"
  | "unlock_period"
  | "post_as_is";

export type ProposalStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "expired"
  | "superseded"
  | "applied";

/** `agent` when the model drafted the proposal, `rule` when a promoted rule did. */
export type ProposalOrigin = "agent" | "rule";

export type Proposal = {
  id: string;
  review_item_id: string;
  source_type: string;
  source_id: string;
  action: ProposalAction;
  parameters: Record<string, unknown>;
  /** Why the agent thinks this, in language an approver can check. */
  rationale: string;
  /** The journal and tax lines this fix would produce. */
  preview: Record<string, unknown>;
  /**
   * Numeric string, not a number: the backend column is `numeric` and Pydantic
   * serialises `Decimal` as a JSON string (`"0.92"`), the same way every other
   * money/ratio field in this codebase arrives. Use `Number(confidence)`.
   */
  confidence?: string;
  origin: ProposalOrigin;
  rule_id?: string;
  model?: string;
  pattern_key?: string;
  status: ProposalStatus;
  expires_at: string;
  is_expired: boolean;
  decided_at?: string;
  decision_note?: string;
  applied_at?: string;
  created_at: string;
};

/** A pattern approved often and consistently enough to offer automating. */
export type PromotionCandidate = {
  pattern_key: string;
  approvals: number;
  action: ProposalAction;
  parameters?: Record<string, unknown>;
  example_rationale?: string;
};

/** A standing authorisation a person granted for one pattern. */
export type Rule = {
  id: string;
  pattern_key: string;
  reason_code: ReviewReasonCode;
  action: ProposalAction;
  parameters: Record<string, unknown>;
  approvals_observed: number;
  promoted_at: string;
  active: boolean;
  revoked_at?: string;
  applications_count: number;
  last_applied_at?: string;
  created_at: string;
};

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

/**
 * Problem slugs these routes raise on purpose. Each one is a state the UI can
 * explain and offer a next step for, rather than a generic failure.
 */
export type AccountingProblemSlug =
  | "proposal-already-decided"
  | "proposal-expired"
  | "proposal-stale"
  | "pattern-not-promotable"
  | "proposal-needs-manual-action"
  | "tax-period-not-lockable";

export const ACCOUNTING_PROBLEM_SLUGS: readonly AccountingProblemSlug[] = [
  "proposal-already-decided",
  "proposal-expired",
  "proposal-stale",
  "pattern-not-promotable",
  "proposal-needs-manual-action",
  "tax-period-not-lockable"
];

/**
 * Take the slug off a problem `type` URI.
 *
 * The backend builds these as `${PROBLEM_BASE_URL}/${slug}` (see
 * `backend/src/amoeba_api/core/errors.py`), so the slug is the last path
 * segment. Falls back to the raw value when it is not a URI.
 */
export function problemSlug(type: string): string {
  const withoutQuery = type.split(/[?#]/, 1)[0];
  const segments = withoutQuery.split("/").filter(Boolean);
  return segments.length > 0 ? segments[segments.length - 1] : withoutQuery;
}

/**
 * An accounting problem+json response, with its slug pulled out.
 *
 * Extends {@link ApiProblemError} so existing `instanceof ApiProblemError`
 * handling keeps working, and keeps `title` and `detail` exactly as the server
 * wrote them — the detail text is meant to be read by a human, so show it.
 */
export class AccountingProblemError extends ApiProblemError {
  readonly slug: string;

  constructor(problem: ApiProblemError) {
    super({
      type: problem.type,
      title: problem.title,
      status: problem.status,
      detail: problem.detail,
      request_id: problem.requestId,
      errors: problem.errors
    });
    this.name = "AccountingProblemError";
    this.slug = problemSlug(problem.type);
  }
}

/** The slug behind a rejected accounting call, or `null` if it was not a problem+json failure. */
export function accountingProblemSlug(error: unknown): string | null {
  if (error instanceof AccountingProblemError) return error.slug;
  if (error instanceof ApiProblemError) return problemSlug(error.type);
  return null;
}

/** True when `error` is one of the accounting states the UI has a specific answer for. */
export function isAccountingProblem(error: unknown, slug: AccountingProblemSlug): boolean {
  return accountingProblemSlug(error) === slug;
}

/**
 * Rerun a call so any problem+json failure carries its slug.
 *
 * Nothing else is touched: network failures, `ApiHttpError` and `ApiParseError`
 * propagate exactly as `lib/api.ts` threw them.
 */
async function withSlug<T>(run: () => Promise<ApiResponse<T>>): Promise<T> {
  try {
    return (await run()).data;
  } catch (error) {
    if (error instanceof ApiProblemError && !(error instanceof AccountingProblemError)) {
      throw new AccountingProblemError(error);
    }
    throw error;
  }
}

// ---------------------------------------------------------------------------
// Routes
// ---------------------------------------------------------------------------

function base(businessId: string): string {
  return `/v1/businesses/${encodeURIComponent(businessId)}`;
}

export function listTaxPeriods(client: AccountingClient, businessId: string): Promise<TaxPeriod[]> {
  return withSlug(() => client.get<TaxPeriod[]>(`${base(businessId)}/tax-periods`));
}

export function lockTaxPeriod(
  client: AccountingClient,
  businessId: string,
  periodId: string
): Promise<TaxPeriod> {
  return withSlug(() =>
    client.post<TaxPeriod>(`${base(businessId)}/tax-periods/${encodeURIComponent(periodId)}/lock`, {})
  );
}

export function unlockTaxPeriod(
  client: AccountingClient,
  businessId: string,
  periodId: string
): Promise<TaxPeriod> {
  return withSlug(() =>
    client.post<TaxPeriod>(`${base(businessId)}/tax-periods/${encodeURIComponent(periodId)}/unlock`, {})
  );
}

export function listReviewItems(
  client: AccountingClient,
  businessId: string,
  status: ReviewItemStatus = "open"
): Promise<ReviewItem[]> {
  return withSlug(() =>
    client.get<ReviewItem[]>(`${base(businessId)}/accounting/review-items?status=${encodeURIComponent(status)}`)
  );
}

/**
 * Diagnose the open review queue and draft fixes.
 *
 * Writes proposals only — nothing posts to the ledger without a human
 * decision. Resolves to the pending queue as it stands after the run.
 */
export function runAccountingAgent(client: AccountingClient, businessId: string): Promise<Proposal[]> {
  return withSlug(() => client.post<Proposal[]>(`${base(businessId)}/accounting/agent/run`, {}));
}

export function listProposals(
  client: AccountingClient,
  businessId: string,
  status: ProposalStatus = "pending"
): Promise<Proposal[]> {
  return withSlug(() =>
    client.get<Proposal[]>(`${base(businessId)}/accounting/proposals?status=${encodeURIComponent(status)}`)
  );
}

export function approveProposal(
  client: AccountingClient,
  businessId: string,
  proposalId: string,
  note?: string
): Promise<Proposal> {
  return withSlug(() =>
    client.post<Proposal>(
      `${base(businessId)}/accounting/proposals/${encodeURIComponent(proposalId)}/approve`,
      note === undefined ? {} : { note }
    )
  );
}

export function rejectProposal(
  client: AccountingClient,
  businessId: string,
  proposalId: string,
  note?: string
): Promise<Proposal> {
  return withSlug(() =>
    client.post<Proposal>(
      `${base(businessId)}/accounting/proposals/${encodeURIComponent(proposalId)}/reject`,
      note === undefined ? {} : { note }
    )
  );
}

/** Patterns the agent would like permission to handle by itself. */
export function listPromotionCandidates(
  client: AccountingClient,
  businessId: string
): Promise<PromotionCandidate[]> {
  return withSlug(() =>
    client.get<PromotionCandidate[]>(`${base(businessId)}/accounting/rules/candidates`)
  );
}

export function listRules(client: AccountingClient, businessId: string): Promise<Rule[]> {
  return withSlug(() => client.get<Rule[]>(`${base(businessId)}/accounting/rules`));
}

/** Grant the agent standing permission for one pattern. */
export function promoteRule(
  client: AccountingClient,
  businessId: string,
  patternKey: string
): Promise<Rule> {
  return withSlug(() =>
    client.post<Rule>(`${base(businessId)}/accounting/rules`, { pattern_key: patternKey })
  );
}

/** Withdraw a delegation. Always available, effective immediately. */
export function revokeRule(client: AccountingClient, businessId: string, ruleId: string): Promise<Rule> {
  return withSlug(() =>
    client.post<Rule>(`${base(businessId)}/accounting/rules/${encodeURIComponent(ruleId)}/revoke`, {})
  );
}

// ---------------------------------------------------------------------------
// Bound helper
// ---------------------------------------------------------------------------

/**
 * Bind a client and business id once, for components that work in one business.
 *
 * ```ts
 * const accounting = createAccountingApi(useApiClient(), businessId);
 * const proposals = await accounting.listProposals();
 * ```
 */
export function createAccountingApi(client: AccountingClient, businessId: string) {
  return {
    listTaxPeriods: () => listTaxPeriods(client, businessId),
    lockTaxPeriod: (periodId: string) => lockTaxPeriod(client, businessId, periodId),
    unlockTaxPeriod: (periodId: string) => unlockTaxPeriod(client, businessId, periodId),
    listReviewItems: (status?: ReviewItemStatus) => listReviewItems(client, businessId, status),
    runAccountingAgent: () => runAccountingAgent(client, businessId),
    listProposals: (status?: ProposalStatus) => listProposals(client, businessId, status),
    approveProposal: (proposalId: string, note?: string) =>
      approveProposal(client, businessId, proposalId, note),
    rejectProposal: (proposalId: string, note?: string) =>
      rejectProposal(client, businessId, proposalId, note),
    listPromotionCandidates: () => listPromotionCandidates(client, businessId),
    listRules: () => listRules(client, businessId),
    promoteRule: (patternKey: string) => promoteRule(client, businessId, patternKey),
    revokeRule: (ruleId: string) => revokeRule(client, businessId, ruleId)
  };
}

export type AccountingApi = ReturnType<typeof createAccountingApi>;
