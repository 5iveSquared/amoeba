"""A fresh install, from an empty database to an owner who can work.

Sign-in only ever links to a profile that already exists (`_claim_invitation`),
so an empty database has nobody who can get in. `setup`, or `create-owner` and
`create-business`, are the way in: run by whoever holds database credentials,
never exposed as an API. The owner is active at once, so the local MCP server
can act as them with no web sign-in.
"""

from uuid import uuid4

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api import provisioning
from amoeba_api.auth.claims import TokenClaims
from amoeba_api.auth.dependencies import _claim_invitation
from amoeba_api.api.dependencies import EFFECTIVE_PERMISSION_SQL

OWNER_EMAIL = "owner@example.com"
PERMISSION_KEYS = ("customers.write", "accounting.write", "deployment.configure")


def _seed_permissions(connection, keys=PERMISSION_KEYS):
    # `clean_database` truncates the permission catalog the migrations seed.
    with connection, connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO amoeba.permissions (permission_key, module_key, description, risk_level) "
            "VALUES (%s, 'test', %s, 'medium')",
            [(key, key) for key in keys],
        )


def _one(connection, sql, params=()):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchone()


# ── create-owner ──────────────────────────────────────────────────────────────


def test_create_owner_makes_an_active_owner_with_no_sign_in_yet(clean_database):
    result = provisioning.create_owner(clean_database, email=OWNER_EMAIL)

    assert result.created is True
    assert result.status == "active"
    status, auth_user_id, display_name, admitted = _one(
        clean_database,
        "SELECT status, auth_user_id, display_name, admitted_at IS NOT NULL "
        "FROM amoeba.user_profiles WHERE id = %s",
        (result.profile_id,),
    )
    assert (status, auth_user_id, display_name, admitted) == ("active", None, "owner", True)


def test_create_owner_activates_an_invited_profile_and_its_memberships(clean_database):
    """An install made by an older version, or someone invited from the web app,
    becomes an owner the local MCP server can act as."""
    _seed_permissions(clean_database)
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.user_profiles (display_name, primary_email, status) "
            "VALUES ('Owner', %s, 'invited') RETURNING id",
            (OWNER_EMAIL,),
        )
    business = provisioning.create_business(
        clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
    )
    assert business.membership_status == "invited"

    result = provisioning.create_owner(clean_database, email=OWNER_EMAIL)

    assert (result.created, result.status) == (False, "active")
    assert _one(
        clean_database,
        "SELECT status, joined_at IS NOT NULL FROM amoeba.business_memberships "
        "WHERE business_id = %s AND user_id = %s",
        (business.business_id, result.profile_id),
    ) == ("active", True)


def test_create_owner_is_idempotent_and_case_insensitive(clean_database):
    first = provisioning.create_owner(clean_database, email=OWNER_EMAIL)
    second = provisioning.create_owner(clean_database, email="  Owner@Example.com ")

    assert second.profile_id == first.profile_id
    assert second.created is False
    assert _one(clean_database, "SELECT count(*) FROM amoeba.user_profiles") == (1,)


def test_create_owner_leaves_an_active_profile_alone(clean_database):
    subject = uuid4()
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.user_profiles (display_name, primary_email, status, auth_user_id) "
            "VALUES ('Owner', %s, 'active', %s)",
            (OWNER_EMAIL, subject),
        )

    result = provisioning.create_owner(clean_database, email=OWNER_EMAIL)

    assert result.created is False
    assert result.status == "active"


@pytest.mark.parametrize("status", ["suspended", "deactivated"])
def test_create_owner_will_not_reopen_a_closed_profile(clean_database, status):
    """Reactivating someone an administrator shut out would undo that decision."""
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.user_profiles (display_name, primary_email, status) "
            "VALUES ('Owner', %s, %s)",
            (OWNER_EMAIL, status),
        )

    with pytest.raises(ValueError, match=status):
        provisioning.create_owner(clean_database, email=OWNER_EMAIL)


def test_create_owner_rejects_something_that_is_not_an_email(clean_database):
    with pytest.raises(ValueError, match="email"):
        provisioning.create_owner(clean_database, email="not-an-email")


# ── create-business ──────────────────────────────────────────────────────────


