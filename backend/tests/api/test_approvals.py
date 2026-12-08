"""The Approval Center: one queue, and a decision that is only as strong as
the person making it.

What matters here is the set of refusals — the wrong person, the person who
asked, a request that has gone stale, a second click — and the one promise the
queue makes: an approval and the action it approves commit together, or not at
all. Every request below goes through the real route, which assumes
`amoeba_app` under row-level security exactly as production does.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta, UTC
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.main import create_app
from amoeba_api.services import approvals as approvals_service


BUSINESS = UUID("10000000-0000-0000-0000-0000000000a1")
OTHER = UUID("10000000-0000-0000-0000-0000000000a2")

REQUESTER = UUID("40000000-0000-0000-0000-0000000000a1")
APPROVER = UUID("40000000-0000-0000-0000-0000000000a2")
SECOND_APPROVER = UUID("40000000-0000-0000-0000-0000000000a3")
BYSTANDER = UUID("40000000-0000-0000-0000-0000000000a4")
OUTSIDER = UUID("40000000-0000-0000-0000-0000000000a5")

AGENT_ID = UUID("80000000-0000-0000-0000-0000000000a1")
RUN_ID = UUID("81000000-0000-0000-0000-0000000000a1")


def _principal(profile_id: UUID, name: str) -> Principal:
    return Principal(
        profile_id=profile_id,
        auth_user_id=uuid4(),
        email=f"{name.lower().replace(' ', '.')}@approvals.test",
        display_name=name,
    )


PRINCIPALS = {
    REQUESTER: _principal(REQUESTER, "Riley Requester"),
    APPROVER: _principal(APPROVER, "Avery Approver"),
    SECOND_APPROVER: _principal(SECOND_APPROVER, "Sam Second"),
    BYSTANDER: _principal(BYSTANDER, "Bea Bystander"),
    OUTSIDER: _principal(OUTSIDER, "Olly Outsider"),
}


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _seed(connection) -> None:
    """Two businesses; in the first, roles that can and cannot approve.

    * `finance_lead` (APPROVER, SECOND_APPROVER) holds `invoices.send` and
      `accounting.write`.
    * `clerk` (REQUESTER) holds `invoices.send` — enough to approve a send, so
      the self-approval refusal is tested against someone otherwise entitled.
    * `viewer` (BYSTANDER) holds nothing.
    * OUTSIDER belongs only to the other business.
    """
    with connection:
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
                "VALUES (%s,%s,%s) ON CONFLICT (permission_key) DO NOTHING",
                [
                    ("invoices.send", "invoicing", "medium"),
                    ("accounting.write", "accounting", "high"),
                    ("payments.refund", "payments", "high"),
                ],
            )
            for bid, name in ((BUSINESS, "Approvals Co"), (OTHER, "Elsewhere Co")):
                cursor.execute(
                    "INSERT INTO amoeba.businesses "
                    "(id, legal_name, display_name, slug, status, base_currency) "
                    "VALUES (%s,%s,%s,%s,'active','USD')",
                    (bid, f"{name} LLC", name, name.lower().replace(" ", "-")),
                )
            for profile_id, principal in PRINCIPALS.items():
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                    "VALUES (%s,%s,%s,'active')",
                    (profile_id, principal.auth_user_id, principal.display_name),
                )

            def role(bid: UUID, key: str, permissions: list[str]) -> UUID:
                role_id = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, risk_ceiling) "
                    "VALUES (%s,%s,%s,%s,'high')",
                    (role_id, bid, key, key.title()),
                )
                for permission in permissions:
                    cursor.execute(
                        "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
                        "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = %s",
                        (bid, role_id, permission),
                    )
                return role_id

            def member(bid: UUID, profile_id: UUID, role_id: UUID) -> None:
                membership_id = uuid4()
                cursor.execute(
                    "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                    "VALUES (%s,%s,%s,'active')",
                    (membership_id, bid, profile_id),
                )
                cursor.execute(
                    "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
                    "VALUES (%s,%s,%s)",
                    (bid, membership_id, role_id),
                )

            lead = role(BUSINESS, "finance_lead", ["invoices.send", "accounting.write"])
            clerk = role(BUSINESS, "clerk", ["invoices.send"])
            viewer = role(BUSINESS, "viewer", [])
            member(BUSINESS, APPROVER, lead)
            member(BUSINESS, SECOND_APPROVER, lead)
            member(BUSINESS, REQUESTER, clerk)
            member(BUSINESS, BYSTANDER, viewer)
            member(OTHER, OUTSIDER, role(OTHER, "owner", ["invoices.send", "accounting.write"]))

            cursor.execute(
                "INSERT INTO amoeba.agents (id, business_id, agent_key, name, status, risk_ceiling) "
                "VALUES (%s,%s,'collections','Collections agent','active','high')",
                (AGENT_ID, BUSINESS),
            )


def _request(
    connection,
    *,
    business_id: UUID = BUSINESS,
    action_key: str = "invoices.send",
    requested_by_user: UUID | None = None,
    by_agent: bool = True,
    expires_at: datetime | None = None,
    created_at: datetime | None = None,
    steps: list[tuple[str | None, int]] | None = None,
    payload: dict | None = None,
) -> UUID:
    request_id = uuid4()
    body = payload if payload is not None else {
        "tool_key": "invoices.send",
        "input": {"invoice_id": str(uuid4()), "to": "customer@example.test"},
        "agent_run_id": str(RUN_ID),
        "agent_run_step_id": str(uuid4()),
        "summary": "Send invoice INV-0042 for $120.00 to the customer.",
    }
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO amoeba.approval_requests (
                id, business_id, resource_type, action_key, risk_level,
                requested_by_user_id, requested_by_agent_id, request_payload,
                expires_at, created_at
            ) VALUES (%s,%s,'invoice',%s,'high',%s,%s,%s::jsonb,%s,coalesce(%s, now()))
            """,
            (
                request_id, business_id, action_key, requested_by_user,
                AGENT_ID if by_agent and business_id == BUSINESS else None,
                json.dumps(body), expires_at, created_at,
            ),
        )
        for number, (role_key, required) in enumerate(steps or [], start=1):
            cursor.execute(
                "INSERT INTO amoeba.approval_steps "
                "(business_id, approval_request_id, step_number, required_role_key, required_approvals) "
                "VALUES (%s,%s,%s,%s,%s)",
                (business_id, request_id, number, role_key, required),
            )
    connection.commit()
    return request_id


