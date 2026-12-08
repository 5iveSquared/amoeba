from uuid import uuid4

import pytest

from amoeba_api import cli
from amoeba_api.core.config import Environment, Settings


# Derived from the CLI rather than restated: `clean_database` truncates the
# `permissions` rows the migrations seed, so these tests re-seed them, and a
# hardcoded copy silently stops covering any permission added later (which is
# exactly what happened when 0026 added products.write / collections.write).
UAT_PERMISSIONS = set(cli.UAT_PERMISSIONS)

_KNOWN_PERMISSION_MODULES = {
    "customers.write": ("crm", "Create and update customers"),
    "orders.write": ("commerce", "Create and update orders"),
    "vendors.write": ("crm", "Create and update vendors"),
    "invoices.write": ("invoicing", "Create and update invoices"),
    "vendor_bills.write": ("accounting", "Create and update vendor bills"),
    "products.write": ("catalog", "Create and update products and services"),
    "collections.write": ("catalog", "Create and update product categories"),
}

UAT_PERMISSION_CATALOG = {
    permission_key: _KNOWN_PERMISSION_MODULES.get(
        permission_key, ("workspace", f"Approved UAT permission {permission_key}")
    )
    for permission_key in cli.UAT_PERMISSIONS
}

_AUTH_IDENTITY = object()


def _insert_uat_operator(
    clean_database,
    *,
    profile_email="owner@example.com",
    status="active",
    auth_user_id=_AUTH_IDENTITY,
):
    owner_id = uuid4()
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.user_profiles (
                    id, auth_user_id, display_name, primary_email, status
                )
                VALUES (%s, %s, 'UAT Owner', %s, %s)
                """,
                (
                    owner_id,
                    uuid4() if auth_user_id is _AUTH_IDENTITY else auth_user_id,
                    profile_email,
                    status,
                ),
            )
    return owner_id


def _seed_uat_permissions(connection):
    with connection:
        with connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO amoeba.permissions (
                    id, permission_key, module_key, description, risk_level
                )
                VALUES (gen_random_uuid(), %s, %s, %s, 'medium')
                """,
                [
                    (permission_key, module_key, description)
                    for permission_key, (module_key, description) in (
                        UAT_PERMISSION_CATALOG.items()
                    )
                ],
            )


def test_bootstrap_uat_is_idempotent_and_grants_write_permissions(clean_database):
    connection = clean_database
    owner_id = _insert_uat_operator(connection)
    _seed_uat_permissions(connection)

    first_id = cli.bootstrap_uat(
        connection,
        profile_email="owner@example.com",
        business_name="Amoeba UAT",
    )
    second_id = cli.bootstrap_uat(
        connection,
        profile_email="owner@example.com",
        business_name="Amoeba UAT",
    )

    assert second_id == first_id
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT status, joined_at IS NOT NULL
            FROM amoeba.business_memberships
            WHERE business_id = %s AND user_id = %s
            """,
            (first_id, owner_id),
        )
        assert cursor.fetchone() == ("active", True)
        cursor.execute(
            """
            SELECT bs.settings->>'kind'
            FROM amoeba.business_settings AS bs
            WHERE bs.business_id = %s
              AND bs.namespace = 'environment'
              AND bs.archived_at IS NULL
            """,
            (first_id,),
        )
        assert cursor.fetchone() == ("uat",)
        cursor.execute(
            """
            SELECT p.permission_key
            FROM amoeba.role_permissions AS rp
            JOIN amoeba.business_roles AS br ON br.id = rp.role_id
            JOIN amoeba.permissions AS p ON p.id = rp.permission_id
            WHERE rp.business_id = %s
              AND br.role_key = 'uat_operator'
            """,
            (first_id,),
        )
        assert {row[0] for row in cursor.fetchall()} == UAT_PERMISSIONS
        cursor.execute(
            """
            SELECT COUNT(*)
            FROM amoeba.businesses
            WHERE slug = 'amoeba-uat' AND archived_at IS NULL
            """
        )
        assert cursor.fetchone() == (1,)


def test_bootstrap_uat_names_every_missing_approved_permission(clean_database):
    _insert_uat_operator(clean_database)

    with pytest.raises(ValueError) as raised:
        cli.bootstrap_uat(
            clean_database,
            profile_email="owner@example.com",
            business_name="Amoeba UAT",
        )

    assert str(raised.value) == (
        "The approved UAT permissions are not installed: "
        + ", ".join(sorted(cli.UAT_PERMISSIONS))
        + "."
    )


def _lifecycle_counts(connection, business_id=None):
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT legal_name, display_name, status, created_by_user_id
            FROM amoeba.businesses
            WHERE id = %s
            """,
            (business_id,),
        )
        business = cursor.fetchone()
        cursor.execute(
            "SELECT COUNT(*) FROM amoeba.business_memberships WHERE business_id = %s",
            (business_id,),
        )
        memberships = cursor.fetchone()[0]
        cursor.execute(
            "SELECT COUNT(*) FROM amoeba.business_roles WHERE business_id = %s",
            (business_id,),
        )
        roles = cursor.fetchone()[0]
        cursor.execute(
            """
            SELECT namespace, settings::text
            FROM amoeba.business_settings
            WHERE business_id = %s
            ORDER BY namespace
            """,
            (business_id,),
        )
        settings = cursor.fetchall()
    return business, memberships, roles, settings


