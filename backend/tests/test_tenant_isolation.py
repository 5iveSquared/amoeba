import uuid
from pathlib import Path

import psycopg2
import pytest

MIGRATIONS = Path(__file__).resolve().parents[2] / "supabase" / "migrations"


def _business(cursor, name):
    business_id = uuid.uuid4()
    cursor.execute(
        """
        INSERT INTO amoeba.businesses (
            id, legal_name, display_name, slug, status
        )
        VALUES (%s, %s, %s, %s, 'active')
        """,
        (business_id, name, name, name.lower().replace(" ", "-")),
    )
    return business_id


def test_composite_foreign_keys_reject_cross_business_order_customer(clean_database):
    with clean_database:
        with clean_database.cursor() as cursor:
            first = _business(cursor, "First")
            second = _business(cursor, "Second")
            party_id = uuid.uuid4()
            cursor.execute(
                """
                INSERT INTO amoeba.parties (
                    id, business_id, party_type, display_name
                )
                VALUES (%s, %s, 'person', 'Second Customer')
                """,
                (party_id, second),
            )
            with pytest.raises(psycopg2.errors.ForeignKeyViolation):
                cursor.execute(
                    """
                    INSERT INTO amoeba.orders (
                        business_id, order_number, customer_id, currency
                    )
                    VALUES (%s, 'ORD-1', %s, 'USD')
                    """,
                    (first, party_id),
                )


def test_rls_exposes_only_current_business(clean_database):
    with clean_database:
        with clean_database.cursor() as cursor:
            first = _business(cursor, "RLS First")
            second = _business(cursor, "RLS Second")
            cursor.execute("SET ROLE amoeba_app")
            cursor.execute("SELECT set_config('app.business_id', %s, true)", (str(first),))
            cursor.execute("SELECT id FROM amoeba.businesses ORDER BY id")
            assert cursor.fetchall() == [(first,)]
            cursor.execute("RESET ROLE")
            assert first != second


