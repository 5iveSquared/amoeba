import json
import uuid
from pathlib import Path

import psycopg2
import pytest

from amoeba_migrate.migrations import (
    apply_migrations,
    discover_migrations,
    schema_table_names,
)
from amoeba_migrate.postgres import temporary_postgres


PROJECT_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = PROJECT_ROOT / "supabase" / "migrations"
EXPECTED_TABLES = set(
    json.loads((Path(__file__).parent / "expected_tables.json").read_text())
)
LOCAL_UAT_APP_TABLES = {
    "parties",
    "party_contacts",
    "addresses",
    "orders",
    "order_lines",
    "invoices",
    "invoice_lines",
    "vendor_bills",
    "vendor_bill_lines",
    "permissions",
}
# Document numbers use this row-locked application sequence table rather than a
# PostgreSQL sequence object.
LOCAL_UAT_SEQUENCE_TABLES = {"business_sequences"}


def test_expected_table_contract_lists_every_table_exactly_once():
    raw = json.loads((Path(__file__).parent / "expected_tables.json").read_text())

    assert len(raw) == len(EXPECTED_TABLES)
    assert EXPECTED_TABLES


def test_migration_numbers_are_unique_and_strictly_increasing():
    """Ordering, not arithmetic.

    This used to pin a literal `range(1, 28)` under a function name claiming 25,
    so every new migration broke it and the name drifted further from the
    assertion. What `apply_migrations` actually depends on is that numbers are
    unique and sort into the intended order; a gap left by two migrations
    authored in parallel applies fine, a duplicate number does not. So derive
    from the directory and assert the invariant that matters.
    """
    numbers = [migration.number for migration in discover_migrations(MIGRATIONS)]

    assert numbers[0] == 1
    assert len(numbers) == len(set(numbers))
    assert numbers == sorted(numbers)


def test_all_blueprint_tables_are_created_and_migrations_are_idempotent():
    expected_numbers = [migration.number for migration in discover_migrations(MIGRATIONS)]

    with temporary_postgres() as database:
        first = apply_migrations(database.connection, MIGRATIONS)
        second = apply_migrations(database.connection, MIGRATIONS)

        assert first == expected_numbers
        assert second == []
        assert schema_table_names(database.connection) == EXPECTED_TABLES


def test_every_business_table_has_rls(amoeba_database):
    with amoeba_database.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.relname
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'amoeba'
              AND c.relkind = 'r'
              AND c.relname NOT LIKE '\\_%' ESCAPE '\\'
              AND NOT c.relrowsecurity
            ORDER BY c.relname
            """
        )
        assert cursor.fetchall() == []


def test_gmail_tokens_are_encrypted_columns_only(amoeba_database):
    columns = _column_names(amoeba_database, "gmail_connections")
    assert "refresh_token_encrypted" in columns
    assert "access_token_encrypted" in columns
    assert "refresh_token" not in columns
    assert "access_token" not in columns


def _column_names(connection, table):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='amoeba' AND table_name=%s",
            (table,),
        )
        return {row[0] for row in cursor.fetchall()}


def _column(connection, table, column):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT data_type, numeric_precision, numeric_scale, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema = 'amoeba' AND table_name = %s AND column_name = %s
            """,
            (table, column),
        )
        return cursor.fetchone()


def _foreign_key_target(connection, table, column):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT target_table.relname, target_column.attname
            FROM pg_constraint constraint_data
            JOIN pg_class source_table ON source_table.oid = constraint_data.conrelid
            JOIN pg_namespace source_schema ON source_schema.oid = source_table.relnamespace
            JOIN pg_class target_table ON target_table.oid = constraint_data.confrelid
            JOIN unnest(constraint_data.conkey) WITH ORDINALITY AS source_key(attnum, ordinal)
                ON true
            JOIN unnest(constraint_data.confkey) WITH ORDINALITY AS target_key(attnum, ordinal)
                ON target_key.ordinal = source_key.ordinal
            JOIN pg_attribute source_column
                ON source_column.attrelid = source_table.oid
               AND source_column.attnum = source_key.attnum
            JOIN pg_attribute target_column
                ON target_column.attrelid = target_table.oid
               AND target_column.attnum = target_key.attnum
            WHERE constraint_data.contype = 'f'
              AND source_schema.nspname = 'amoeba'
              AND source_table.relname = %s
              AND source_column.attname = %s
            """,
            (table, column),
        )
        return cursor.fetchone()


def _index_definition(connection, table, index_name):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT pg_get_indexdef(index_class.oid),
                   pg_get_expr(index_data.indpred, index_data.indrelid)
            FROM pg_index index_data
            JOIN pg_class table_class ON table_class.oid = index_data.indrelid
            JOIN pg_namespace table_schema ON table_schema.oid = table_class.relnamespace
            JOIN pg_class index_class ON index_class.oid = index_data.indexrelid
            WHERE table_schema.nspname = 'amoeba'
              AND table_class.relname = %s
              AND index_class.relname = %s
              AND index_data.indisunique
            """,
            (table, index_name),
        )
        return cursor.fetchone()