def test_bootstrap_uat_rejects_non_uat_slug_collision_without_mutation(
    clean_database,
):
    owner_id = _insert_uat_operator(clean_database)
    _seed_uat_permissions(clean_database)
    legacy_business_id = uuid4()
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status, created_by_user_id
                )
                VALUES (%s, 'Imported Legacy', 'Legacy', 'amoeba-uat', 'active', %s)
                """,
                (legacy_business_id, owner_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.business_settings (business_id, namespace, settings)
                VALUES (%s, 'environment', '{"kind":"production"}'::jsonb)
                """,
                (legacy_business_id,),
            )
    before = _lifecycle_counts(clean_database, legacy_business_id)

    with pytest.raises(ValueError, match="already belongs to a non-UAT business"):
        cli.bootstrap_uat(
            clean_database,
            profile_email="owner@example.com",
            business_name="Amoeba UAT",
        )

    assert _lifecycle_counts(clean_database, legacy_business_id) == before


@pytest.mark.parametrize("kind", ["zero", "inactive", "no-auth", "multiple"])
def test_bootstrap_uat_requires_exactly_one_active_profile_with_auth_identity(
    clean_database, kind
):
    _seed_uat_permissions(clean_database)
    if kind == "inactive":
        _insert_uat_operator(clean_database, status="suspended")
    elif kind == "no-auth":
        _insert_uat_operator(clean_database, auth_user_id=None)
    elif kind == "multiple":
        _insert_uat_operator(clean_database)
        _insert_uat_operator(clean_database)

    with pytest.raises(
        ValueError, match="exactly one active profile with an auth identity"
    ):
        cli.bootstrap_uat(
            clean_database,
            profile_email="owner@example.com",
            business_name="Amoeba UAT",
        )

    with clean_database.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM amoeba.businesses")
        assert cursor.fetchone() == (0,)
        cursor.execute("SELECT COUNT(*) FROM amoeba.business_memberships")
        assert cursor.fetchone() == (0,)
        cursor.execute("SELECT COUNT(*) FROM amoeba.business_roles")
        assert cursor.fetchone() == (0,)
        cursor.execute("SELECT COUNT(*) FROM amoeba.business_settings")
        assert cursor.fetchone() == (0,)


def test_bootstrap_uat_removes_extra_operator_permission_grants(clean_database):
    owner_id = _insert_uat_operator(clean_database)
    _seed_uat_permissions(clean_database)
    extra_permission_id = uuid4()
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.permissions (
                    id, permission_key, module_key, risk_level
                )
                VALUES (%s, 'unapproved.write', 'test', 'low')
                """,
                (extra_permission_id,),
            )

    business_id = cli.bootstrap_uat(
        clean_database,
        profile_email="owner@example.com",
        business_name="Amoeba UAT",
    )
    with clean_database:
        with clean_database.cursor() as cursor:
            cursor.execute(
                """
                SELECT id FROM amoeba.business_roles
                WHERE business_id = %s AND role_key = 'uat_operator'
                """,
                (business_id,),
            )
            role_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO amoeba.role_permissions (
                    business_id, role_id, permission_id
                )
                VALUES (%s, %s, %s)
                """,
                (business_id, role_id, extra_permission_id),
            )

    cli.bootstrap_uat(
        clean_database,
        profile_email="owner@example.com",
        business_name="Amoeba UAT",
    )
    with clean_database.cursor() as cursor:
        cursor.execute(
            """
            SELECT permission.permission_key
            FROM amoeba.role_permissions AS role_permission
            JOIN amoeba.permissions AS permission
              ON permission.id = role_permission.permission_id
            WHERE role_permission.business_id = %s
              AND role_permission.role_id = %s
            """,
            (business_id, role_id),
        )
        assert {row[0] for row in cursor.fetchall()} == UAT_PERMISSIONS


@pytest.mark.parametrize("environment", [Environment.STAGING, Environment.PRODUCTION])
def test_cli_rejects_non_local_environment_before_connecting(monkeypatch, environment):
    calls = []
    monkeypatch.setattr(
        cli,
        "get_settings",
        lambda: Settings(
            environment=environment,
            database_url="postgresql+asyncpg://user:secret@db/amoeba",
            supabase_url="https://exampleprojectref.supabase.co",
            supabase_jwt_audience="authenticated",
            gcs_bucket="amoeba-test-private",
            # Production refuses to boot without a scheduler token; supply one
            # so this test fails on the environment guard it is about.
            google_scheduler_token="s" * 32,
            token_encryption_key="t" * 32,
        ),
    )
    monkeypatch.setattr(
        cli.psycopg2,
        "connect",
        lambda database_url: calls.append(database_url),
    )

    with pytest.raises(ValueError, match="local or test environments"):
        cli.main(
            [
                "bootstrap-uat",
                "--profile-email",
                "owner@example.com",
                "--business-name",
                "Amoeba UAT",
            ]
        )

    assert calls == []


def test_cli_prints_only_business_uuid(clean_database, monkeypatch, capsys):
    _insert_uat_operator(clean_database)
    _seed_uat_permissions(clean_database)
    monkeypatch.setattr(
        cli,
        "get_settings",
        lambda: Settings(
            environment=Environment.LOCAL,
            database_url="postgresql+asyncpg://user:secret@db/amoeba",
        ),
    )
    original_connect = cli.psycopg2.connect
    monkeypatch.setattr(
        cli.psycopg2,
        "connect",
        lambda database_url: original_connect(clean_database.dsn),
    )

    assert cli.main(
        [
            "bootstrap-uat",
            "--profile-email",
            "owner@example.com",
            "--business-name",
            "Amoeba UAT",
        ]
    ) == 0

    business_id = None
    with clean_database.cursor() as cursor:
        cursor.execute("SELECT id FROM amoeba.businesses WHERE slug = 'amoeba-uat'")
        business_id = cursor.fetchone()[0]
    assert capsys.readouterr().out == f"{business_id}\n"
