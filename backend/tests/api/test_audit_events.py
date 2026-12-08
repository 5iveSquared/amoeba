"""Browsing and exporting the audit trail.

What is worth protecting: that a page never skips or repeats an event while new
ones are being appended, that one business can never read another's trail, that
the export is refused to anyone without `audit.export`, and that an export file
cannot run a formula on the machine of whoever opens it.
"""

import csv
import io
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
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
from amoeba_api.main import create_app
from amoeba_api.services.audit_browse import (
    EXPORT_ROW_LIMIT,
    AuditFilters,
    list_audit_events,
    neutralise_cell,
    render_csv,
)

BUSINESS = UUID("10000000-0000-0000-0000-0000000000a1")
OTHER = UUID("10000000-0000-0000-0000-0000000000a2")
PROFILE_ID = UUID("10000000-0000-0000-0000-0000000000a3")
AUTH_USER_ID = UUID("10000000-0000-0000-0000-0000000000a4")
AGENT_ID = UUID("10000000-0000-0000-0000-0000000000a5")
OTHER_AGENT_ID = UUID("10000000-0000-0000-0000-0000000000a6")
ROLE_ID = UUID("10000000-0000-0000-0000-0000000000a7")
PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=AUTH_USER_ID,
    email="auditor@audit.test",
    display_name="Ada Auditor",
)
T0 = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _insert_events(connection, business_id: UUID, events: list[dict]) -> None:
    """Append rows directly, in order, as the writer would have.

    The hash chain is not what is under test here, so the hashes are
    placeholders; the sequence and timestamps are what browsing depends on.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT coalesce(max(append_sequence), 0) FROM amoeba.audit_events "
            "WHERE business_id = %s",
            (business_id,),
        )
        sequence = cursor.fetchone()[0]
        for event in events:
            sequence += 1
            cursor.execute(
                """
                INSERT INTO amoeba.audit_events (
                    business_id, append_sequence, occurred_at, actor_type,
                    actor_user_id, actor_agent_id, action_key, resource_type,
                    resource_id, risk_level, before_state, after_state,
                    event_hash, hash_format
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,'test')
                """,
                (
                    business_id,
                    sequence,
                    event.get("occurred_at", T0 + timedelta(minutes=sequence)),
                    event.get("actor_type", "user"),
                    event.get("actor_user_id"),
                    event.get("actor_agent_id"),
                    event["action_key"],
                    event.get("resource_type", "invoice"),
                    event.get("resource_id", uuid4()),
                    event.get("risk_level", "low"),
                    json.dumps(event["before"]) if "before" in event else None,
                    json.dumps(event["after"]) if "after" in event else None,
                    sequence.to_bytes(8, "big"),
                ),
            )
    connection.commit()


@pytest.fixture()
def seeded(clean_database):
    with clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, "
            "primary_email, status) VALUES (%s,%s,'Ada Auditor','auditor@audit.test','active')",
            (PROFILE_ID, AUTH_USER_ID),
        )
        for business_id, name, slug in (
            (BUSINESS, "Audit Co", "audit-co"),
            (OTHER, "Other Co", "other-co"),
        ):
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, status) "
                "VALUES (%s,%s,%s,%s,'active')",
                (business_id, f"{name} LLC", name, slug),
            )
        cursor.execute(
            "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
            "VALUES ('audit.export','audit','medium') ON CONFLICT (permission_key) DO NOTHING"
        )
        membership_id = uuid4()
        cursor.execute(
            "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status, "
            "joined_at) VALUES (%s,%s,%s,'active',now())",
            (membership_id, BUSINESS, PROFILE_ID),
        )
        cursor.execute(
            "INSERT INTO amoeba.business_roles (id, business_id, role_key, name, "
            "risk_ceiling) VALUES (%s,%s,'auditor','Auditor','medium')",
            (ROLE_ID, BUSINESS),
        )
        cursor.execute(
            "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
            "VALUES (%s,%s,%s)",
            (BUSINESS, membership_id, ROLE_ID),
        )
        cursor.execute(
            "INSERT INTO amoeba.agents (id, business_id, agent_key, name) "
            "VALUES (%s,%s,'bill_classifier','Gmail Bill Classifier')",
            (AGENT_ID, BUSINESS),
        )
        cursor.execute(
            "INSERT INTO amoeba.agents (id, business_id, agent_key, name) "
            "VALUES (%s,%s,'other_agent','Other Tenant Agent')",
            (OTHER_AGENT_ID, OTHER),
        )
    clean_database.commit()

    _insert_events(
        clean_database,
        BUSINESS,
        [
            {
                "actor_user_id": PROFILE_ID,
                "action_key": "invoice.create",
                "after": {"status": "draft", "total": "100.00"},
            },
            {
                "actor_type": "agent",
                "actor_agent_id": AGENT_ID,
                "action_key": "vendor_bill.draft",
                "resource_type": "vendor_bill",
                "risk_level": "medium",
                "after": {"vendor": "=HYPERLINK(\"http://evil\")"},
            },
            {
                "actor_user_id": PROFILE_ID,
                "action_key": "invoice.void",
                "risk_level": "high",
                "before": {"status": "posted"},
                "after": {"status": "void"},
            },
            {"actor_type": "system", "action_key": "tax_period.lock", "resource_type": "tax_period"},
        ],
    )
    _insert_events(
        clean_database,
        OTHER,
        [
            {
                "actor_type": "agent",
                "actor_agent_id": OTHER_AGENT_ID,
                "action_key": "invoice.create",
            }
        ],
    )
    return clean_database


def _grant_export(connection) -> None:
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id) "
            "SELECT %s, %s, id FROM amoeba.permissions WHERE permission_key = 'audit.export'",
            (BUSINESS, ROLE_ID),
        )
    connection.commit()


@pytest.fixture()
def client(seeded) -> Iterator[TestClient]:
    engine = create_async_engine(_async_url(seeded), poolclass=NullPool)
    app = create_app(
        Settings(environment=Environment.TEST, database_url="postgresql+asyncpg://unused")
    )
    app.state.test_database = seeded
    app.dependency_overrides[get_principal] = lambda: PRINCIPAL

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    try:
        with TestClient(app, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def _events(client: TestClient, **params) -> dict:
    response = client.get(f"/v1/businesses/{BUSINESS}/audit-events", params=params)
    assert response.status_code == 200, response.text
    return response.json()["data"]


# ── Browsing ──────────────────────────────────────────────────────────────────


def test_events_come_back_newest_first_with_actor_names_and_states(client) -> None:
    data = _events(client)

    assert [e["action_key"] for e in data["events"]] == [
        "tax_period.lock",
        "invoice.void",
        "vendor_bill.draft",
        "invoice.create",
    ]
    by_action = {e["action_key"]: e for e in data["events"]}
    assert by_action["invoice.create"]["actor_name"] == "Ada Auditor"
    assert by_action["vendor_bill.draft"]["actor_name"] == "Gmail Bill Classifier"
    assert by_action["vendor_bill.draft"]["actor_id"] == str(AGENT_ID)
    assert by_action["tax_period.lock"]["actor_name"] == "System"
    assert by_action["invoice.void"]["before_state"] == {"status": "posted"}
    assert by_action["invoice.void"]["after_state"] == {"status": "void"}
    assert data["next_cursor"] is None
    assert data["can_export"] is False


def test_another_business_is_never_visible(client) -> None:
    """The other tenant has an event with the same action key, by an agent."""
    data = _events(client, action="invoice.create")

    assert len(data["events"]) == 1
    assert data["events"][0]["actor_name"] == "Ada Auditor"
    assert _events(client, actor=str(OTHER_AGENT_ID))["events"] == []


def test_a_business_the_caller_does_not_belong_to_is_not_found(client) -> None:
    response = client.get(f"/v1/businesses/{OTHER}/audit-events")

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"actor": str(AGENT_ID)}, ["vendor_bill.draft"]),
        ({"actor": str(PROFILE_ID)}, ["invoice.void", "invoice.create"]),
        ({"actor_type": "system"}, ["tax_period.lock"]),
        ({"action": "invoice"}, ["invoice.void", "invoice.create"]),
        ({"action": "INVOICE.V"}, ["invoice.void"]),
        ({"resource_type": "vendor_bill"}, ["vendor_bill.draft"]),
        ({"risk": "high"}, ["invoice.void"]),
        (
            {
                "from": (T0 + timedelta(minutes=2)).isoformat(),
                "to": (T0 + timedelta(minutes=4)).isoformat(),
            },
            ["invoice.void", "vendor_bill.draft"],
        ),
        ({"risk": "medium", "actor_type": "user"}, []),
    ],
)
def test_filters(client, params: dict, expected: list[str]) -> None:
    assert [e["action_key"] for e in _events(client, **params)["events"]] == expected


def test_an_action_filter_is_a_prefix_not_a_pattern(client) -> None:
    """`%` must match itself, not everything."""
    assert _events(client, action="%")["events"] == []


def test_an_unknown_risk_is_refused_rather_than_ignored(client) -> None:
    response = client.get(f"/v1/businesses/{BUSINESS}/audit-events", params={"risk": "severe"})

    assert response.status_code == 422


def test_limit_is_capped(client) -> None:
    response = client.get(f"/v1/businesses/{BUSINESS}/audit-events", params={"limit": 201})

    assert response.status_code == 422


def test_paging_is_stable_while_new_events_arrive(client, seeded) -> None:
    """A cursor, unlike an offset, neither repeats nor skips when the trail
    grows between one page and the next."""
    _insert_events(
        seeded,
        BUSINESS,
        [{"actor_user_id": PROFILE_ID, "action_key": f"order.step{n}"} for n in range(10)],
    )
    first = _events(client, limit=5)
    assert len(first["events"]) == 5
    assert first["next_cursor"] is not None

    # New activity lands before the second page is requested.
    _insert_events(
        seeded,
        BUSINESS,
        [{"actor_user_id": PROFILE_ID, "action_key": "order.late"} for _ in range(3)],
    )

    seen = [e["id"] for e in first["events"]]
    cursor = first["next_cursor"]
    while cursor:
        page = _events(client, limit=5, before=cursor)
        seen.extend(e["id"] for e in page["events"])
        cursor = page["next_cursor"]

    assert len(seen) == len(set(seen)) == 14
    late = {e["id"] for e in _events(client, action="order.late")["events"]}
    assert len(late) == 3
    assert not late & set(seen)


# ── Export ────────────────────────────────────────────────────────────────────


def test_export_is_refused_without_audit_export(client) -> None:
    response = client.get(f"/v1/businesses/{BUSINESS}/audit-events/export.csv")

    assert response.status_code == 403
    assert response.json()["type"].endswith("/permission-denied")


def test_export_returns_the_filtered_trail_as_csv(client, seeded) -> None:
    _grant_export(seeded)
    assert _events(client)["can_export"] is True

    response = client.get(
        f"/v1/businesses/{BUSINESS}/audit-events/export.csv", params={"action": "invoice"}
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert response.headers["x-amoeba-export-truncated"] == "false"
    assert response.headers["x-amoeba-export-row-limit"] == str(EXPORT_ROW_LIMIT)
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [row["action_key"] for row in rows] == ["invoice.void", "invoice.create"]
    assert json.loads(rows[0]["before_state"]) == {"status": "posted"}


def test_an_export_is_itself_recorded(client, seeded) -> None:
    _grant_export(seeded)

    client.get(f"/v1/businesses/{BUSINESS}/audit-events/export.csv", params={"risk": "high"})

    latest = _events(client, limit=1)["events"][0]
    assert latest["action_key"] == "audit.export"
    assert latest["actor_name"] == "Ada Auditor"
    assert latest["after_state"] == {"filters": {"risk": "high"}, "rows": 1, "truncated": False}


def test_export_neutralises_formula_injection(client, seeded) -> None:
    _grant_export(seeded)

    response = client.get(
        f"/v1/businesses/{BUSINESS}/audit-events/export.csv",
        params={"resource_type": "vendor_bill"},
    )

    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == 1
    # JSON begins with `{`, so the state is safe as a whole; the risk is a
    # single-value cell, covered below.
    assert not rows[0]["after_state"].startswith("=")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("=SUM(A1:A2)", "'=SUM(A1:A2)"),
        ("+1+1", "'+1+1"),
        ("-2+3", "'-2+3"),
        ("@cmd", "'@cmd"),
        ("\t=1", "'\t=1"),
        ("plain", "plain"),
        (None, ""),
        (42, "42"),
        ({"b": 1, "a": "=x"}, '{"a":"=x","b":1}'),
    ],
)
def test_neutralise_cell(raw, expected: str) -> None:
    assert neutralise_cell(raw) == expected


def test_a_truncated_export_says_so() -> None:
    body = "".join(render_csv([], truncated=True))

    assert "Truncated" in body
    assert f"{EXPORT_ROW_LIMIT:,}" in body


def test_an_actor_name_beginning_with_a_formula_is_escaped_in_the_file() -> None:
    event = {
        "sequence": 1,
        "occurred_at": T0.isoformat(),
        "actor_type": "user",
        "actor_id": None,
        "actor_name": "=cmd|' /C calc'!A0",
        "action_key": "x",
        "resource_type": None,
        "resource_id": None,
        "risk_level": "low",
        "request_id": "@req",
        "before_state": None,
        "after_state": None,
        "metadata": {},
    }

    rows = list(csv.DictReader(io.StringIO("".join(render_csv([event], truncated=False)))))

    assert rows[0]["actor_name"].startswith("'=")
    assert rows[0]["request_id"] == "'@req"


# ── Under the role a real request runs as ────────────────────────────────────


@pytest.mark.anyio
async def test_browsing_works_under_the_request_role_and_rls_scopes_it(seeded) -> None:
    """Every other test here either goes through the route or connects as the
    owner. This asserts the service reads, joins included, under `amoeba_app`,
    and that row-level security — not just the WHERE clause — keeps the other
    tenant out."""
    engine = create_async_engine(_async_url(seeded), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            await session.execute(
                text("SELECT set_config('app.business_id', :b, true)"), {"b": str(BUSINESS)}
            )
            await session.execute(text("SET LOCAL ROLE amoeba_app"))
            # `SET LOCAL` outside a transaction is a silent no-op; make sure it took.
            assert (await session.execute(text("SELECT current_user"))).scalar_one() == "amoeba_app"

            page = await list_audit_events(session, business_id=BUSINESS, filters=AuditFilters())
            assert len(page["events"]) == 4
            assert {e["actor_name"] for e in page["events"]} == {
                "Ada Auditor",
                "Gmail Bill Classifier",
                "System",
            }

            # Asking for the other business under this tenant context returns
            # nothing: RLS hides its rows even though the query names it.
            other = await list_audit_events(session, business_id=OTHER, filters=AuditFilters())
            assert other["events"] == []
    finally:
        await engine.dispose()