def _proposal(connection, *, business_id: UUID = BUSINESS) -> tuple[UUID, UUID]:
    review_id, proposal_id = uuid4(), uuid4()
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.accounting_review_items "
            "(id, business_id, source_type, source_id, reason_code, detail) "
            "VALUES (%s,%s,'vendor_bill',%s,'no_tax_code','No tax code on this line.')",
            (review_id, business_id, uuid4()),
        )
        cursor.execute(
            """
            INSERT INTO amoeba.accounting_proposals (
                id, business_id, review_item_id, source_type, source_id, action,
                parameters, rationale, preview, confidence, expires_at, idempotency_key
            ) VALUES (
                %s,%s,%s,'vendor_bill',%s,'assign_tax_code',%s::jsonb,
                'This vendor was coded VAT-20 on 3 earlier bills.', %s::jsonb, 0.9,
                now() + interval '7 days', %s
            )
            """,
            (
                proposal_id, business_id, review_id, uuid4(),
                json.dumps({"tax_code_id": str(uuid4())}),
                json.dumps({
                    "tax_code": "VAT-20",
                    "tax_amount": "20.00",
                    "journal_lines": [{"account": "1300 Input Tax", "debit": "20.00", "credit": "0.00"}],
                }),
                uuid4().hex,
            ),
        )
    connection.commit()
    return proposal_id, review_id


def _scalar(connection, sql: str, *params):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        value = cursor.fetchone()[0]
    connection.commit()
    return value


class Harness:
    def __init__(self, client: TestClient, database) -> None:
        self.client = client
        self.database = database
        self.as_user = APPROVER
        #: What the fake executor saw on each call.
        self.executions: list[dict] = []

    def get(self, path: str, **params):
        return self.client.get(f"/v1/businesses/{BUSINESS}{path}", params=params)

    def decide(self, kind: str, item_id: UUID, decision: str, reason: str | None = None,
               *, business_id: UUID = BUSINESS):
        body = {"decision": decision}
        if reason is not None:
            body["reason"] = reason
        return self.client.post(
            f"/v1/businesses/{business_id}/approvals/{kind}/{item_id}/decision", json=body
        )


