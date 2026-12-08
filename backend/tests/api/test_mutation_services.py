import asyncio
from datetime import UTC
from hashlib import sha256
import json
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from amoeba_api.auth.claims import Principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.services.audit import append_audit_event
from amoeba_api.services.document_numbers import allocate_document_number
from amoeba_api.services.idempotency import (
    begin_idempotent_request,
    complete_idempotent_request,
)


UAT_ID = UUID("10000000-0000-0000-0000-000000000001")
PROFILE_ID = UUID("20000000-0000-0000-0000-000000000001")
PRINCIPAL = Principal(
    profile_id=PROFILE_ID,
    auth_user_id=UUID("30000000-0000-0000-0000-000000000001"),
    email="operator@example.com",
    display_name="UAT Operator",
)


def _async_database_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={
            "host": parameters["host"],
            "port": parameters["port"],
        },
    )


@pytest_asyncio.fixture()
async def database_engine(clean_database):
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.user_profiles (
                    id, auth_user_id, display_name, primary_email, status
                )
                VALUES (%s, %s, 'UAT Operator', 'operator@example.com', 'active')
                """,
                (PROFILE_ID, PRINCIPAL.auth_user_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status
                )
                VALUES (%s, 'Amoeba UAT', 'Amoeba UAT', 'amoeba-uat', 'active')
                """,
                (UAT_ID,),
            )

    engine = create_async_engine(_async_database_url(clean_database))
    yield engine

    await engine.dispose()


@pytest.mark.asyncio
async def test_replayed_idempotency_key_returns_stored_response(database_engine):
    async with AsyncSession(database_engine) as session:
        state = await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="key-1",
            request_body={"name": "one"},
        )
        await complete_idempotent_request(
            session,
            state,
            status_code=201,
            response_body={"data": {"id": "one"}},
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        replay = await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="key-1",
            request_body={"name": "one"},
        )

    assert replay.response_body == {"data": {"id": "one"}}
    assert replay.status_code == 201


@pytest.mark.asyncio
async def test_idempotency_key_rejects_a_different_request_body(database_engine):
    async with AsyncSession(database_engine) as session:
        await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="key-1",
            request_body={"name": "one"},
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        with pytest.raises(ApplicationError) as raised:
            await begin_idempotent_request(
                session,
                business_id=UAT_ID,
                scope="vendor.create",
                idempotency_key="key-1",
                request_body={"name": "two"},
            )

    assert raised.value.status_code == 409
    assert raised.value.problem_type == "idempotency-conflict"


@pytest.mark.asyncio
async def test_idempotency_hash_canonicalizes_object_key_order(database_engine):
    async with AsyncSession(database_engine) as session:
        state = await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="key-1",
            request_body={"name": "one", "category": "supplier"},
        )
        await complete_idempotent_request(
            session,
            state,
            status_code=201,
            response_body={"data": {"id": "one"}},
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        replay = await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="key-1",
            request_body={"category": "supplier", "name": "one"},
        )

    assert replay.response_body == {"data": {"id": "one"}}


@pytest.mark.asyncio
async def test_document_allocator_is_monotonic(database_engine):
    async with AsyncSession(database_engine) as session:
        assert (
            await allocate_document_number(
                session,
                business_id=UAT_ID,
                sequence_key="orders",
                prefix="ORD-",
            )
            == "ORD-000001"
        )
        assert (
            await allocate_document_number(
                session,
                business_id=UAT_ID,
                sequence_key="orders",
                prefix="ORD-",
            )
            == "ORD-000002"
        )


@pytest.mark.asyncio
async def test_document_allocator_rolls_back_with_the_request(database_engine):
    async with AsyncSession(database_engine) as session:
        await allocate_document_number(
            session,
            business_id=UAT_ID,
            sequence_key="orders",
            prefix="ORD-",
        )
        await session.rollback()

    async with AsyncSession(database_engine) as session:
        document_number = await allocate_document_number(
            session,
            business_id=UAT_ID,
            sequence_key="orders",
            prefix="ORD-",
        )

    assert document_number == "ORD-000001"