def test_create_business_needs_an_owner_first(clean_database):
    _seed_permissions(clean_database)

    with pytest.raises(ValueError, match="create-owner"):
        provisioning.create_business(
            clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
        )


def test_create_business_refuses_when_no_permissions_are_installed(clean_database):
    provisioning.create_owner(clean_database, email=OWNER_EMAIL)

    with pytest.raises(ValueError, match="migrations"):
        provisioning.create_business(
            clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
        )


def test_create_business_gives_the_owner_every_permission(clean_database):
    _seed_permissions(clean_database)
    owner = provisioning.create_owner(clean_database, email=OWNER_EMAIL)

    result = provisioning.create_business(
        clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
    )

    assert result.created is True
    assert result.slug == "acme-goods"
    assert result.membership_status == "active"
    assert _one(
        clean_database,
        "SELECT legal_name, display_name, status, created_by_user_id "
        "FROM amoeba.businesses WHERE id = %s",
        (result.business_id,),
    ) == ("Acme Goods", "Acme Goods", "active", owner.profile_id)
    with clean_database.cursor() as cursor:
        cursor.execute(
            """
            SELECT p.permission_key
            FROM amoeba.business_memberships m
            JOIN amoeba.membership_roles mr ON mr.membership_id = m.id
            JOIN amoeba.business_roles r ON r.id = mr.role_id
            JOIN amoeba.role_permissions rp ON rp.role_id = r.id
            JOIN amoeba.permissions p ON p.id = rp.permission_id
            WHERE m.business_id = %s AND m.user_id = %s AND r.role_key = 'owner'
            """,
            (result.business_id, owner.profile_id),
        )
        assert {row[0] for row in cursor.fetchall()} == set(PERMISSION_KEYS)


def test_create_business_seeds_the_default_accounts(clean_database):
    _seed_permissions(clean_database)
    provisioning.create_owner(clean_database, email=OWNER_EMAIL)

    result = provisioning.create_business(
        clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
    )

    with clean_database.cursor() as cursor:
        cursor.execute(
            "SELECT account_code FROM amoeba.ledger_accounts WHERE business_id = %s",
            (result.business_id,),
        )
        assert {row[0] for row in cursor.fetchall()} == {"4000", "4100", "5000"}


def test_create_business_is_idempotent_and_picks_up_new_permissions(clean_database):
    """A re-run after a migration adds a permission hands it to the owner."""
    _seed_permissions(clean_database)
    provisioning.create_owner(clean_database, email=OWNER_EMAIL)
    first = provisioning.create_business(
        clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
    )
    _seed_permissions(clean_database, keys=("reporting.consolidate",))

    second = provisioning.create_business(
        clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
    )

    assert second.business_id == first.business_id
    assert second.created is False
    assert _one(
        clean_database,
        "SELECT count(*) FROM amoeba.role_permissions WHERE business_id = %s",
        (first.business_id,),
    ) == (len(PERMISSION_KEYS) + 1,)
    assert _one(
        clean_database,
        "SELECT count(*) FROM amoeba.business_memberships WHERE business_id = %s",
        (first.business_id,),
    ) == (1,)


def test_create_business_will_not_take_over_someone_elses_slug(clean_database):
    _seed_permissions(clean_database)
    provisioning.create_owner(clean_database, email=OWNER_EMAIL)
    provisioning.create_owner(clean_database, email="other@example.com")
    provisioning.create_business(
        clean_database, owner_email="other@example.com", name="Acme Goods"
    )

    with pytest.raises(ValueError, match="acme-goods"):
        provisioning.create_business(
            clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
        )


def test_create_business_opens_the_membership_for_an_owner_already_signed_in(
    clean_database,
):
    _seed_permissions(clean_database)
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.user_profiles (display_name, primary_email, status, auth_user_id) "
            "VALUES ('Owner', %s, 'active', %s)",
            (OWNER_EMAIL, uuid4()),
        )

    result = provisioning.create_business(
        clean_database, owner_email=OWNER_EMAIL, name="Second Co"
    )

    assert result.membership_status == "active"


# ── The whole way in ─────────────────────────────────────────────────────────


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


