"""Ask Amoeba: questions about the business, answered by an agent acting as you.

The home screen's search box finds records (`services/search.py`). Pressing
Enter asks the same text as a question instead, and this module runs the
`ask_amoeba` agent on it. Three properties matter more than the answer's prose:

* **It runs as the person asking.** The agent's version configuration makes
  the runner call every tool with that person's principal and membership, so a
  tool can only return what they could open themselves.
* **Citations come from tool results, never from the model.** The runner hands
  back every completed tool call's output; a citation is a record that appeared
  there *and* that the answer names. A record id the model invents cannot become
  a link, and neither can one the asker was never shown.
* **Conversations are private.** Each turn is an `agent_runs` row whose input
  carries the conversation id and the asker's profile id. Reading a
  conversation matches both, inside the business's tenant context — a person
  sees their own questions and nobody else's.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess
from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.agent_runtime import store
from amoeba_api.services.agent_runtime.runner import run_agent
from amoeba_api.services.agent_runtime.store import BudgetExceeded

AGENT_KEY = "ask_amoeba"

#: Long enough for any real question, short enough that the box is not a way
#: to paste a document into a model at the business's expense.
MAX_QUESTION_LENGTH = 2000

#: Earlier turns replayed to the model on a follow-up. Older ones cost tokens
#: on every question and rarely change the answer.
_HISTORY_TURNS = 6

#: Citations per answer. An answer that leans on more records than this is
#: better answered by the list screen the records live on.
_MAX_CITATIONS = 20

#: The shortest label that counts as "the answer names this record". Shorter
#: strings ("A1", "Co") match by accident.
_MIN_LABEL_MATCH = 3

#: The view each kind of record opens in — the names `WorkspaceSearch`
#: navigates to, so a citation is the same click as a search hit.
_TYPE_FOR_VIEW = {
    "customers": "party",
    "products": "product",
    "invoices": "invoice",
    "bills": "bill",
    "orders": "order",
    "journal": "journal_entry",
    "bank-accounts": "bank_transaction",
}
_VIEW_FOR_SOURCE = {"vendor_bill": "bills", "bank_transaction": "bank-accounts", "invoice": "invoices"}

_FALLBACK_ANSWERS = {
    "refusal": "I can't help with that question.",
    "iteration_limit": (
        "I couldn't finish answering this within the steps I'm allowed. "
        "Try a narrower question."
    ),
}
_GENERIC_FAILURE = "I couldn't answer this just now. Nothing was changed; try again in a moment."


# ── Citations ────────────────────────────────────────────────────────────────


def _record(type_: str, id_: Any, label: Any, view: str) -> dict[str, str] | None:
    if id_ is None or not label:
        return None
    return {"type": type_, "id": str(id_), "label": str(label), "view": view}


def _candidates(tool: str, output: Any) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Records a tool result contains: `(records, reports)`.

    Records are cited when the answer names them. Reports are cited whenever
    the tool ran, because a figure from a report is the answer's source even
    when the report's name is not repeated in the prose.
    """
    if not isinstance(output, dict):
        return [], []
    records: list[dict[str, str] | None] = []
    reports: list[dict[str, str] | None] = []
    if tool == "search.records":
        for group in output.get("groups") or []:
            view = group.get("view")
            type_ = _TYPE_FOR_VIEW.get(view)
            if type_ is None:
                continue
            for hit in group.get("results") or []:
                records.append(_record(type_, hit.get("id"), hit.get("title"), view))
    elif tool == "invoices.list_open":
        for invoice in output.get("invoices") or []:
            records.append(_record("invoice", invoice.get("id"), invoice.get("invoice_number"), "invoices"))
    elif tool == "bills.list":
        for bill in output.get("bills") or []:
            records.append(_record("bill", bill.get("id"), bill.get("bill_number"), "bills"))
    elif tool == "bills.get":
        bill = output.get("bill") or {}
        records.append(_record("bill", bill.get("id"), bill.get("bill_number"), "bills"))
    elif tool == "bank.transactions_recent":
        for row in output.get("transactions") or []:
            label = row.get("description") or row.get("counterparty_name")
            records.append(_record("bank_transaction", row.get("id"), label, "bank-accounts"))
    elif tool == "accounting.review_queue":
        for item in output.get("items") or []:
            view = _VIEW_FOR_SOURCE.get(item.get("source_type"))
            if view is not None:
                records.append(_record(
                    _TYPE_FOR_VIEW[view], item.get("source_id"),
                    f"Held: {item.get('reason_code') or 'review'}", view,
                ))
    elif tool == "accounting.profit_and_loss":
        reports.append(_record(
            "report",
            f"profit-loss:{output.get('date_from')}:{output.get('date_to')}",
            f"Profit and loss, {output.get('date_from')} to {output.get('date_to')}",
            "accounting",
        ))
    elif tool == "accounting.trial_balance":
        reports.append(_record(
            "report", f"trial-balance:{output.get('as_of')}",
            f"Trial balance as of {output.get('as_of')}", "accounting",
        ))
    return [r for r in records if r], [r for r in reports if r]