@pytest.mark.asyncio
async def test_audit_events_form_a_per_business_hash_chain(database_engine):
    async with AsyncSession(database_engine) as session:
        first_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.created",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state=None,
            after_state={"name": "one"},
            request_id="req-1",
        )
        second_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.updated",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state={"name": "one"},
            after_state={"name": "two"},
            request_id="req-2",
        )
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, previous_hash, event_hash
                    FROM amoeba.audit_events
                    WHERE id IN (:first_id, :second_id)
                    """
                ),
                {"first_id": first_id, "second_id": second_id},
            )
        ).mappings().all()

    assert len(rows) == 2
    events = {row["id"]: row for row in rows}
    assert events[first_id]["previous_hash"] is None
    assert events[second_id]["previous_hash"] == events[first_id]["event_hash"]
    assert len(events[first_id]["event_hash"]) == 32
    assert len(events[second_id]["event_hash"]) == 32


@pytest.mark.asyncio
async def test_audit_chain_preserves_append_order_in_one_transaction(
    database_engine, monkeypatch
):
    event_ids = iter((UUID(int=3), UUID(int=1), UUID(int=2)))
    monkeypatch.setattr("amoeba_api.services.audit.uuid4", lambda: next(event_ids))

    async with AsyncSession(database_engine) as session:
        first_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.created",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state=None,
            after_state={"name": "one"},
            request_id="req-1",
        )
        second_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.updated",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state={"name": "one"},
            after_state={"name": "two"},
            request_id="req-2",
        )
        third_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.updated",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state={"name": "two"},
            after_state={"name": "three"},
            request_id="req-3",
        )
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, event_hash, previous_hash
                    FROM amoeba.audit_events
                    WHERE id IN (:first_id, :second_id, :third_id)
                    """
                ),
                {
                    "first_id": first_id,
                    "second_id": second_id,
                    "third_id": third_id,
                },
            )
        ).mappings().all()

    events = {row["id"]: row for row in rows}
    assert events[second_id]["previous_hash"] == events[first_id]["event_hash"]
    assert events[third_id]["previous_hash"] == events[second_id]["event_hash"]


@pytest.mark.asyncio
async def test_audit_event_rolls_back_with_the_request(database_engine):
    async with AsyncSession(database_engine) as session:
        await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.created",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state=None,
            after_state={"name": "one"},
            request_id="req-1",
        )
        await session.rollback()

    async with AsyncSession(database_engine) as session:
        count = (
            await session.execute(
                text("SELECT count(*) FROM amoeba.audit_events WHERE business_id = :id"),
                {"id": UAT_ID},
            )
        ).scalar_one()

    assert count == 0


def _independent_audit_hash(row):
    def value(item):
        return str(item) if item is not None else None

    authoritative_row = {
        "action_key": row["action_key"],
        "actor_agent_id": value(row["actor_agent_id"]),
        "actor_type": row["actor_type"],
        "actor_user_id": value(row["actor_user_id"]),
        "after_state": row["after_state"],
        "append_sequence": row["append_sequence"],
        "before_state": row["before_state"],
        "business_id": value(row["business_id"]),
        "format": "amoeba.audit-event/v1",
        "hash_format": row["hash_format"],
        "id": value(row["id"]),
        "ip_address": value(row["ip_address"]),
        "metadata": row["metadata"],
        "occurred_at": row["occurred_at"]
        .astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z"),
        "previous_hash": row["previous_hash"].hex()
        if row["previous_hash"] is not None
        else None,
        "request_id": row["request_id"],
        "resource_id": value(row["resource_id"]),
        "resource_type": row["resource_type"],
        "risk_level": row["risk_level"],
        "user_agent": row["user_agent"],
    }
    canonical = json.dumps(
        authoritative_row,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return sha256(canonical).digest()


async def _insert_business(session, business_id, name):
    await session.execute(
        text(
            """
            INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, status)
            VALUES (:id, :name, :name, :slug, 'active')
            """
        ),
        {"id": business_id, "name": name, "slug": name.lower().replace(" ", "-")},
    )


@pytest.mark.asyncio
async def test_committed_incomplete_idempotency_retry_is_in_progress(database_engine):
    async with AsyncSession(database_engine) as session:
        await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="incomplete-key",
            request_body={"name": "one"},
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        retry = await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="incomplete-key",
            request_body={"name": "one"},
        )

    assert retry.disposition.value == "in_progress"