@pytest.mark.anyio
async def test_an_empty_database_becomes_a_signed_in_owner_who_can_write(
    clean_database,
):
    _seed_permissions(clean_database)
    owner = provisioning.create_owner(clean_database, email=OWNER_EMAIL)
    business = provisioning.create_business(
        clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
    )

    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            claimed = await _claim_invitation(
                session,
                TokenClaims(subject=uuid4(), email=OWNER_EMAIL, email_verified=True),
            )
            assert claimed is not None and claimed["id"] == owner.profile_id
            assert claimed["auth_user_id"] is not None

            membership_id = (await session.execute(
                text(
                    "SELECT id FROM amoeba.business_memberships "
                    "WHERE business_id = :b AND user_id = :u AND status = 'active'"
                ),
                {"b": business.business_id, "u": owner.profile_id},
            )).scalar_one()
            allowed = (await session.execute(
                EFFECTIVE_PERMISSION_SQL,
                {
                    "business_id": business.business_id,
                    "membership_id": membership_id,
                    "permission_key": "accounting.write",
                },
            )).scalar_one()
            assert allowed is True
    finally:
        await engine.dispose()


# ── The commands themselves ──────────────────────────────────────────────────


def test_the_cli_commands_run_end_to_end(clean_database, monkeypatch, capsys):
    from types import SimpleNamespace

    from pydantic import SecretStr

    from amoeba_api import cli

    parameters = clean_database.get_dsn_parameters()
    url = (
        f"postgresql+asyncpg://{parameters['user']}@/{parameters['dbname']}"
        f"?host={parameters['host']}&port={parameters['port']}"
    )
    monkeypatch.setattr(
        cli, "get_settings", lambda: SimpleNamespace(database_url=SecretStr(url))
    )
    _seed_permissions(clean_database)

    assert cli.main(["create-owner", "--email", OWNER_EMAIL]) == 0
    assert cli.main(
        ["create-business", "--owner-email", OWNER_EMAIL, "--name", "Acme Goods"]
    ) == 0

    out = capsys.readouterr().out
    assert f"Created {OWNER_EMAIL} (active)" in out
    assert "Created business acme-goods" in out
    assert "Owner membership: active" in out


def test_a_rerun_leaves_the_accounting_configuration_alone(clean_database):
    """Re-running to pick up new permissions must not change where sales post.

    `default_accounts` is what product creation reads; resetting it, or renaming
    the owner's accounts back, would silently re-route postings.
    """
    _seed_permissions(clean_database)
    provisioning.create_owner(clean_database, email=OWNER_EMAIL)
    business = provisioning.create_business(
        clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
    )
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "UPDATE amoeba.ledger_accounts SET name = 'Retail Sales' "
            "WHERE business_id = %s AND account_code = '4000'",
            (business.business_id,),
        )
        cursor.execute(
            "UPDATE amoeba.business_settings SET settings = '{\"custom\": true}'::jsonb "
            "WHERE business_id = %s AND namespace = 'default_accounts'",
            (business.business_id,),
        )

    provisioning.create_business(
        clean_database, owner_email=OWNER_EMAIL, name="Acme Goods"
    )

    assert _one(
        clean_database,
        "SELECT name FROM amoeba.ledger_accounts WHERE business_id = %s AND account_code = '4000'",
        (business.business_id,),
    ) == ("Retail Sales",)
    assert _one(
        clean_database,
        "SELECT settings::text FROM amoeba.business_settings "
        "WHERE business_id = %s AND namespace = 'default_accounts'",
        (business.business_id,),
    ) == ('{"custom": true}',)


# ── Signing in to the web app later ──────────────────────────────────────────