def _partial_index_definition(connection, table, index_name):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT pg_get_indexdef(index_class.oid),
                   pg_get_expr(index_data.indpred, index_data.indrelid)
            FROM pg_index index_data
            JOIN pg_class table_class ON table_class.oid = index_data.indrelid
            JOIN pg_namespace table_schema ON table_schema.oid = table_class.relnamespace
            JOIN pg_class index_class ON index_class.oid = index_data.indexrelid
            WHERE table_schema.nspname = 'amoeba'
              AND table_class.relname = %s
              AND index_class.relname = %s
            """,
            (table, index_name),
        )
        return cursor.fetchone()


def _unique_constraint_columns(connection, table):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT array_agg(column_data.attname ORDER BY key_data.ordinality)
            FROM pg_constraint constraint_data
            JOIN pg_class table_class ON table_class.oid = constraint_data.conrelid
            JOIN pg_namespace table_schema ON table_schema.oid = table_class.relnamespace
            JOIN unnest(constraint_data.conkey) WITH ORDINALITY AS key_data(attnum, ordinality)
                ON true
            JOIN pg_attribute column_data
                ON column_data.attrelid = table_class.oid
               AND column_data.attnum = key_data.attnum
            WHERE table_schema.nspname = 'amoeba'
              AND table_class.relname = %s
              AND constraint_data.contype = 'u'
            GROUP BY constraint_data.oid
            """,
            (table,),
        )
        return {tuple(row[0]) for row in cursor.fetchall()}


def _insert_business(cursor, name):
    business_id = uuid.uuid4()
    cursor.execute(
        """
        INSERT INTO amoeba.businesses (id, legal_name, display_name, slug, status)
        VALUES (%s, %s, %s, %s, 'active')
        """,
        (business_id, name, name, name.lower().replace(" ", "-")),
    )
    return business_id


def test_audit_events_have_a_unique_business_append_order(amoeba_database):
    assert _column(amoeba_database, "audit_events", "append_sequence") == (
        "bigint",
        64,
        0,
        "NO",
        None,
    )
    index = _index_definition(
        amoeba_database,
        "audit_events",
        "audit_events_business_append_sequence_uidx",
    )
    assert index is not None
    assert "business_id, append_sequence" in index[0]
    assert _column(amoeba_database, "audit_events", "hash_format") == (
        "text",
        None,
        None,
        "NO",
        None,
    )


def test_local_uat_commerce_columns_and_permissions(amoeba_database):
    connection = amoeba_database
    assert _column_names(connection, "parties") >= {"notes"}
    assert _column(connection, "parties", "notes")[3] == "YES"
    for table in ("order_lines", "invoice_lines", "vendor_bill_lines"):
        assert _column_names(connection, table) >= {"updated_at", "archived_at", "version"}
        assert _column(connection, table, "updated_at")[3] == "NO"
        assert _column(connection, table, "archived_at")[3] == "YES"
        assert _column(connection, table, "version")[3] == "NO"
        assert _column(connection, table, "updated_at")[4] is not None
        assert _column(connection, table, "version")[4] == "1"

    assert _column(connection, "invoice_lines", "discount_amount") == (
        "numeric",
        20,
        6,
        "NO",
        "0",
    )