@pytest.mark.asyncio
async def test_in_progress_idempotency_state_cannot_be_completed_by_a_retry(
    database_engine,
):
    async with AsyncSession(database_engine) as session:
        await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="retry-complete-key",
            request_body={"name": "one"},
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        retry = await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="retry-complete-key",
            request_body={"name": "one"},
        )
        with pytest.raises(ApplicationError) as raised:
            await complete_idempotent_request(
                session,
                retry,
                status_code=201,
                response_body={"data": {"id": "one"}},
            )

    assert raised.value.status_code == 409
    assert raised.value.problem_type == "idempotency-in-progress"


@pytest.mark.asyncio
async def test_idempotency_completion_is_write_once(database_engine):
    async with AsyncSession(database_engine) as session:
        state = await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="complete-once-key",
            request_body={"name": "one"},
        )
        await complete_idempotent_request(
            session, state, status_code=201, response_body={"data": {"id": "one"}}
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        with pytest.raises(ApplicationError) as raised:
            await complete_idempotent_request(
                session,
                state,
                status_code=200,
                response_body={"data": {"id": "different"}},
            )

    assert raised.value.status_code == 409
    assert raised.value.problem_type == "idempotency-completed"


@pytest.mark.asyncio
async def test_idempotency_completion_cannot_cross_the_app_role_tenant(
    database_engine,
):
    second_business_id = uuid4()
    async with AsyncSession(database_engine) as session:
        await _insert_business(session, second_business_id, "Second Business")
        state = await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="tenant-key",
            request_body={"name": "one"},
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        await session.execute(
            text("SELECT set_config('app.business_id', :business_id, true)"),
            {"business_id": str(second_business_id)},
        )
        await session.execute(text("SET LOCAL ROLE amoeba_app"))
        with pytest.raises(ApplicationError) as raised:
            await complete_idempotent_request(
                session,
                state,
                status_code=201,
                response_body={"data": {"id": "one"}},
            )

    assert raised.value.status_code == 409


@pytest.mark.asyncio
async def test_idempotency_replay_locks_the_completed_row(database_engine):
    async with AsyncSession(database_engine) as session:
        state = await begin_idempotent_request(
            session,
            business_id=UAT_ID,
            scope="vendor.create",
            idempotency_key="concurrent-key",
            request_body={"name": "one"},
        )
        await complete_idempotent_request(
            session, state, status_code=201, response_body={"data": {"id": "one"}}
        )
        await session.commit()

    first_locked = asyncio.Event()
    release_first = asyncio.Event()

    async def lock_replay():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                replay = await begin_idempotent_request(
                    session,
                    business_id=UAT_ID,
                    scope="vendor.create",
                    idempotency_key="concurrent-key",
                    request_body={"name": "one"},
                )
                first_locked.set()
                await release_first.wait()
                return replay

    async def wait_for_replay():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                return await begin_idempotent_request(
                    session,
                    business_id=UAT_ID,
                    scope="vendor.create",
                    idempotency_key="concurrent-key",
                    request_body={"name": "one"},
                )

    first = asyncio.create_task(lock_replay())
    await first_locked.wait()
    second = asyncio.create_task(wait_for_replay())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(second), timeout=0.1)
    release_first.set()
    assert (await first).disposition.value == "replay"
    assert (await second).disposition.value == "replay"