@pytest.fixture()
def harness(clean_database, monkeypatch) -> Iterator[Harness]:
    _seed(clean_database)
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    app = create_app(Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused"))
    app.state.test_database = clean_database
    state: dict = {}

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    app.dependency_overrides[get_principal] = lambda: PRINCIPALS[state["harness"].as_user]

    async def fake_execute(session, *, business_id, approval_request_id, decided_by_user_id):
        # The executor runs inside the decision's transaction, under the same
        # role a real request assumes. Recording `current_user` here is what
        # proves the whole path ran as `amoeba_app`, not as the owner.
        role = (await session.execute(text("SELECT current_user"))).scalar_one()
        status = (await session.execute(text(
            "SELECT status FROM amoeba.approval_requests WHERE id = :id"
        ), {"id": approval_request_id})).scalar_one()
        state["harness"].executions.append({
            "business_id": business_id,
            "approval_request_id": approval_request_id,
            "decided_by_user_id": decided_by_user_id,
            "role": role,
            "status_seen": status,
        })
        return {"sent": True, "message_id": "msg-1"}

    monkeypatch.setattr(approvals_service, "_execute_approved", fake_execute)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            state["harness"] = Harness(client, clean_database)
            yield state["harness"]
    finally:
        asyncio.run(engine.dispose())


# ---------------------------------------------------------------------------
# The unified queue
# ---------------------------------------------------------------------------


def test_the_queue_shows_agent_requests_and_accounting_proposals_together(harness) -> None:
    request_id = _request(harness.database)
    proposal_id, _ = _proposal(harness.database)

    response = harness.get("/approvals")

    assert response.status_code == 200, response.text
    items = {item["kind"]: item for item in response.json()["data"]}
    assert set(items) == {"approval_request", "accounting_proposal"}

    request = items["approval_request"]
    assert request["id"] == str(request_id)
    assert request["summary"] == "Send invoice INV-0042 for $120.00 to the customer."
    assert request["requested_by"] == {"type": "agent", "name": "Collections agent"}
    assert request["agent_run_id"] == str(RUN_ID)
    assert request["risk_level"] == "high"

    proposal = items["accounting_proposal"]
    assert proposal["id"] == str(proposal_id)
    assert proposal["title"] == "Assign a tax code"
    assert proposal["requested_by"] == {"type": "agent", "name": "Accounting agent"}
    assert proposal["agent_run_id"] is None


def test_the_queue_pages_newest_first(harness) -> None:
    now = datetime.now(UTC)
    ids = [
        _request(harness.database, created_at=now - timedelta(minutes=minutes))
        for minutes in (30, 20, 10)
    ]

    first = harness.get("/approvals", limit=2).json()
    assert [item["id"] for item in first["data"]] == [str(ids[2]), str(ids[1])]
    cursor = first["meta"]["next_cursor"]

    second = harness.get("/approvals", limit=2, before=cursor).json()
    assert [item["id"] for item in second["data"]] == [str(ids[0])]
    assert second.get("meta") is None


def test_an_expired_request_leaves_the_pending_queue(harness) -> None:
    expired = _request(harness.database, expires_at=datetime.now(UTC) - timedelta(hours=1))
    live = _request(harness.database, expires_at=datetime.now(UTC) + timedelta(hours=1))

    pending = [item["id"] for item in harness.get("/approvals").json()["data"]]
    stale = [item["id"] for item in harness.get("/approvals", status="expired").json()["data"]]

    assert pending == [str(live)]
    assert stale == [str(expired)]


def test_a_garbled_cursor_is_refused(harness) -> None:
    response = harness.get("/approvals", before="not-a-cursor")

    assert response.status_code == 422
    assert response.json()["type"].endswith("/invalid-cursor")


# ---------------------------------------------------------------------------
# Detail
# ---------------------------------------------------------------------------


def test_request_detail_shows_what_the_agent_wants_to_do(harness) -> None:
    request_id = _request(harness.database)

    detail = harness.get(f"/approvals/approval_request/{request_id}").json()["data"]

    assert detail["tool_key"] == "invoices.send"
    assert detail["input"]["to"] == "customer@example.test"
    assert detail["agent_run_id"] == str(RUN_ID)
    assert detail["agent_key"] == "collections"
    assert detail["can_decide"] is True


def test_detail_tells_a_bystander_why_they_cannot_decide(harness) -> None:
    request_id = _request(harness.database)
    harness.as_user = BYSTANDER

    detail = harness.get(f"/approvals/approval_request/{request_id}").json()["data"]

    assert detail["can_decide"] is False
    assert "invoices.send" in detail["blocked_reason"]


def test_proposal_detail_carries_the_journal_preview(harness) -> None:
    proposal_id, _ = _proposal(harness.database)

    detail = harness.get(f"/approvals/accounting_proposal/{proposal_id}").json()["data"]

    assert detail["preview"]["tax_amount"] == "20.00"
    assert detail["preview"]["journal_lines"][0]["debit"] == "20.00"
    assert detail["rationale"].startswith("This vendor")
    assert detail["confidence"] == "0.9000"
    assert detail["review_item"]["reason_code"] == "no_tax_code"
    assert detail["can_decide"] is True


# ---------------------------------------------------------------------------
# Deciding an approval request
# ---------------------------------------------------------------------------


def test_approving_runs_the_action_inside_the_same_transaction(harness) -> None:
    request_id = _request(harness.database)

    response = harness.decide("approval_request", request_id, "approved")

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "approved"
    assert data["execution_result"] == {"sent": True, "message_id": "msg-1"}
    assert harness.executions == [{
        "business_id": BUSINESS,
        "approval_request_id": request_id,
        "decided_by_user_id": APPROVER,
        "role": "amoeba_app",
        "status_seen": "approved",
    }]
    assert _scalar(
        harness.database,
        "SELECT count(*) FROM amoeba.approval_decisions WHERE approval_request_id = %s",
        request_id,
    ) == 1
    assert _scalar(
        harness.database,
        "SELECT action_key FROM amoeba.audit_events WHERE resource_id = %s",
        request_id,
    ) == "approval_request.approved"


def test_a_failed_action_leaves_the_approval_unrecorded(harness, monkeypatch) -> None:
    """The one promise: yes-and-done, or nothing."""
    request_id = _request(harness.database)

    async def exploding(session, *, business_id, approval_request_id, decided_by_user_id):
        # Write something first, so the test proves a rollback rather than
        # merely an early exit.
        await session.execute(text(
            "UPDATE amoeba.approval_requests SET request_payload = '{}'::jsonb WHERE id = :id"
        ), {"id": approval_request_id})
        raise RuntimeError("smtp relay refused the connection")

    monkeypatch.setattr(approvals_service, "_execute_approved", exploding)

    response = harness.decide("approval_request", request_id, "approved")

    assert response.status_code == 422
    body = response.json()
    assert body["type"].endswith("/approval-execution-failed")
    assert "smtp" not in body["detail"]  # internal errors are not echoed
    assert _scalar(
        harness.database, "SELECT status FROM amoeba.approval_requests WHERE id = %s", request_id
    ) == "pending"
    assert _scalar(
        harness.database,
        "SELECT request_payload ->> 'tool_key' FROM amoeba.approval_requests WHERE id = %s",
        request_id,
    ) == "invoices.send"
    assert _scalar(
        harness.database,
        "SELECT count(*) FROM amoeba.approval_decisions WHERE approval_request_id = %s",
        request_id,
    ) == 0
    assert _scalar(
        harness.database, "SELECT count(*) FROM amoeba.audit_events WHERE resource_id = %s",
        request_id,
    ) == 0


def test_an_executor_problem_is_passed_through_and_still_rolls_back(harness, monkeypatch) -> None:
    request_id = _request(harness.database)

    async def refusing(session, **_):
        raise ApplicationError(
            status_code=409, problem_type="invoice-already-sent",
            title="Already sent", detail="This invoice was sent yesterday.",
        )

    monkeypatch.setattr(approvals_service, "_execute_approved", refusing)

    response = harness.decide("approval_request", request_id, "approved")

    assert response.status_code == 409
    assert response.json()["type"].endswith("/invoice-already-sent")
    assert _scalar(
        harness.database, "SELECT status FROM amoeba.approval_requests WHERE id = %s", request_id
    ) == "pending"


def test_rejecting_needs_a_reason(harness) -> None:
    request_id = _request(harness.database)

    for reason in (None, "   "):
        response = harness.decide("approval_request", request_id, "rejected", reason)
        assert response.status_code == 422
        assert response.json()["type"].endswith("/reason-required")


def test_rejecting_records_why_and_runs_nothing(harness) -> None:
    request_id = _request(harness.database)

    response = harness.decide("approval_request", request_id, "rejected", "Customer disputed it")

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "rejected"
    assert data["decisions"][0]["reason"] == "Customer disputed it"
    assert data["decisions"][0]["decided_by"] == "Avery Approver"
    assert harness.executions == []


def test_someone_without_the_permission_cannot_approve(harness) -> None:
    request_id = _request(harness.database)
    harness.as_user = BYSTANDER

    response = harness.decide("approval_request", request_id, "approved")

    assert response.status_code == 403
    assert _scalar(
        harness.database, "SELECT status FROM amoeba.approval_requests WHERE id = %s", request_id
    ) == "pending"
    assert harness.executions == []


def test_nobody_approves_their_own_request(harness) -> None:
    """REQUESTER holds `invoices.send` and would otherwise be entitled."""
    request_id = _request(harness.database, requested_by_user=REQUESTER, by_agent=False)
    harness.as_user = REQUESTER

    response = harness.decide("approval_request", request_id, "approved")

    assert response.status_code == 403
    assert response.json()["type"].endswith("/self-approval-refused")
    assert harness.executions == []


def _agent_payload(**extra) -> dict:
    return {
        "tool_key": "invoices.send",
        "input": {"invoice_id": str(uuid4())},
        "agent_run_id": str(RUN_ID),
        "agent_run_step_id": str(uuid4()),
        "summary": "Send an invoice.",
        **extra,
    }


def test_nobody_approves_what_an_agent_asked_for_on_their_behalf(harness) -> None:
    """The runtime records who the agent was acting for. Letting that person
    approve would make the agent a way to approve your own request."""
    request_id = _request(
        harness.database, payload=_agent_payload(requested_for_user_id=str(APPROVER))
    )

    response = harness.decide("approval_request", request_id, "approved")

    assert response.status_code == 403
    assert response.json()["type"].endswith("/self-approval-refused")
    detail = harness.get(f"/approvals/approval_request/{request_id}").json()["data"]
    assert detail["can_decide"] is False

    harness.as_user = SECOND_APPROVER
    assert harness.decide("approval_request", request_id, "approved").status_code == 200


def test_the_tools_own_permission_governs_its_approval(harness) -> None:
    """REQUESTER holds `invoices.send` (the action key) but not the permission
    the runtime named for the tool, so the action key alone must not decide."""
    request_id = _request(
        harness.database, payload=_agent_payload(permission_key="accounting.write")
    )
    harness.as_user = REQUESTER

    refused = harness.decide("approval_request", request_id, "approved")
    assert refused.status_code == 403
    assert "accounting.write" in refused.json()["detail"]

    harness.as_user = APPROVER
    assert harness.decide("approval_request", request_id, "approved").status_code == 200


def test_an_expired_request_cannot_be_approved(harness) -> None:
    request_id = _request(harness.database, expires_at=datetime.now(UTC) - timedelta(minutes=1))

    response = harness.decide("approval_request", request_id, "approved")

    assert response.status_code == 409
    assert response.json()["type"].endswith("/approval-expired")
    assert harness.executions == []


def test_a_decided_request_cannot_be_decided_again(harness) -> None:
    request_id = _request(harness.database)
    assert harness.decide("approval_request", request_id, "approved").status_code == 200

    harness.as_user = SECOND_APPROVER
    again = harness.decide("approval_request", request_id, "rejected", "Changed my mind")

    assert again.status_code == 409
    assert again.json()["type"].endswith("/approval-already-decided")
    assert len(harness.executions) == 1


def test_a_step_that_names_a_role_needs_that_role(harness) -> None:
    """REQUESTER holds the permission but not the `finance_lead` role."""
    request_id = _request(harness.database, steps=[("finance_lead", 1)])
    harness.as_user = REQUESTER

    refused = harness.decide("approval_request", request_id, "approved")
    assert refused.status_code == 403
    assert "finance_lead" in refused.json()["detail"]

    harness.as_user = APPROVER
    assert harness.decide("approval_request", request_id, "approved").status_code == 200
    assert len(harness.executions) == 1


def test_two_approvals_means_two_people(harness) -> None:
    request_id = _request(harness.database, steps=[("finance_lead", 2)])

    first = harness.decide("approval_request", request_id, "approved")
    assert first.status_code == 200
    assert first.json()["data"]["status"] == "pending"
    assert harness.executions == []

    twice = harness.decide("approval_request", request_id, "approved")
    assert twice.status_code == 409

    harness.as_user = SECOND_APPROVER
    second = harness.decide("approval_request", request_id, "approved")
    assert second.status_code == 200
    assert second.json()["data"]["status"] == "approved"
    assert len(harness.executions) == 1


def test_an_action_no_permission_governs_is_refused_to_everyone(harness) -> None:
    """Fail closed: an ungoverned action is not one anybody can wave through."""
    request_id = _request(harness.database, action_key="email.send_draft")

    response = harness.decide("approval_request", request_id, "approved")

    assert response.status_code == 403
    assert "email.send_draft" in response.json()["detail"]


# ---------------------------------------------------------------------------
# Tenant isolation
# ---------------------------------------------------------------------------


def test_another_business_request_is_invisible_and_undecidable(harness) -> None:
    foreign = _request(harness.database, business_id=OTHER, by_agent=False)

    assert harness.get("/approvals").json()["data"] == []
    assert harness.get(f"/approvals/approval_request/{foreign}").status_code == 404
    assert harness.decide("approval_request", foreign, "approved").status_code == 404
    assert _scalar(
        harness.database, "SELECT status FROM amoeba.approval_requests WHERE id = %s", foreign
    ) == "pending"


def test_a_non_member_cannot_read_the_queue(harness) -> None:
    _request(harness.database)
    harness.as_user = OUTSIDER

    assert harness.get("/approvals").status_code == 404


# ---------------------------------------------------------------------------
# Accounting proposals decide through their existing path
# ---------------------------------------------------------------------------


def test_approving_a_proposal_applies_it_through_the_accounting_agent(harness) -> None:
    proposal_id, review_id = _proposal(harness.database)

    response = harness.decide("accounting_proposal", proposal_id, "approved", "Looks right")

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "approved"
    assert _scalar(
        harness.database, "SELECT status FROM amoeba.accounting_proposals WHERE id = %s",
        proposal_id,
    ) == "applied"
    assert _scalar(
        harness.database, "SELECT status FROM amoeba.accounting_review_items WHERE id = %s",
        review_id,
    ) == "resolved"
    assert _scalar(
        harness.database, "SELECT decision_note FROM amoeba.accounting_proposals WHERE id = %s",
        proposal_id,
    ) == "Looks right"
    assert _scalar(
        harness.database, "SELECT action_key FROM amoeba.audit_events WHERE resource_id = %s",
        proposal_id,
    ) == "accounting_proposal.approved"
    assert harness.executions == []  # never routed through the agent runtime


def test_a_proposal_needs_the_same_permission_as_the_accounting_route(harness) -> None:
    """REQUESTER can send invoices but lacks `accounting.write`."""
    proposal_id, _ = _proposal(harness.database)
    harness.as_user = REQUESTER

    response = harness.decide("accounting_proposal", proposal_id, "rejected", "No")

    assert response.status_code == 403
    assert _scalar(
        harness.database, "SELECT status FROM amoeba.accounting_proposals WHERE id = %s",
        proposal_id,
    ) == "pending"


def test_a_rejected_proposal_keeps_the_reason(harness) -> None:
    proposal_id, _ = _proposal(harness.database)

    response = harness.decide("accounting_proposal", proposal_id, "rejected", "Wrong vendor")

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "rejected"
    assert response.json()["data"]["decision_note"] == "Wrong vendor"

    again = harness.decide("accounting_proposal", proposal_id, "approved")
    assert again.status_code == 409
    assert again.json()["type"].endswith("/proposal-already-decided")


def test_another_business_proposal_is_not_found(harness) -> None:
    foreign, _ = _proposal(harness.database, business_id=OTHER)

    assert harness.decide("accounting_proposal", foreign, "approved").status_code == 404
    assert harness.get(f"/approvals/accounting_proposal/{foreign}").status_code == 404
