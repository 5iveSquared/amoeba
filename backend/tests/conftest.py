import os
from contextlib import ExitStack
from pathlib import Path

import pytest
from psycopg2.extras import register_uuid

from amoeba_migrate.migrations import apply_migrations
from amoeba_migrate.postgres import temporary_postgres


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = PROJECT_ROOT / "supabase" / "migrations"
register_uuid()

#: Set to "1" to turn an unavailable harness back into a hard error. CI should
#: set this on the job that is supposed to run the database-backed suite, so an
#: infrastructure regression cannot hide as a wall of skips.
REQUIRE_DATABASE_TESTS = "AMOEBA_REQUIRE_DATABASE_TESTS"


def _database_tests_required() -> bool:
    return os.environ.get(REQUIRE_DATABASE_TESTS, "") == "1"


def _unavailable(harness: str, error: Exception) -> None:
    """Skip (or re-raise) when a local database harness cannot be built."""
    if _database_tests_required():
        raise error
    pytest.skip(
        f"{harness} unavailable: {type(error).__name__}: {error}. "
        f"Set {REQUIRE_DATABASE_TESTS}=1 to make this a failure."
    )


@pytest.fixture(scope="session")
def amoeba_database():
    """A throwaway cluster with every migration applied.

    Building it needs PostgreSQL server binaries on PATH and a migration set the
    cluster accepts. When either is missing there is nothing for these tests to
    assert against, so they skip with the reason attached rather than erroring
    out with an opaque psycopg2 traceback repeated 80 times.
    """
    stack = ExitStack()
    try:
        database = stack.enter_context(temporary_postgres())
        apply_migrations(database.connection, MIGRATIONS)
    except Exception as error:  # noqa: BLE001 - any harness failure is a skip
        stack.close()
        _unavailable("PostgreSQL harness", error)
        raise
    try:
        yield database.connection
    finally:
        stack.close()


@pytest.fixture()
def clean_database(amoeba_database):
    connection = amoeba_database
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                DO $$
                DECLARE item record;
                BEGIN
                    FOR item IN
                        SELECT tablename
                        FROM pg_tables
                        WHERE schemaname = 'amoeba'
                          AND tablename NOT LIKE '\\_%' ESCAPE '\\'
                    LOOP
                        EXECUTE format(
                            'TRUNCATE TABLE amoeba.%I CASCADE',
                            item.tablename
                        );
                    END LOOP;
                END
                $$;
                """
            )
            cursor.execute(
                """
                INSERT INTO amoeba.source_systems (
                    id, system_key, system_type, name, source_version, status
                )
                VALUES (
                    '6e5d9cde-f041-5b25-a23a-cb2cd5ca0af9',
                    'odoo_import',
                    'odoo',
                    'Odoo import',
                    '17',
                    'active'
                )
                """
            )
    return connection