def citations_from(tool_outputs: list[dict[str, Any]], answer: str) -> list[dict[str, str]]:
    """The records this answer relied on, drawn only from what tools returned."""
    lowered = answer.lower()
    cited: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(citation: dict[str, str]) -> None:
        key = (citation["type"], citation["id"])
        if key not in seen and len(cited) < _MAX_CITATIONS:
            seen.add(key)
            cited.append(citation)

    for call in tool_outputs:
        records, reports = _candidates(call.get("tool", ""), call.get("output"))
        for report in reports:
            add(report)
        for record in records:
            label = record["label"].strip().lower()
            if (len(label) >= _MIN_LABEL_MATCH and label in lowered) or record["id"].lower() in lowered:
                add(record)
    return cited


# ── Conversations ────────────────────────────────────────────────────────────


_TURNS_SQL = text("""
    SELECT r.id, r.status, r.input, r.output, r.error, r.cost_amount, r.created_at
    FROM amoeba.agent_runs r
    JOIN amoeba.agents a ON a.business_id = r.business_id AND a.id = r.agent_id
    WHERE r.business_id = :bid
      AND a.agent_key = :agent_key
      AND r.input #>> '{request,conversation_id}' = :conversation_id
      AND r.input ->> 'acting_user_id' = :user_id
    ORDER BY r.created_at, r.id
""")


