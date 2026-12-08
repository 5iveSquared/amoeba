from pathlib import Path
from uuid import uuid4

import psycopg2
import pytest

from amoeba_migrate.migrations import apply_migrations, discover_migrations
from amoeba_migrate.postgres import temporary_postgres


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = PROJECT_ROOT / "supabase" / "migrations"
LEGACY_HASH_FORMAT = "amoeba.audit-event/legacy-v0"


def _migrations_through_23(tmp_path):
    legacy_migrations = tmp_path / "migrations"
    legacy_migrations.mkdir()
    for migration in discover_migrations(MIGRATIONS):
        if migration.number <= 23:
            (legacy_migrations / migration.path.name).write_bytes(
                migration.path.read_bytes()
            )
    return legacy_migrations


def _insert_business(cursor):
    business_id = uuid4()
    cursor.execute(
        """
        INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, status)
        VALUES (%s, 'Legacy Audit', 'Legacy Audit', %s, 'active')
        """,
        (business_id, f"legacy-audit-{business_id}"),
    )
    return business_id


def _insert_legacy_event(
    cursor,
    *,
    business_id,
    event_hash,
    previous_hash,
    occurred_at,
):
    cursor.execute(
        """
        INSERT INTO amoeba.audit_events (
            id, business_id, occurred_at, actor_type, action_key,
            previous_hash, event_hash
        )
        VALUES (%s, %s, %s, 'system', 'legacy.event', %s, %s)
        """,
        (uuid4(), business_id, occurred_at, previous_hash, event_hash),
    )


def _assert_0024_rolled_back(connection):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM information_schema.columns
                WHERE table_schema = 'amoeba'
                  AND table_name = 'audit_events'
                  AND column_name = 'append_sequence'
            )
            """
        )
        assert cursor.fetchone()[0] is False
        cursor.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM pg_trigger
                WHERE tgrelid = 'amoeba.audit_events'::regclass
                  AND tgname = 'audit_events_immutable'
                  AND NOT tgisinternal
            )
            """
        )
        assert cursor.fetchone()[0] is True
        cursor.execute("SELECT 1 FROM amoeba._schema_migrations WHERE number = 24")
        assert cursor.fetchone() is None


def test_0024_backfills_valid_legacy_chain_by_hash_not_timestamp(tmp_path):
    with temporary_postgres() as database:
        legacy_migrations = _migrations_through_23(tmp_path)
        apply_migrations(database.connection, legacy_migrations)
        root_hash = b"a" * 32
        successor_hash = b"b" * 32
        with database.connection:
            with database.connection.cursor() as cursor:
                business_id = _insert_business(cursor)
                _insert_legacy_event(
                    cursor,
                    business_id=business_id,
                    event_hash=root_hash,
                    previous_hash=None,
                    occurred_at="2040-01-02T00:00:00Z",
                )
                _insert_legacy_event(
                    cursor,
                    business_id=business_id,
                    event_hash=successor_hash,
                    previous_hash=root_hash,
                    occurred_at="2040-01-01T00:00:00Z",
                )

        # Everything from 0024 onward is outstanding here, because the fixture
        # above deliberately stops at 0023. This used to pin `== [24]`, which
        # only held while 0024 was the newest migration in the tree.
        applied = apply_migrations(database.connection, MIGRATIONS)
        assert applied[0] == 24
        assert applied == sorted(applied)

        with database.connection:
            with database.connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT append_sequence, hash_format, event_hash
                    FROM amoeba.audit_events
                    WHERE business_id = %s
                    ORDER BY append_sequence
                    """,
                    (business_id,),
                )
                rows = cursor.fetchall()
                assert [
                    (append_sequence, hash_format, bytes(event_hash))
                    for append_sequence, hash_format, event_hash in rows
                ] == [
                    (1, LEGACY_HASH_FORMAT, root_hash),
                    (2, LEGACY_HASH_FORMAT, successor_hash),
                ]
                with pytest.raises(psycopg2.errors.RaiseException):
                    cursor.execute(
                        """
                        UPDATE amoeba.audit_events
                        SET action_key = 'changed'
                        WHERE business_id = %s
                        """,
                        (business_id,),
                    )


@pytest.mark.parametrize(
    "shape",
    ["fork", "cycle", "gap"],
)
def test_0024_rejects_malformed_legacy_hash_topology_and_restores_trigger(
    tmp_path, shape
):
    with temporary_postgres() as database:
        legacy_migrations = _migrations_through_23(tmp_path)
        apply_migrations(database.connection, legacy_migrations)
        with database.connection:
            with database.connection.cursor() as cursor:
                business_id = _insert_business(cursor)
                if shape == "fork":
                    _insert_legacy_event(
                        cursor,
                        business_id=business_id,
                        event_hash=b"a" * 32,
                        previous_hash=None,
                        occurred_at="2040-01-01T00:00:00Z",
                    )
                    for event_hash in (b"b" * 32, b"c" * 32):
                        _insert_legacy_event(
                            cursor,
                            business_id=business_id,
                            event_hash=event_hash,
                            previous_hash=b"a" * 32,
                            occurred_at="2040-01-02T00:00:00Z",
                        )
                elif shape == "cycle":
                    _insert_legacy_event(
                        cursor,
                        business_id=business_id,
                        event_hash=b"a" * 32,
                        previous_hash=None,
                        occurred_at="2040-01-01T00:00:00Z",
                    )
                    _insert_legacy_event(
                        cursor,
                        business_id=business_id,
                        event_hash=b"b" * 32,
                        previous_hash=b"c" * 32,
                        occurred_at="2040-01-02T00:00:00Z",
                    )
                    _insert_legacy_event(
                        cursor,
                        business_id=business_id,
                        event_hash=b"c" * 32,
                        previous_hash=b"b" * 32,
                        occurred_at="2040-01-03T00:00:00Z",
                    )
                else:
                    _insert_legacy_event(
                        cursor,
                        business_id=business_id,
                        event_hash=b"a" * 32,
                        previous_hash=None,
                        occurred_at="2040-01-01T00:00:00Z",
                    )
                    _insert_legacy_event(
                        cursor,
                        business_id=business_id,
                        event_hash=b"b" * 32,
                        previous_hash=b"z" * 32,
                        occurred_at="2040-01-02T00:00:00Z",
                    )

        with pytest.raises(psycopg2.Error):
            apply_migrations(database.connection, MIGRATIONS)

        _assert_0024_rolled_back(database.connection)