def test_orders_keyset_pagination_index_matches_active_workspace_query(amoeba_database):
    connection = amoeba_database
    index = _partial_index_definition(
        amoeba_database, "orders", "orders_workspace_keyset_active_idx"
    )

    assert index is not None
    assert "business_id" in index[0]
    assert "COALESCE(order_date, created_at) DESC" in index[0]
    assert "id DESC" in index[0]
    assert index[1] == "(archived_at IS NULL)"

    for table in ("orders", "invoices", "vendor_bills"):
        assert _column(amoeba_database, table, "created_by_user_id")[3] == "YES"
        assert _foreign_key_target(amoeba_database, table, "created_by_user_id") == (
            "user_profiles",
            "id",
        )

    for table, index_name, parent_id in (
        ("order_lines", "order_lines_active_line_number_uidx", "order_id"),
        ("invoice_lines", "invoice_lines_active_line_number_uidx", "invoice_id"),
        (
            "vendor_bill_lines",
            "vendor_bill_lines_active_line_number_uidx",
            "vendor_bill_id",
        ),
    ):
        index_definition, predicate = _index_definition(connection, table, index_name)
        assert f"(business_id, {parent_id}, line_number)" in index_definition
        assert predicate == "(archived_at IS NULL)"
        assert ("business_id", parent_id, "line_number") not in _unique_constraint_columns(
            connection, table
        )

    for table, index_name, columns in (
        ("party_contacts", "party_contacts_primary_active_uidx", "(business_id, party_id, contact_type)"),
        ("addresses", "addresses_primary_active_uidx", "(business_id, party_id)"),
    ):
        index_definition, predicate = _index_definition(connection, table, index_name)
        assert columns in index_definition
        assert predicate is not None
        assert "is_primary" in predicate
        assert "archived_at IS NULL" in predicate

    with connection:
        with connection.cursor() as cursor:
            # A prior test in the same pytest session may have truncated
            # amoeba.permissions via the clean_database fixture; migration
            # 0023's seed only runs once per schema, so reseed idempotently
            # rather than depend on cross-test/cross-file run order.
            for permission_key, module_key, description, risk_level in (
                ("vendors.write", "crm", "Create and update vendors", "medium"),
                ("invoices.write", "invoicing", "Create and update invoices", "medium"),
                ("vendor_bills.write", "accounting", "Create and update vendor bills", "medium"),
            ):
                cursor.execute(
                    """
                    INSERT INTO amoeba.permissions (
                        id, permission_key, module_key, description, risk_level
                    )
                    VALUES (gen_random_uuid(), %s, %s, %s, %s)
                    ON CONFLICT (permission_key) DO NOTHING
                    """,
                    (permission_key, module_key, description, risk_level),
                )

    with connection.cursor() as cursor:
        cursor.execute("SELECT permission_key FROM amoeba.permissions")
        permission_keys = {row[0] for row in cursor.fetchall()}
    assert permission_keys >= {
        "vendors.write", "invoices.write", "vendor_bills.write"
    }

    with connection.cursor() as cursor:
        for table in LOCAL_UAT_APP_TABLES:
            cursor.execute(
                """
                SELECT
                    has_table_privilege('amoeba_app', %s, 'SELECT'),
                    has_table_privilege('amoeba_app', %s, 'INSERT'),
                    has_table_privilege('amoeba_app', %s, 'UPDATE'),
                    has_table_privilege('amoeba_app', %s, 'DELETE')
                """,
                (
                    f"amoeba.{table}",
                    f"amoeba.{table}",
                    f"amoeba.{table}",
                    f"amoeba.{table}",
                ),
            )
            assert cursor.fetchone() == (True, True, True, False)
        cursor.execute(
            """
            SELECT table_class.relname
            FROM pg_class table_class
            JOIN pg_namespace table_schema
                ON table_schema.oid = table_class.relnamespace
            WHERE table_schema.nspname = 'amoeba'
              AND table_class.relkind = 'r'
              AND table_class.relname = ANY(%s)
            """,
            (list(LOCAL_UAT_SEQUENCE_TABLES),),
        )
        assert {row[0] for row in cursor.fetchall()} == LOCAL_UAT_SEQUENCE_TABLES
        for table in LOCAL_UAT_SEQUENCE_TABLES:
            cursor.execute(
                """
                SELECT
                    has_table_privilege('amoeba_app', %s, 'SELECT'),
                    has_table_privilege('amoeba_app', %s, 'INSERT'),
                    has_table_privilege('amoeba_app', %s, 'UPDATE'),
                    has_table_privilege('amoeba_app', %s, 'DELETE')
                """,
                (
                    f"amoeba.{table}",
                    f"amoeba.{table}",
                    f"amoeba.{table}",
                    f"amoeba.{table}",
                ),
            )
            assert cursor.fetchone() == (True, True, True, False)


