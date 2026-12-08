import { ApiProblemError, type ApiResponse } from "@/lib/api";

/**
 * Types and fetchers for Ask Amoeba (docs/features/agent-runtime.md,
 * "Ask Amoeba — workstream Q").
 *
 * The answer is written by an agent acting as the person asking. Citations are
 * built by the server from what its tools actually returned, so each one is a
 * record this person can open. Money (the run's cost) arrives as a string and
 * is only ever formatted as a string here.
 */

/** Structural client: `AmoebaApiClient` satisfies it; tests pass a mock. */
export type AskClient = {
  get<T>(path: string): Promise<ApiResponse<T>>;
  post<T>(path: string, body: unknown): Promise<ApiResponse<T>>;
};

/** Same cap as the server's (`services/ask.py`). */
export const MAX_QUESTION_LENGTH = 2000;

export type AskCitation = {
  /** `party`, `invoice`, `bill`, `order`, `journal_entry`, `bank_transaction`, `report`, … */
  type: string;
  id: string;
  label: string;
  /** The view it opens in — the same names a search hit navigates to. */
  view: string;
};

export type AskAnswer = {
  conversation_id: string;
  run_id: string;
  status?: string;
  answer: string;
  citations: AskCitation[];
  /** US dollars as a decimal string, e.g. "0.015000". */
  cost_amount: string;
};

export type AskTurn = {
  run_id: string;
  status: string;
  question: string;
  answer: string;
  citations: AskCitation[];
  cost_amount: string;
  created_at?: string | null;
};

export type AskConversation = {
  conversation_id: string;
  turns: AskTurn[];
};

export async function askQuestion(
  client: AskClient,
  businessId: string,
  question: string,
  conversationId?: string | null
): Promise<AskAnswer> {
  const body: { question: string; conversation_id?: string } = { question };
  if (conversationId) body.conversation_id = conversationId;
  const response = await client.post<AskAnswer>(
    `/v1/businesses/${encodeURIComponent(businessId)}/ask`,
    body
  );
  return response.data;
}

export async function getConversation(
  client: AskClient,
  businessId: string,
  conversationId: string
): Promise<AskConversation> {
  const response = await client.get<AskConversation>(
    `/v1/businesses/${encodeURIComponent(businessId)}/ask/conversations/${encodeURIComponent(conversationId)}`
  );
  return response.data;
}

/** Where a citation goes: a report opens its screen, a record opens itself. */
export function citationTarget(citation: AskCitation): { view: string; id?: string } {
  return citation.type === "report" ? { view: citation.view } : { view: citation.view, id: citation.id };
}

/**
 * "0.015000" → "$0.015". Trailing zeros past the cents go; nothing passes
 * through `Number`.
 */
export function formatCost(value: string): string {
  const [whole = "0", fraction = ""] = value.trim().split(".");
  let digits = fraction.replace(/0+$/, "");
  if (digits.length < 2) digits = (digits + "00").slice(0, 2);
  return `$${whole || "0"}.${digits}`;
}

/** A sentence for the person, from whatever the request failed with. */
export function askErrorMessage(error: unknown): string {
  if (error instanceof ApiProblemError) {
    if (error.status === 402 || error.type.endsWith("/ai-budget-exceeded")) {
      return `Monthly AI budget reached, so Amoeba can't answer questions right now. ${error.detail ?? ""}`.trim();
    }
    if (error.type.endsWith("/agent-paused")) {
      return "Ask Amoeba is paused for this business. Someone who manages agents can resume it.";
    }
    if (error.type.endsWith("/conversation-not-found")) {
      return "That conversation is no longer available. Start a new question.";
    }
    if (error.detail) return error.detail;
  }
  return error instanceof Error && error.message ? error.message : "Amoeba couldn't answer that just now.";
}