@pytest.mark.asyncio
async def test_overlapping_new_idempotency_requests_block_then_replay(database_engine):
    first_created = asyncio.Event()
    release_first = asyncio.Event()

    async def create_and_complete():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                state = await begin_idempotent_request(
                    session,
                    business_id=UAT_ID,
                    scope="vendor.create",
                    idempotency_key="new-concurrent-key",
                    request_body={"name": "one"},
                )
                first_created.set()
                await release_first.wait()
                await complete_idempotent_request(
                    session,
                    state,
                    status_code=201,
                    response_body={"data": {"id": "one"}},
                )
                return state

    async def wait_for_replay():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                return await begin_idempotent_request(
                    session,
                    business_id=UAT_ID,
                    scope="vendor.create",
                    idempotency_key="new-concurrent-key",
                    request_body={"name": "one"},
                )

    first = asyncio.create_task(create_and_complete())
    await first_created.wait()
    second = asyncio.create_task(wait_for_replay())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(second), timeout=0.1)
    release_first.set()
    assert (await first).disposition.value == "new"
    replay = await second
    assert replay.disposition.value == "replay"
    assert replay.response_body == {"data": {"id": "one"}}


@pytest.mark.asyncio
async def test_concurrent_first_document_allocations_are_consecutive(database_engine):
    first_locked = asyncio.Event()
    release_first = asyncio.Event()

    async def allocate_then_wait():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                number = await allocate_document_number(
                    session,
                    business_id=UAT_ID,
                    sequence_key="first-concurrent-orders",
                    prefix="ORD-",
                )
                first_locked.set()
                await release_first.wait()
                return number

    async def allocate_after_lock():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                return await allocate_document_number(
                    session,
                    business_id=UAT_ID,
                    sequence_key="first-concurrent-orders",
                    prefix="ORD-",
                )

    first = asyncio.create_task(allocate_then_wait())
    await first_locked.wait()
    second = asyncio.create_task(allocate_after_lock())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(second), timeout=0.1)
    release_first.set()
    assert {await first, await second} == {"ORD-000001", "ORD-000002"}


@pytest.mark.asyncio
async def test_concurrent_document_allocations_are_consecutive_after_initialization(
    database_engine,
):
    async with AsyncSession(database_engine) as session:
        assert await allocate_document_number(
            session, business_id=UAT_ID, sequence_key="concurrent-orders", prefix="ORD-"
        ) == "ORD-000001"
        await session.commit()

    first_locked = asyncio.Event()
    release_first = asyncio.Event()

    async def allocate_then_wait():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                number = await allocate_document_number(
                    session,
                    business_id=UAT_ID,
                    sequence_key="concurrent-orders",
                    prefix="ORD-",
                )
                first_locked.set()
                await release_first.wait()
                return number

    async def allocate_after_lock():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                return await allocate_document_number(
                    session,
                    business_id=UAT_ID,
                    sequence_key="concurrent-orders",
                    prefix="ORD-",
                )

    first = asyncio.create_task(allocate_then_wait())
    await first_locked.wait()
    second = asyncio.create_task(allocate_after_lock())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(second), timeout=0.1)
    release_first.set()
    assert {await first, await second} == {"ORD-000002", "ORD-000003"}