def test_app_role_uses_narrow_authorization_directory_before_tenant_context(
    clean_database,
):
    user_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    membership_id = uuid.uuid4()
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.user_profiles (
                    id, display_name, status
                )
                VALUES
                    (%s, 'Directory User', 'active'),
                    (%s, 'Other User', 'active')
                """,
                (user_id, other_user_id),
            )
            first = _business(cursor, "Directory First")
            second = _business(cursor, "Directory Second")
            cursor.execute(
                """
                INSERT INTO amoeba.business_memberships (
                    id, business_id, user_id, status
                )
                VALUES
                    (%s, %s, %s, 'active'),
                    (%s, %s, %s, 'suspended')
                """,
                (
                    membership_id,
                    first,
                    user_id,
                    uuid.uuid4(),
                    second,
                    user_id,
                ),
            )

            cursor.execute("SET ROLE amoeba_app")
            cursor.execute("SELECT id FROM amoeba.business_memberships")
            assert cursor.fetchall() == []
            cursor.execute("RESET ROLE")
            cursor.execute(
                """
                SELECT membership_id, business_id, display_name
                FROM amoeba.authorized_business_directory(%s, NULL)
                """,
                (user_id,),
            )
            assert cursor.fetchall() == [
                (membership_id, first, "Directory First")
            ]


def test_gmail_tables_are_tenant_isolated(clean_database):
    with clean_database:
        with clean_database.cursor() as cursor:
            first = _business(cursor, "Gmail First")
            second = _business(cursor, "Gmail Second")
            cursor.execute(
                """
                INSERT INTO amoeba.gmail_connections
                    (business_id, gmail_address, refresh_token_encrypted, access_token_encrypted)
                VALUES (%s, 'first@example.com', decode('00', 'hex'), decode('00', 'hex'))
                """, (first,)
            )
            cursor.execute(
                """
                INSERT INTO amoeba.gmail_sender_trust
                    (business_id, sender_email)
                VALUES (%s, 'vendor@example.com')
                """, (first,)
            )
            cursor.execute(
                """
                INSERT INTO amoeba.email_inbox_items
                    (business_id, gmail_message_id, sender_email)
                VALUES (%s, 'message-1', 'vendor@example.com')
                """, (first,)
            )

            cursor.execute("SET ROLE amoeba_app")
            cursor.execute("SELECT set_config('app.business_id', %s, true)", (str(second),))
            for table in ("gmail_connections", "gmail_sender_trust", "email_inbox_items"):
                cursor.execute(f"SELECT business_id FROM amoeba.{table}")
                assert cursor.fetchall() == []
            cursor.execute("RESET ROLE")


def test_authorization_directory_has_locked_security_contract(clean_database):
    with clean_database.cursor() as cursor:
        cursor.execute(
            """
            SELECT
                p.prosecdef,
                p.proconfig,
                EXISTS (
                    SELECT 1
                    FROM aclexplode(
                        coalesce(p.proacl, acldefault('f', p.proowner))
                    ) AS privilege
                    WHERE privilege.grantee = 0
                      AND privilege.privilege_type = 'EXECUTE'
                ) AS public_execute,
                has_function_privilege('amoeba_app', p.oid, 'EXECUTE')
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'amoeba'
              AND p.proname = 'authorized_business_directory'
            """
        )
        (
            security_definer,
            configuration,
            public_execute,
            app_execute,
        ) = cursor.fetchone()

    assert security_definer is True
    assert configuration == [
        "search_path=pg_catalog",
        "row_security=off",
    ]
    assert public_execute is False
    assert app_execute is True


def test_supabase_owner_can_assume_but_does_not_inherit_app_role(clean_database):
    # `pg_auth_members.set_option` / `.inherit_option` were added in PostgreSQL
    # 16. On an older local cluster the query is a hard error rather than a
    # meaningful result, so state that instead of failing on syntax.
    if clean_database.server_version < 160000:
        pytest.skip(
            "pg_auth_members.set_option requires PostgreSQL 16; local cluster is "
            f"{clean_database.server_version}"
        )
    # Migration 0022 makes the grant conditional on a `postgres` role existing,
    # because `initdb` names the superuser after the OS user unless told
    # otherwise — on a CI runner that is `runner`, not `postgres`. Asserting the
    # grant unconditionally tests the cluster's naming rather than the migration.
    with clean_database.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = 'postgres'")
        if cursor.fetchone() is None:
            pytest.skip("no `postgres` role on this cluster, so 0022 grants nothing")

        cursor.execute(
            """
            SELECT am.set_option, am.inherit_option
            FROM pg_auth_members am
            JOIN pg_roles granted_role ON granted_role.oid = am.roleid
            JOIN pg_roles member_role ON member_role.oid = am.member
            WHERE granted_role.rolname = 'amoeba_app'
              AND member_role.rolname = 'postgres'
            """
        )
        membership_options = cursor.fetchone()

    # SET TRUE lets the owner assume the role deliberately; INHERIT FALSE means
    # it does not silently carry the role's privileges the rest of the time.
    assert membership_options == (True, False)


def test_supabase_owner_can_assume_but_does_not_inherit_worker_role(clean_database):
    """Background work (Gmail push, scheduled jobs, the task runner) runs as
    `amoeba_worker`, entered with `SET LOCAL ROLE`. On Supabase the app logs in
    as `postgres`, which is not a superuser, so without this grant every one of
    those paths fails with "permission denied to set role" — which production
    did, and why no scheduled job there ever ran.

    The test cluster's superuser can assume anything, which hid it. So this
    builds the Supabase shape inside a transaction that is rolled back: a
    non-superuser `postgres` (unless the cluster already has one), the grant,
    and then the real move — `postgres` taking `amoeba_worker`.
    """
    if clean_database.server_version < 160000:
        pytest.skip(
            "pg_auth_members.set_option requires PostgreSQL 16; local cluster is "
            f"{clean_database.server_version}"
        )
    migration = (MIGRATIONS / "0060_worker_role_assumption.sql").read_text()
    try:
        with clean_database.cursor() as cursor:
            cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname = 'postgres'")
            existing = cursor.fetchone()
            if existing is None:
                cursor.execute("CREATE ROLE postgres NOLOGIN NOSUPERUSER")
            cursor.execute(migration)

            cursor.execute(
                """
                SELECT bool_or(am.set_option), bool_or(am.inherit_option)
                FROM pg_auth_members am
                JOIN pg_roles granted_role ON granted_role.oid = am.roleid
                JOIN pg_roles member_role ON member_role.oid = am.member
                WHERE granted_role.rolname = 'amoeba_worker'
                  AND member_role.rolname = 'postgres'
                """
            )
            # SET TRUE: the owner can enter the role on purpose. INHERIT FALSE:
            # it does not carry the role's privileges the rest of the time.
            assert cursor.fetchone() == (True, False)

            if existing is None or existing[0] is False:
                cursor.execute("SET ROLE postgres")
                cursor.execute("SET ROLE amoeba_worker")
                cursor.execute("SELECT current_user")
                assert cursor.fetchone() == ("amoeba_worker",)
    finally:
        clean_database.rollback()