@pytest.mark.anyio
async def test_a_linked_owner_cannot_be_claimed_again_or_by_an_unverified_address(
    clean_database,
):
    """Making owners active at once must not open them to whoever signs in next:
    only a verified address, and only once."""
    provisioning.create_owner(clean_database, email=OWNER_EMAIL)

    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            unverified = await _claim_invitation(
                session,
                TokenClaims(subject=uuid4(), email=OWNER_EMAIL, email_verified=False),
            )
            assert unverified is None

            first = await _claim_invitation(
                session,
                TokenClaims(subject=uuid4(), email=OWNER_EMAIL, email_verified=True),
            )
            assert first is not None

            second = await _claim_invitation(
                session,
                TokenClaims(subject=uuid4(), email=OWNER_EMAIL, email_verified=True),
            )
            assert second is None
    finally:
        await engine.dispose()


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["suspended", "deactivated"])
async def test_sign_in_does_not_reopen_a_closed_profile(clean_database, status):
    with clean_database, clean_database.cursor() as cursor:
        cursor.execute(
            "INSERT INTO amoeba.user_profiles (display_name, primary_email, status) "
            "VALUES ('Owner', %s, %s)",
            (OWNER_EMAIL, status),
        )

    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session:
            claimed = await _claim_invitation(
                session,
                TokenClaims(subject=uuid4(), email=OWNER_EMAIL, email_verified=True),
            )
            assert claimed is None
    finally:
        await engine.dispose()


# ── cli setup ────────────────────────────────────────────────────────────────


def test_setup_takes_an_empty_install_to_an_owner_the_mcp_server_can_use(
    clean_database, tmp_path, monkeypatch, capsys
):
    from amoeba_api import cli

    parameters = clean_database.get_dsn_parameters()
    url = (
        f"postgresql://{parameters['user']}@/{parameters['dbname']}"
        f"?host={parameters['host']}&port={parameters['port']}"
    )
    monkeypatch.delenv("AMOEBA_DATABASE_URL", raising=False)
    monkeypatch.setenv("AMOEBA_TOKEN_ENCRYPTION_KEY", "k" * 48)
    _seed_permissions(clean_database)
    env_file = tmp_path / ".env"
    arguments = [
        "setup", "--email", OWNER_EMAIL, "--business", "Acme Goods",
        "--database-url", url, "--env-file", str(env_file),
    ]

    assert cli.main(arguments) == 0
    assert cli.main(arguments) == 0  # a re-run changes nothing

    values = dict(
        line.split("=", 1) for line in env_file.read_text().splitlines()
        if line and not line.startswith("#") and "=" in line
    )
    assert values["AMOEBA_ENV"] == "local"
    assert values["AMOEBA_DATABASE_URL"].startswith("postgresql+asyncpg://")
    assert len(values["AMOEBA_TOKEN_ENCRYPTION_KEY"]) >= 32
    assert _one(
        clean_database,
        "SELECT p.status, m.status FROM amoeba.user_profiles p "
        "JOIN amoeba.business_memberships m ON m.user_id = p.id "
        "WHERE p.id = %s AND m.business_id = %s",
        (values["AMOEBA_MCP_PROFILE_ID"], values["AMOEBA_MCP_BUSINESS_ID"]),
    ) == ("active", "active")
    assert _one(clean_database, "SELECT count(*) FROM amoeba.businesses") == (1,)
    assert "claude mcp add amoeba" in capsys.readouterr().out


def test_setup_keeps_an_existing_encryption_key(tmp_path):
    from amoeba_api import cli

    env_file = tmp_path / ".env"
    env_file.write_text("# keep me\nAMOEBA_TOKEN_ENCRYPTION_KEY=existing\nOTHER=1\n")
    cli._set_env_values(env_file, {"AMOEBA_MCP_PROFILE_ID": "abc", "OTHER": "2"})

    assert env_file.read_text() == (
        "# keep me\nAMOEBA_TOKEN_ENCRYPTION_KEY=existing\nOTHER=2\nAMOEBA_MCP_PROFILE_ID=abc\n"
    )
    assert cli._read_env_value(env_file, "AMOEBA_TOKEN_ENCRYPTION_KEY") == "existing"


def test_setup_says_what_to_do_when_the_database_is_unreachable(
    tmp_path, monkeypatch, capsys
):
    from amoeba_api import cli

    monkeypatch.delenv("AMOEBA_DATABASE_URL", raising=False)
    monkeypatch.setenv("AMOEBA_TOKEN_ENCRYPTION_KEY", "k" * 48)
    code = cli.main([
        "setup", "--email", OWNER_EMAIL, "--business", "Acme Goods",
        "--database-url", "postgresql://nobody@127.0.0.1:1/amoeba",
        "--env-file", str(tmp_path / ".env"),
    ])

    assert code == 1
    assert "Can't reach the database" in capsys.readouterr().err
