"use client";

import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { Bot, CornerDownLeft, Loader2, Search, Sparkles } from "lucide-react";
import type { AmoebaApiClient } from "@/components/ApiClientProvider";
import {
  askErrorMessage,
  askQuestion,
  citationTarget,
  formatCost,
  MAX_QUESTION_LENGTH,
  type AskAnswer
} from "@/lib/ask";

/** The search endpoint's own cap on `q`. Longer text is a question, not a lookup. */
const MAX_SEARCH_LENGTH = 200;

export type SearchResult = {
  id: string;
  title: string;
  subtitle?: string | null;
  amount?: string | null;
  date?: string | null;
  meta?: string | null;
};

export type SearchGroup = {
  label: string;
  /** The view this group's records live on, so a hit is one click from context. */
  view: string;
  results: SearchResult[];
};

export type SearchResponse = {
  query: string;
  groups: SearchGroup[];
  total?: number;
  per_group_limit?: number;
  too_short?: boolean;
};

const DAY = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  year: "numeric",
  timeZone: "UTC"
});

function day(value?: string | null): string | null {
  if (!value) return null;
  const parsed = new Date(value.length <= 10 ? `${value}T00:00:00Z` : value);
  return Number.isNaN(parsed.getTime()) ? value : DAY.format(parsed);
}

/**
 * Format a decimal string without touching `Number`.
 *
 * These are ledger figures; a round-trip through a float is how a cent goes
 * missing. Grouping and sign are string work.
 */
function money(value?: string | null): string | null {
  if (!value) return null;
  const negative = value.trim().startsWith("-");
  const [whole = "0", fraction = ""] = value.replace("-", "").split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  const cents = (fraction + "00").slice(0, 2);
  return `${negative ? "-" : ""}${grouped}.${cents}`;
}

/**
 * The home screen's search box.
 *
 * Typing finds records, exactly as before. Pressing Enter (or "Ask") sends the
 * text to Ask Amoeba as a question instead. The answer comes from an agent
 * acting as the person asking; its citations are records the server saw its
 * tools return, so each one opens like a search hit. Follow-ups continue the
 * same conversation until "New question".
 */