@pytest.mark.asyncio
async def test_audit_hashes_cover_the_complete_stored_rows(database_engine):
    async with AsyncSession(database_engine) as session:
        first_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.created",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state=None,
            after_state={"name": "one"},
            request_id="req-1",
        )
        second_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.updated",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state={"name": "one"},
            after_state={"name": "two"},
            request_id="req-2",
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, business_id, append_sequence, occurred_at, actor_type,
                           actor_user_id, actor_agent_id, action_key, resource_type,
                           resource_id, risk_level, request_id, ip_address, user_agent,
                           before_state, after_state, metadata, previous_hash, event_hash,
                           hash_format
                    FROM amoeba.audit_events
                    WHERE id IN (:first_id, :second_id)
                    """
                ),
                {"first_id": first_id, "second_id": second_id},
            )
        ).mappings().all()

    events = {row["id"]: row for row in rows}
    assert events[first_id]["hash_format"] == "amoeba.audit-event/v1"
    assert events[second_id]["hash_format"] == "amoeba.audit-event/v1"
    assert events[first_id]["event_hash"] == _independent_audit_hash(events[first_id])
    assert events[second_id]["event_hash"] == _independent_audit_hash(events[second_id])


@pytest.mark.asyncio
async def test_first_v1_event_explicitly_bridges_legacy_tail_and_detects_corruption(
    database_engine,
):
    legacy_id = uuid4()
    legacy_hash = b"l" * 32
    async with AsyncSession(database_engine) as session:
        await session.execute(
            text(
                """
                INSERT INTO amoeba.audit_events (
                    id, business_id, append_sequence, occurred_at, actor_type,
                    actor_user_id, action_key, risk_level, metadata, event_hash,
                    hash_format
                )
                VALUES (
                    :id, :business_id, 1, clock_timestamp(), 'user',
                    :actor_user_id, 'legacy.seeded', 'low', '{}'::jsonb, :event_hash,
                    'amoeba.audit-event/legacy-v0'
                )
                """
            ),
            {
                "id": legacy_id,
                "business_id": UAT_ID,
                "actor_user_id": PROFILE_ID,
                "event_hash": legacy_hash,
            },
        )
        successor_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.created",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state=None,
            after_state={"name": "one"},
            request_id="req-1",
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, business_id, append_sequence, occurred_at, actor_type,
                           actor_user_id, actor_agent_id, action_key, resource_type,
                           resource_id, risk_level, request_id, ip_address, user_agent,
                           before_state, after_state, metadata, previous_hash, event_hash,
                           hash_format
                    FROM amoeba.audit_events
                    WHERE id IN (:legacy_id, :successor_id)
                    """
                ),
                {"legacy_id": legacy_id, "successor_id": successor_id},
            )
        ).mappings().all()

    events = {row["id"]: row for row in rows}
    successor = events[successor_id]
    assert events[legacy_id]["hash_format"] == "amoeba.audit-event/legacy-v0"
    assert successor["hash_format"] == "amoeba.audit-event/v1"
    assert successor["previous_hash"] == legacy_hash
    assert successor["event_hash"] == _independent_audit_hash(successor)
    corrupted_successor = dict(successor)
    corrupted_successor["after_state"] = {"name": "tampered"}
    assert successor["event_hash"] != _independent_audit_hash(corrupted_successor)