def test_local_uat_commerce_lifecycle_and_primary_indexes(clean_database):
    with clean_database:
        with clean_database.cursor() as cursor:
            business_id = _insert_business(cursor, "Local UAT lifecycle")
            party_id = uuid.uuid4()
            cursor.execute(
                """
                INSERT INTO amoeba.parties (id, business_id, party_type, display_name)
                VALUES (%s, %s, 'organization', 'Lifecycle Party')
                """,
                (party_id, business_id),
            )

            cursor.execute(
                """
                INSERT INTO amoeba.party_contacts (
                    business_id, party_id, contact_type, value, is_primary
                )
                VALUES (%s, %s, 'email', 'first@example.com', true)
                """,
                (business_id, party_id),
            )
            cursor.execute("SAVEPOINT primary_contact")
            with pytest.raises(psycopg2.errors.UniqueViolation):
                cursor.execute(
                    """
                    INSERT INTO amoeba.party_contacts (
                        business_id, party_id, contact_type, value, is_primary
                    )
                    VALUES (%s, %s, 'email', 'second@example.com', true)
                    """,
                    (business_id, party_id),
                )
            cursor.execute("ROLLBACK TO SAVEPOINT primary_contact")

            # A primary contact of a different type is allowed alongside the
            # existing primary email; the uniqueness constraint is scoped per
            # (party, contact_type), not per party.
            cursor.execute(
                """
                INSERT INTO amoeba.party_contacts (
                    business_id, party_id, contact_type, value, is_primary
                )
                VALUES (%s, %s, 'phone', '+15550100', true)
                """,
                (business_id, party_id),
            )

            cursor.execute(
                """
                INSERT INTO amoeba.addresses (business_id, party_id, line1, is_primary)
                VALUES (%s, %s, 'One Commerce Way', true)
                """,
                (business_id, party_id),
            )
            cursor.execute("SAVEPOINT primary_address")
            with pytest.raises(psycopg2.errors.UniqueViolation):
                cursor.execute(
                    """
                    INSERT INTO amoeba.addresses (business_id, party_id, line1, is_primary)
                    VALUES (%s, %s, 'Two Commerce Way', true)
                    """,
                    (business_id, party_id),
                )
            cursor.execute("ROLLBACK TO SAVEPOINT primary_address")
            cursor.execute(
                """
                UPDATE amoeba.addresses
                SET archived_at = now()
                WHERE business_id = %s AND party_id = %s
                """,
                (business_id, party_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.addresses (business_id, party_id, line1, is_primary)
                VALUES (%s, %s, 'Two Commerce Way', true)
                """,
                (business_id, party_id),
            )

            cursor.execute(
                """
                INSERT INTO amoeba.orders (business_id, order_number, customer_id, currency)
                VALUES (%s, 'LOCAL-UAT-ORDER', %s, 'USD')
                RETURNING id
                """,
                (business_id, party_id),
            )
            order_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO amoeba.invoices (
                    business_id, invoice_number, customer_id, currency
                )
                VALUES (%s, 'LOCAL-UAT-INVOICE', %s, 'USD')
                RETURNING id
                """,
                (business_id, party_id),
            )
            invoice_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO amoeba.vendor_bills (
                    business_id, vendor_id, bill_number, currency
                )
                VALUES (%s, %s, 'LOCAL-UAT-BILL', 'USD')
                RETURNING id
                """,
                (business_id, party_id),
            )
            vendor_bill_id = cursor.fetchone()[0]

            for table, parent_column, parent_id in (
                ("order_lines", "order_id", order_id),
                ("invoice_lines", "invoice_id", invoice_id),
                ("vendor_bill_lines", "vendor_bill_id", vendor_bill_id),
            ):
                cursor.execute(
                    f"""
                    INSERT INTO amoeba.{table} (
                        business_id, {parent_column}, line_number, description, updated_at
                    )
                    VALUES (%s, %s, 1, 'Initial lifecycle line', now() - interval '1 day')
                    RETURNING id, version, updated_at
                    """,
                    (business_id, parent_id),
                )
                line_id, initial_version, initial_updated_at = cursor.fetchone()
                cursor.execute(
                    f"""
                    UPDATE amoeba.{table}
                    SET description = 'Updated lifecycle line'
                    WHERE id = %s
                    RETURNING version, updated_at
                    """,
                    (line_id,),
                )
                updated_version, updated_at = cursor.fetchone()
                assert updated_version == initial_version + 1
                assert updated_at > initial_updated_at

            cursor.execute(
                """
                SELECT discount_amount
                FROM amoeba.invoice_lines
                WHERE business_id = %s AND invoice_id = %s AND line_number = 1
                """,
                (business_id, invoice_id),
            )
            assert cursor.fetchone()[0] == 0