def _turn(row: Any) -> dict[str, Any]:
    request = (store.from_json(row["input"]) or {}).get("request") or {}
    output = store.from_json(row["output"]) or {}
    return {
        "run_id": str(row["id"]),
        "status": row["status"],
        "question": request.get("question") or "",
        "answer": output.get("answer") or output.get("text") or "",
        "citations": output.get("citations") or [],
        "cost_amount": str(Decimal(str(row["cost_amount"] or 0))),
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


async def _turns(
    session: AsyncSession, *, business_id: UUID, user_id: UUID, conversation_id: UUID
) -> list[dict[str, Any]]:
    rows = (await session.execute(_TURNS_SQL, {
        "bid": business_id,
        "agent_key": AGENT_KEY,
        "conversation_id": str(conversation_id),
        "user_id": str(user_id),
    })).mappings().all()
    return [_turn(row) for row in rows]


def _not_found() -> ApplicationError:
    # The same answer for "does not exist" and "is somebody else's": saying
    # which would tell a person that a colleague asked something.
    return ApplicationError(
        status_code=404,
        problem_type="conversation-not-found",
        title="Conversation not found",
        detail="There is no conversation with that id for you in this business.",
    )


async def get_conversation(
    session: AsyncSession, *, business_id: UUID, user_id: UUID, conversation_id: UUID
) -> dict[str, Any]:
    turns = await _turns(
        session, business_id=business_id, user_id=user_id, conversation_id=conversation_id
    )
    if not turns:
        raise _not_found()
    return {"conversation_id": str(conversation_id), "turns": turns}


def _history(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Earlier answered turns as alternating user/assistant messages."""
    answered = [t for t in turns if t["question"] and t["answer"] and t["status"] == "completed"]
    messages: list[dict[str, Any]] = []
    for turn in answered[-_HISTORY_TURNS:]:
        messages.append({"role": "user", "content": turn["question"]})
        messages.append({"role": "assistant", "content": turn["answer"]})
    return messages


# ── Asking ───────────────────────────────────────────────────────────────────


def clean_question(question: str) -> str:
    cleaned = question.strip()
    if not cleaned:
        raise ApplicationError(
            status_code=422,
            problem_type="question-empty",
            title="Nothing to ask",
            detail="Type a question to ask Amoeba.",
        )
    if len(cleaned) > MAX_QUESTION_LENGTH:
        raise ApplicationError(
            status_code=422,
            problem_type="question-too-long",
            title="Question too long",
            detail=f"Questions can be up to {MAX_QUESTION_LENGTH} characters.",
        )
    return cleaned


async def ask(
    session: AsyncSession,
    *,
    access: BusinessAccess,
    principal: Principal,
    question: str,
    conversation_id: UUID | None = None,
    client: Any = None,
) -> dict[str, Any]:
    """Answer one question. The caller commits.

    Raises `BudgetExceeded` (402) when the month's AI budget is already spent
    and `AgentPaused` (409) when Ask Amoeba is paused — the runtime's own
    refusals. A run that reaches the budget part-way returns with
    `status = 'budget_exceeded'`; the route commits it and then refuses.
    """
    business_id = access.business.id
    question = clean_question(question)

    history: list[dict[str, Any]] = []
    if conversation_id is not None:
        turns = await _turns(
            session, business_id=business_id, user_id=principal.profile_id,
            conversation_id=conversation_id,
        )
        if not turns:
            raise _not_found()
        history = _history(turns)
    else:
        conversation_id = uuid4()

    budget = await store.budget_status(session, business_id=business_id)
    if budget["exceeded"]:
        raise BudgetExceeded(cap=budget["cap"], spent=budget["spent"])

    tool_outputs: list[dict[str, Any]] = []
    result = await run_agent(
        session,
        business_id=business_id,
        agent_key=AGENT_KEY,
        trigger_type="ask",
        input={
            "question": question,
            "conversation_id": str(conversation_id),
            "today": date.today().isoformat(),
            "business": access.business.display_name,
        },
        acting_user_id=principal.profile_id,
        client=client,
        history=history,
        tool_outputs=tool_outputs,
    )

    status = result["status"]
    output = result["output"] or {}
    text_out = (output.get("text") or "").strip()
    if status in {"completed", "awaiting_approval"} and text_out:
        answer = text_out
        citations = citations_from(tool_outputs, answer)
    else:
        error = await _run_error(session, business_id=business_id, run_id=result["run_id"])
        answer = _FALLBACK_ANSWERS.get(error.get("code") or status, _GENERIC_FAILURE)
        citations = []

    await session.execute(text("""
        UPDATE amoeba.agent_runs
        SET output = COALESCE(output, '{}'::jsonb) || CAST(:extra AS jsonb)
        WHERE business_id = :bid AND id = :run_id
    """), {
        "bid": business_id,
        "run_id": result["run_id"],
        "extra": store.dumps({"answer": answer, "citations": citations}),
    })
    return {
        "conversation_id": str(conversation_id),
        "run_id": str(result["run_id"]),
        "status": status,
        "answer": answer,
        "citations": citations,
        "cost_amount": str(result["cost_amount"]),
    }


async def _run_error(session: AsyncSession, *, business_id: UUID, run_id: UUID) -> dict[str, Any]:
    raw = (await session.execute(text("""
        SELECT error FROM amoeba.agent_runs WHERE business_id = :bid AND id = :run_id
    """), {"bid": business_id, "run_id": run_id})).scalar_one_or_none()
    return store.from_json(raw) or {}


async def budget_refusal(session: AsyncSession, *, business_id: UUID) -> BudgetExceeded:
    budget = await store.budget_status(session, business_id=business_id)
    return BudgetExceeded(cap=budget["cap"], spent=budget["spent"])