export function WorkspaceSearch({
  businessId,
  client,
  navigate
}: {
  businessId: string;
  client: AmoebaApiClient;
  navigate: (view: string, id?: string) => void;
}) {
  const [term, setTerm] = useState("");
  const [response, setResponse] = useState<SearchResponse | null>(null);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestId = useRef(0);
  const [turns, setTurns] = useState<(AskAnswer & { question: string })[]>([]);
  const [asking, setAsking] = useState<string | null>(null);
  const [askError, setAskError] = useState<string | null>(null);
  const conversationId = turns.length > 0 ? turns[turns.length - 1].conversation_id : null;

  const run = useCallback(
    async (value: string) => {
      const query = value.trim();
      if (query.length < 2 || query.length > MAX_SEARCH_LENGTH) {
        setResponse(null);
        setError(null);
        return;
      }
      // Each request carries a sequence number and only the newest may write.
      // Typing quickly means several in flight, and without this an earlier,
      // slower response can land last and show results for a query the person
      // has already moved on from.
      const mine = ++requestId.current;
      setSearching(true);
      try {
        const result = await client.get<SearchResponse>(
          `/v1/businesses/${encodeURIComponent(businessId)}/search?q=${encodeURIComponent(query)}`
        );
        if (mine === requestId.current) {
          setResponse(result.data);
          setError(null);
        }
      } catch (caught) {
        if (mine === requestId.current) {
          setError(caught instanceof Error ? caught.message : "Search failed.");
          setResponse(null);
        }
      } finally {
        if (mine === requestId.current) setSearching(false);
      }
    },
    [client, businessId]
  );

  // Debounced so a five-character word is one query rather than four.
  useEffect(() => {
    const handle = window.setTimeout(() => void run(term), 250);
    return () => window.clearTimeout(handle);
  }, [term, run]);

  async function ask() {
    const question = term.trim();
    if (!question || asking || question.length > MAX_QUESTION_LENGTH) return;
    setAsking(question);
    setAskError(null);
    try {
      const answer = await askQuestion(client, businessId, question, conversationId);
      setTurns((current) => [...current, { ...answer, question }]);
      // The box is where the follow-up is typed, so it starts empty.
      setTerm("");
    } catch (caught) {
      setAskError(askErrorMessage(caught));
    } finally {
      setAsking(null);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void ask();
  }

  function newQuestion() {
    setTurns([]);
    setAskError(null);
  }

  const tooLong = term.trim().length > MAX_QUESTION_LENGTH;

  const groups = response?.groups ?? [];
  const showEmpty = response !== null && groups.length === 0 && !response.too_short;

  return (
    <div className="grid gap-2 w-full max-w-[920px]">
      <form
        onSubmit={submit}
        className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-4 w-full min-h-[66px] pl-5 pr-3 py-2.5 border border-teal/[0.82] rounded-[14px] bg-[rgba(7,15,18,0.92)] shadow-[0_0_0_1px_rgba(40,214,192,0.18),0_0_32px_rgba(40,214,192,0.28)]"
      >
        <Bot className="text-violet drop-shadow-[0_0_12px_rgba(155,124,255,0.75)]" size={28} aria-hidden />
        <input
          className="w-full min-w-0 border-0 outline-0 text-text bg-transparent text-2xl placeholder:text-[#8f989c]"
          value={term}
          onChange={(event) => setTerm(event.target.value)}
          placeholder={
            conversationId ? "Ask a follow-up, or search…" : "Search records, or press Enter to ask a question…"
          }
          aria-label="Search this workspace"
        />
        <span className="flex items-center gap-2.5">
          {searching ? (
            <Loader2 className="h-4 w-4 animate-spin text-muted" aria-label="Searching" />
          ) : (
            <Search className="h-4 w-4 text-faint" aria-hidden />
          )}
          <button
            type="submit"
            disabled={!term.trim() || asking !== null || tooLong}
            className="inline-flex items-center gap-1.5 min-h-[34px] px-3 rounded border border-violet/40 bg-violet/[0.12] text-text text-sm disabled:opacity-40 disabled:cursor-not-allowed hover:bg-violet/20"
          >
            <Sparkles className="h-3.5 w-3.5 text-violet" aria-hidden />
            Ask
          </button>
        </span>
      </form>

      {tooLong ? (
        <p className="m-0 px-2 text-amber text-xs">
          Questions can be up to {MAX_QUESTION_LENGTH.toLocaleString("en-US")} characters.
        </p>
      ) : null}

      {turns.length > 0 || asking || askError ? (
        <section
          aria-label="Ask Amoeba"
          className="grid gap-3 rounded border border-violet/[0.28] bg-[rgba(10,12,24,0.94)] p-3"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-faint text-[10px] uppercase tracking-[0.06em]">Ask Amoeba</span>
            {turns.length > 0 ? (
              <button type="button" onClick={newQuestion} className="text-teal text-[11px] hover:underline">
                New question
              </button>
            ) : null}
          </div>

          {turns.map((turn) => (
            <article key={turn.run_id} className="grid gap-2">
              <p className="m-0 text-muted text-sm">{turn.question}</p>
              <p className="m-0 text-text text-sm leading-relaxed whitespace-pre-wrap">{turn.answer}</p>
              {turn.citations.length > 0 ? (
                <div className="flex flex-wrap gap-1.5" aria-label="Sources">
                  {turn.citations.map((citation) => {
                    const target = citationTarget(citation);
                    return (
                      <button
                        key={`${citation.type}:${citation.id}`}
                        type="button"
                        onClick={() => navigate(target.view, target.id)}
                        className="inline-flex items-center gap-1 max-w-full px-2 py-0.5 rounded-full border border-teal/30 text-teal text-xs hover:bg-teal/10"
                      >
                        <span className="truncate">{citation.label}</span>
                      </button>
                    );
                  })}
                </div>
              ) : null}
              <div className="flex items-center gap-3 text-faint text-[11px]">
                <span>Cost {formatCost(turn.cost_amount)}</span>
                <button
                  type="button"
                  onClick={() => navigate("agents/runs", turn.run_id)}
                  className="text-teal hover:underline"
                >
                  View trace
                </button>
              </div>
            </article>
          ))}

          {asking ? (
            <div className="grid gap-1" aria-live="polite">
              <p className="m-0 text-muted text-sm">{asking}</p>
              <p className="m-0 flex items-center gap-2 text-faint text-xs">
                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> Looking through your records…
              </p>
            </div>
          ) : null}

          {askError ? (
            <p role="alert" className="m-0 text-red text-xs">
              {askError}
            </p>
          ) : null}
        </section>
      ) : null}

      {error ? (
        <p className="m-0 px-2 text-red text-xs">{error}</p>
      ) : null}

      {showEmpty ? (
        <p className="m-0 px-2 text-muted text-xs">
          Nothing matches “{response?.query}”.
        </p>
      ) : null}

      {groups.length > 0 ? (
        <div className="grid gap-2 rounded border border-teal/[0.2] bg-[rgba(6,17,20,0.96)] p-2.5">
          {groups.map((group) => (
            <div key={group.label} className="grid gap-1">
              <div className="flex items-baseline justify-between gap-2">
                <span className="text-faint text-[10px] uppercase tracking-[0.06em]">
                  {group.label}
                </span>
                {response?.per_group_limit &&
                group.results.length === response.per_group_limit ? (
                  // The cap is per group, so a full group may be hiding more.
                  // Saying so is the difference between "these are the matches"
                  // and "these are some of them".
                  <button
                    type="button"
                    onClick={() => navigate(group.view)}
                    className="text-teal text-[11px] hover:underline"
                  >
                    see all in {group.label.toLowerCase()}
                  </button>
                ) : null}
              </div>
              {group.results.map((result) => (
                <button
                  key={result.id}
                  type="button"
                  onClick={() => navigate(group.view, result.id)}
                  className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 w-full px-2.5 py-1.5 rounded border border-transparent text-left hover:border-teal/30 hover:bg-white/[0.035]"
                >
                  <span className="min-w-0">
                    <span className="block truncate text-text text-sm">{result.title}</span>
                    {result.subtitle ? (
                      <span className="block truncate text-muted text-xs">{result.subtitle}</span>
                    ) : null}
                  </span>
                  <span className="flex items-center gap-2.5 whitespace-nowrap">
                    {result.amount ? (
                      <span
                        className={`tabular-nums text-[13px] ${
                          result.amount.startsWith("-") ? "text-red" : "text-text"
                        }`}
                      >
                        {money(result.amount)}
                      </span>
                    ) : null}
                    {result.date ? (
                      <span className="text-faint text-[11px]">{day(result.date)}</span>
                    ) : null}
                    <CornerDownLeft className="h-3 w-3 text-faint" aria-hidden />
                  </span>
                </button>
              ))}
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