@pytest.mark.asyncio
async def test_audit_append_uses_a_strictly_increasing_order_after_future_tail(
    database_engine,
):
    tail_id = uuid4()
    async with AsyncSession(database_engine) as session:
        await session.execute(
            text(
                """
                INSERT INTO amoeba.audit_events (
                    id, business_id, append_sequence, occurred_at, actor_type,
                    actor_user_id, action_key, risk_level, metadata, event_hash,
                    hash_format
                )
                VALUES (
                    :id, :business_id, 99, clock_timestamp() + interval '1 day', 'user',
                    :actor_user_id, 'seeded', 'low', '{}'::jsonb, :event_hash,
                    'amoeba.audit-event/legacy-v0'
                )
                """
            ),
            {
                "id": tail_id,
                "business_id": UAT_ID,
                "actor_user_id": PROFILE_ID,
                "event_hash": b"s" * 32,
            },
        )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        event_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.created",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state=None,
            after_state={"name": "one"},
            request_id="req-1",
        )
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, append_sequence, occurred_at, previous_hash
                    FROM amoeba.audit_events
                    WHERE id IN (:tail_id, :event_id)
                    """
                ),
                {"tail_id": tail_id, "event_id": event_id},
            )
        ).mappings().all()

    events = {row["id"]: row for row in rows}
    assert events[event_id]["append_sequence"] == 100
    assert events[event_id]["occurred_at"] > events[tail_id]["occurred_at"]
    assert events[event_id]["previous_hash"] == b"s" * 32


@pytest.mark.asyncio
async def test_audit_append_uses_append_order_when_prior_timestamps_tie(database_engine):
    first_id = UUID(int=1)
    second_id = UUID(int=2)
    async with AsyncSession(database_engine) as session:
        for event_id, append_sequence, event_hash in (
            (first_id, 1, b"a" * 32),
            (second_id, 2, b"b" * 32),
        ):
            await session.execute(
                text(
                    """
                    INSERT INTO amoeba.audit_events (
                        id, business_id, append_sequence, occurred_at, actor_type,
                        actor_user_id, action_key, risk_level, metadata, event_hash,
                        hash_format
                    )
                    VALUES (
                        :id, :business_id, :append_sequence, '2040-01-01T00:00:00Z',
                        'user', :actor_user_id, 'seeded', 'low', '{}'::jsonb, :event_hash,
                        'amoeba.audit-event/legacy-v0'
                    )
                    """
                ),
                {
                    "id": event_id,
                    "business_id": UAT_ID,
                    "append_sequence": append_sequence,
                    "actor_user_id": PROFILE_ID,
                    "event_hash": event_hash,
                },
            )
        await session.commit()

    async with AsyncSession(database_engine) as session:
        event_id = await append_audit_event(
            session,
            business_id=UAT_ID,
            principal=PRINCIPAL,
            action_key="vendor.created",
            resource_type="vendor",
            resource_id=uuid4(),
            before_state=None,
            after_state={"name": "one"},
            request_id="req-1",
        )
        event = (
            await session.execute(
                text(
                    """
                    SELECT append_sequence, previous_hash
                    FROM amoeba.audit_events
                    WHERE id = :id
                    """
                ),
                {"id": event_id},
            )
        ).mappings().one()

    assert event["append_sequence"] == 3
    assert event["previous_hash"] == b"b" * 32


@pytest.mark.asyncio
async def test_concurrent_audit_appends_produce_one_tail(database_engine):
    first_locked = asyncio.Event()
    release_first = asyncio.Event()

    async def append_then_wait():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                event_id = await append_audit_event(
                    session,
                    business_id=UAT_ID,
                    principal=PRINCIPAL,
                    action_key="vendor.created",
                    resource_type="vendor",
                    resource_id=uuid4(),
                    before_state=None,
                    after_state={"name": "one"},
                    request_id="req-1",
                )
                first_locked.set()
                await release_first.wait()
                return event_id

    async def append_after_lock():
        async with AsyncSession(database_engine) as session:
            async with session.begin():
                return await append_audit_event(
                    session,
                    business_id=UAT_ID,
                    principal=PRINCIPAL,
                    action_key="vendor.created",
                    resource_type="vendor",
                    resource_id=uuid4(),
                    before_state=None,
                    after_state={"name": "two"},
                    request_id="req-2",
                )

    first = asyncio.create_task(append_then_wait())
    await first_locked.wait()
    second = asyncio.create_task(append_after_lock())
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.shield(second), timeout=0.1)
    release_first.set()
    first_id, second_id = await first, await second

    async with AsyncSession(database_engine) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, append_sequence, previous_hash, event_hash
                    FROM amoeba.audit_events
                    WHERE id IN (:first_id, :second_id)
                    """
                ),
                {"first_id": first_id, "second_id": second_id},
            )
        ).mappings().all()

    events = {row["id"]: row for row in rows}
    assert events[first_id]["append_sequence"] == 1
    assert events[second_id]["append_sequence"] == 2
    assert events[second_id]["previous_hash"] == events[first_id]["event_hash"]


@pytest.mark.asyncio
async def test_two_businesses_allocate_independent_first_document_numbers(database_engine):
    second_business_id = uuid4()
    async with AsyncSession(database_engine) as session:
        await _insert_business(session, second_business_id, "Second Business")
        first_number = await allocate_document_number(
            session, business_id=UAT_ID, sequence_key="orders", prefix="ORD-"
        )
        second_number = await allocate_document_number(
            session, business_id=second_business_id, sequence_key="orders", prefix="ORD-"
        )

    assert first_number == "ORD-000001"
    assert second_number == "ORD-000001"
