from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from uuid import UUID

import psycopg2

from amoeba_api.core.config import Environment, get_settings
from amoeba_api.provisioning import (
    DEFAULT_ACCOUNTS,  # noqa: F401  re-exported for existing callers
    business_slug,
    create_business,
    create_owner,
    ensure_default_accounts,
)
from amoeba_api.services import secrets as token_secrets


UAT_ROLE_KEY = "uat_operator"
UAT_PERMISSIONS = (
    "customers.write",
    "orders.write",
    "vendors.write",
    "invoices.write",
    "vendor_bills.write",
    # Locking a tax period and deciding an agent proposal are separate
    # authority from editing a bill, so they have their own key.
    "accounting.write",
    "products.write",
    "collections.write",
)

# The default accounts and slug rule now live with the first-run provisioning
# that every new business goes through; UAT bootstrap reuses them.
_business_slug = business_slug
_ensure_default_accounts = ensure_default_accounts


def bootstrap_uat(
    connection,
    *,
    profile_email: str,
    business_name: str,
) -> UUID:
    """Bootstrap the local UAT business in one privileged transaction."""
    slug = _business_slug(business_name)
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id
                FROM amoeba.user_profiles
                WHERE primary_email = %s
                  AND status = 'active'
                  AND auth_user_id IS NOT NULL
                """,
                (profile_email,),
            )
            profiles = cursor.fetchall()
            if len(profiles) != 1:
                raise ValueError(
                    "Bootstrap requires exactly one active profile with an auth "
                    f"identity for {profile_email}."
                )
            profile_id = profiles[0][0]

            cursor.execute(
                """
                SELECT permission_key
                FROM amoeba.permissions
                WHERE permission_key = ANY(%s)
                """,
                (list(UAT_PERMISSIONS),),
            )
            installed_permissions = {row[0] for row in cursor.fetchall()}
            missing_permissions = sorted(
                set(UAT_PERMISSIONS) - installed_permissions
            )
            if missing_permissions:
                raise ValueError(
                    "The approved UAT permissions are not installed: "
                    + ", ".join(missing_permissions)
                    + "."
                )

            cursor.execute(
                """
                SELECT id
                FROM amoeba.businesses
                WHERE slug = %s AND archived_at IS NULL
                FOR UPDATE
                """,
                (slug,),
            )
            existing_business = cursor.fetchone()
            if existing_business is None:
                cursor.execute(
                    """
                    INSERT INTO amoeba.businesses (
                        legal_name, display_name, slug, status, created_by_user_id
                    )
                    VALUES (%s, %s, %s, 'active', %s)
                    RETURNING id
                    """,
                    (business_name, business_name, slug, profile_id),
                )
                business_id = cursor.fetchone()[0]
            else:
                business_id = existing_business[0]
                cursor.execute(
                    """
                    SELECT 1
                    FROM amoeba.business_settings
                    WHERE business_id = %s
                      AND namespace = 'environment'
                      AND settings->>'kind' = 'uat'
                      AND archived_at IS NULL
                    """,
                    (business_id,),
                )
                if cursor.fetchone() is None:
                    raise ValueError(
                        "The amoeba-uat slug already belongs to a non-UAT business."
                    )

            cursor.execute(
                """
                INSERT INTO amoeba.business_memberships (
                    business_id, user_id, status, joined_at, invited_by_user_id
                )
                VALUES (%s, %s, 'active', now(), %s)
                ON CONFLICT (business_id, user_id)
                    WHERE status <> 'removed' AND archived_at IS NULL
                DO UPDATE SET status = 'active',
                    joined_at = COALESCE(
                        amoeba.business_memberships.joined_at, now()
                    ),
                    removed_at = NULL,
                    updated_at = now()
                RETURNING id
                """,
                (business_id, profile_id, profile_id),
            )
            membership_id = cursor.fetchone()[0]

            cursor.execute(
                """
                INSERT INTO amoeba.business_roles (
                    business_id, role_key, name, description, risk_ceiling,
                    created_by_user_id
                )
                VALUES (%s, %s, 'UAT Operator',
                    'Local UAT commerce write operator', 'medium', %s)
                ON CONFLICT (business_id, role_key) WHERE archived_at IS NULL
                DO UPDATE SET name = EXCLUDED.name,
                    description = EXCLUDED.description,
                    risk_ceiling = EXCLUDED.risk_ceiling,
                    updated_at = now()
                RETURNING id
                """,
                (business_id, UAT_ROLE_KEY, profile_id),
            )
            role_id = cursor.fetchone()[0]

            cursor.execute(
                """
                INSERT INTO amoeba.membership_roles (
                    business_id, membership_id, role_id
                )
                VALUES (%s, %s, %s)
                ON CONFLICT (business_id, membership_id, role_id) DO NOTHING
                """,
                (business_id, membership_id, role_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.role_permissions (
                    business_id, role_id, permission_id
                )
                SELECT %s, %s, permissions.id
                FROM amoeba.permissions
                WHERE permissions.permission_key = ANY(%s)
                ON CONFLICT (business_id, role_id, permission_id) DO NOTHING
                """,
                (business_id, role_id, list(UAT_PERMISSIONS)),
            )
            cursor.execute(
                """
                DELETE FROM amoeba.role_permissions AS role_permission
                USING amoeba.permissions AS permission
                WHERE role_permission.business_id = %s
                  AND role_permission.role_id = %s
                  AND permission.id = role_permission.permission_id
                  AND permission.permission_key <> ALL(%s)
                """,
                (business_id, role_id, list(UAT_PERMISSIONS)),
            )

            cursor.execute(
                """
                INSERT INTO amoeba.business_settings (
                    business_id, namespace, settings, created_by_user_id
                )
                VALUES (%s, 'environment', '{"kind":"uat"}'::jsonb, %s)
                ON CONFLICT (business_id, namespace) WHERE archived_at IS NULL
                DO UPDATE SET settings = EXCLUDED.settings,
                    updated_at = now()
                """,
                (business_id, profile_id),
            )
            _ensure_default_accounts(cursor, business_id)
    return business_id


def _psycopg2_dsn(database_url: str) -> str:
    """Turn the application's SQLAlchemy URL into one libpq will accept.

    Swapping the driver prefix is not enough. asyncpg spells its TLS option
    `?ssl=...`, which psycopg2 rejects outright as an unknown query parameter —
    so every command here failed against a hosted database, where that parameter
    is exactly how the connection string arrives. libpq wants `sslmode`.
    """
    dsn = re.sub(r"^postgresql\+asyncpg://", "postgresql://", database_url)
    scheme, _, rest = dsn.partition("://")
    base, sep, query = rest.partition("?")
    if not sep:
        return f"{scheme}://{base}"

    parameters = []
    for item in query.split("&"):
        if not item:
            continue
        key, _, value = item.partition("=")
        if key == "ssl":
            # asyncpg accepts bare `?ssl` and `?ssl=true`; both mean "require".
            parameters.append(f"sslmode={'require' if value in ('', 'true', 'require') else value}")
        else:
            parameters.append(item)
    return f"{scheme}://{base}" + (("?" + "&".join(parameters)) if parameters else "")


BACKEND_DIR = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = BACKEND_DIR.parent / "supabase" / "migrations"
MCP_LAUNCHER = BACKEND_DIR / "scripts" / "amoeba-mcp"


def _set_env_values(env_file: Path, values: dict[str, str]) -> None:
    """Set KEY=value lines in an env file, replacing a key's line where it
    exists and appending it where it does not. Comments and order survive."""
    lines = env_file.read_text().splitlines() if env_file.exists() else []
    remaining = dict(values)
    for index, line in enumerate(lines):
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in remaining:
            lines[index] = f"{key}={remaining.pop(key)}"
    lines.extend(f"{key}={value}" for key, value in remaining.items())
    env_file.write_text("\n".join(lines) + "\n")


def _read_env_value(env_file: Path, key: str) -> str:
    if not env_file.exists():
        return ""
    for line in env_file.read_text().splitlines():
        if line.lstrip().startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() == key:
            return value.strip()
    return ""


def _asyncpg_url(url: str) -> str:
    """Accept the plain postgres:// URL people copy from anywhere."""
    return re.sub(r"^postgres(ql)?(\+\w+)?://", "postgresql+asyncpg://", url.strip())


def _setup(arguments) -> int:
    """Everything between a clone and Claude using Amoeba, in one idempotent run:
    write backend/.env, apply the schema, create the owner and the business, and
    record the ids the local MCP server acts as."""
    import secrets as random_secrets

    from amoeba_api.core.config import Settings

    env_file = Path(arguments.env_file) if arguments.env_file else BACKEND_DIR / ".env"
    if not env_file.exists():
        env_file.write_text((BACKEND_DIR / ".env.example").read_text())
        print(f"created {env_file}")

    updates: dict[str, str] = {"AMOEBA_ENV": "local"}
    if arguments.database_url:
        updates["AMOEBA_DATABASE_URL"] = _asyncpg_url(arguments.database_url)
    if not _read_env_value(env_file, "AMOEBA_TOKEN_ENCRYPTION_KEY"):
        # Kept in backend/.env, outside the database, as the key must be.
        updates["AMOEBA_TOKEN_ENCRYPTION_KEY"] = random_secrets.token_urlsafe(48)
    _set_env_values(env_file, updates)

    settings = Settings(_env_file=str(env_file))
    database_url = settings.database_url.get_secret_value()
    try:
        psycopg2.connect(_psycopg2_dsn(database_url)).close()
    except psycopg2.OperationalError as error:
        print(
            f"Can't reach the database in {env_file} (AMOEBA_DATABASE_URL).\n"
            f"{str(error).strip()}\n"
            "Start PostgreSQL first (scripts/install.sh does this for you), or pass "
            "--database-url.",
            file=sys.stderr,
        )
        return 1

    _migrate(settings, dry_run=False)

    connection = psycopg2.connect(_psycopg2_dsn(database_url))
    try:
        owner = create_owner(connection, email=arguments.email, display_name=arguments.name)
        business = create_business(
            connection,
            owner_email=owner.email,
            name=arguments.business,
            country_code=arguments.country,
            base_currency=arguments.currency,
            timezone=arguments.timezone,
        )
    finally:
        connection.close()

    _set_env_values(env_file, {
        "AMOEBA_MCP_PROFILE_ID": str(owner.profile_id),
        "AMOEBA_MCP_BUSINESS_ID": str(business.business_id),
    })
    print(f"owner: {owner.email} ({owner.status}), profile {owner.profile_id}")
    print(f"business: {business.slug}, id {business.business_id}")
    print(f"saved both ids to {env_file}")
    print()
    print("Amoeba is ready. Connect Claude Code with:")
    print(f"  claude mcp add amoeba --scope user -- \"{MCP_LAUNCHER}\"")
    return 0


def _migrate(settings, *, dry_run: bool) -> int:
    """Apply `supabase/migrations` to AMOEBA_DATABASE_URL.

    Uses the same runner as the test harness, so the tracking table stays
    truthful and a migration edited after it was applied is refused by digest.
    The token encryption key reaches the migrations that encrypt stored
    credentials through the environment, as the runner expects.
    """
    from amoeba_migrate.migrations import apply_migrations, discover_migrations

    if not MIGRATIONS_DIR.is_dir():
        raise SystemExit(f"No migrations found at {MIGRATIONS_DIR}. Run this from a checkout.")
    key = settings.token_encryption_key.get_secret_value()
    if key:
        os.environ.setdefault("AMOEBA_TOKEN_ENCRYPTION_KEY", key)
    connection = psycopg2.connect(_psycopg2_dsn(settings.database_url.get_secret_value()))
    try:
        discovered = discover_migrations(MIGRATIONS_DIR)
        if dry_run:
            with connection.cursor() as cursor:
                cursor.execute("SELECT to_regclass('amoeba._schema_migrations')")
                tracked = cursor.fetchone()[0] is not None
                applied: dict = {}
                if tracked:
                    cursor.execute("SELECT number, sha256 FROM amoeba._schema_migrations")
                    applied = dict(cursor.fetchall())
            pending = [m.number for m in discovered if m.number not in applied]
            print("pending: " + (", ".join(f"{n:04d}" for n in pending) or "none"))
            return 0
        done = apply_migrations(connection, MIGRATIONS_DIR)
        print("applied: " + (", ".join(f"{n:04d}" for n in done) or "none (already up to date)"))
        print(f"schema is at {max(m.number for m in discovered):04d}")
    finally:
        connection.close()
    return 0


def _desktop_config(settings) -> int:
    """Print the `mcpServers` entry for the Claude desktop app, filled in from
    backend/.env. The desktop app does not read that file, so the settings go
    in its config instead."""
    import json

    if not (settings.mcp_profile_id and settings.mcp_business_id):
        print("AMOEBA_MCP_PROFILE_ID and AMOEBA_MCP_BUSINESS_ID are not set. Run `cli setup` first.",
              file=sys.stderr)
        return 1
    python = sys.executable
    if str(BACKEND_DIR).startswith("/Volumes/"):
        # macOS refuses the desktop app's servers on external volumes.
        home = Path(os.environ.get("AMOEBA_MCP_HOME", Path.home() / ".local/share/amoeba-mcp"))
        python = str(home / "venv" / "bin" / "python")
        print(f"This checkout is on an external volume. Run {BACKEND_DIR}/scripts/"
              "install-mcp-local first; the config below uses the copy it installs.\n",
              file=sys.stderr)
    entry = {
        "amoeba": {
            "command": python,
            "args": ["-m", "amoeba_api.mcp"],
            "env": {
                "AMOEBA_ENV": "local",
                "AMOEBA_DATABASE_URL": settings.database_url.get_secret_value(),
                "AMOEBA_MCP_PROFILE_ID": str(settings.mcp_profile_id),
                "AMOEBA_MCP_BUSINESS_ID": str(settings.mcp_business_id),
            },
        }
    }
    print(json.dumps({"mcpServers": entry}, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="amoeba-api")
    commands = parser.add_subparsers(dest="command", required=True)
    # The way into an empty installation. Sign-in only links to a profile that
    # already exists, so the first owner is made here, by whoever holds
    # database credentials. See amoeba_api/provisioning.py.
    setup = commands.add_parser(
        "setup",
        help="Set up a local install in one go: .env, schema, owner, business, MCP ids",
    )
    setup.add_argument("--email", required=True, help="The owner's email address")
    setup.add_argument("--business", required=True, help="Your business's name")
    setup.add_argument("--name", help="Owner's display name; defaults to the email's local part")
    setup.add_argument("--database-url", help="PostgreSQL URL; written to backend/.env")
    setup.add_argument("--country", default="US", help="ISO country code")
    setup.add_argument("--currency", default="USD", help="ISO currency code")
    setup.add_argument("--timezone", default="America/New_York")
    setup.add_argument("--env-file", help=argparse.SUPPRESS)
    commands.add_parser(
        "desktop-config",
        help="Print the Claude desktop app's config entry for this install",
    )
    migrate = commands.add_parser(
        "migrate", help="Apply any schema migration the database has not recorded"
    )
    migrate.add_argument(
        "--dry-run", action="store_true", help="List pending migrations without applying them"
    )
    owner = commands.add_parser(
        "create-owner", help="Create the first owner of a new installation"
    )
    owner.add_argument("--email", required=True)
    owner.add_argument("--name", help="Display name; defaults to the email's local part")
    business = commands.add_parser(
        "create-business", help="Create a business owned by an existing owner"
    )
    business.add_argument("--owner-email", required=True)
    business.add_argument("--name", required=True, help="Display name of the business")
    business.add_argument("--legal-name", help="Defaults to --name")
    business.add_argument("--country", default="US", help="ISO country code")
    business.add_argument("--currency", default="USD", help="ISO currency code")
    business.add_argument("--timezone", default="America/New_York")
    business.add_argument("--fiscal-year-start-month", type=int, default=1)

    bootstrap = commands.add_parser("bootstrap-uat")
    bootstrap.description = "Local UAT only. New installations use create-owner and create-business."
    bootstrap.add_argument("--profile-email", required=True)
    bootstrap.add_argument("--business-name", required=True)
    # Named for what it rotates rather than for Gmail: the same key protects
    # the Stripe API key too, and a rotation that missed a column would leave
    # that credential encrypted under a key nothing holds any more.
    rotate = commands.add_parser("rotate-token-encryption-key")
    rotate.add_argument("--new-key", required=True, help="New encryption key")

    # The way out of the circle. Managing role permissions through the API needs
    # `memberships.manage`, which on a business nobody has provisioned nobody
    # holds — so the first grant has to come from somewhere the API cannot
    # reach. This is that somewhere: a command run by whoever has database
    # credentials, rather than an unguarded endpoint that would exist forever to
    # solve a problem that occurs once per business.
    grant = commands.add_parser("grant-role-permission")
    grant.add_argument("--business", required=True, help="Business UUID")
    grant.add_argument("--role", required=True, help="Role key, e.g. owner")
    grant.add_argument(
        "--permission",
        required=True,
        action="append",
        help="Permission key; repeat for several",
    )
    arguments = parser.parse_args(argv)

    if arguments.command == "setup":
        # Before get_settings(): setup is what writes the file it would read.
        return _setup(arguments)

    settings = get_settings()
    if arguments.command == "grant-role-permission":
        database_url = settings.database_url.get_secret_value()
        database_url = _psycopg2_dsn(database_url)
        connection = psycopg2.connect(database_url)
        try:
            with connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT id, name FROM amoeba.business_roles
                        WHERE business_id = %s AND role_key = %s AND archived_at IS NULL
                        """,
                        (arguments.business, arguments.role),
                    )
                    role = cursor.fetchone()
                    if role is None:
                        raise ValueError(
                            f"No role {arguments.role!r} in business {arguments.business}"
                        )
                    role_id, role_name = role

                    # Named permissions are checked before anything is written:
                    # a typo would otherwise insert nothing and report success,
                    # leaving someone convinced they had granted access they had
                    # not.
                    cursor.execute(
                        "SELECT permission_key FROM amoeba.permissions "
                        "WHERE permission_key = ANY(%s)",
                        (arguments.permission,),
                    )
                    known = {row[0] for row in cursor.fetchall()}
                    unknown = sorted(set(arguments.permission) - known)
                    if unknown:
                        raise ValueError(f"No such permission(s): {', '.join(unknown)}")

                    cursor.execute(
                        """
                        INSERT INTO amoeba.role_permissions (
                            business_id, role_id, permission_id
                        )
                        SELECT %s, %s, id FROM amoeba.permissions
                        WHERE permission_key = ANY(%s)
                        ON CONFLICT (business_id, role_id, permission_id) DO NOTHING
                        """,
                        (arguments.business, role_id, arguments.permission),
                    )
                    # Additive on purpose, unlike the API. This exists to open a
                    # door, not to define a role — replacing the set from a
                    # command line is how someone removes a permission they
                    # never meant to touch.
                    print(
                        f"Granted {cursor.rowcount} permission(s) to {role_name} "
                        f"({arguments.role}). Already held: "
                        f"{len(arguments.permission) - cursor.rowcount}."
                    )
        finally:
            connection.close()
        return 0

    if arguments.command == "migrate":
        return _migrate(settings, dry_run=arguments.dry_run)

    if arguments.command == "desktop-config":
        return _desktop_config(settings)

    if arguments.command in ("create-owner", "create-business"):
        connection = psycopg2.connect(_psycopg2_dsn(settings.database_url.get_secret_value()))
        try:
            if arguments.command == "create-owner":
                result = create_owner(
                    connection, email=arguments.email, display_name=arguments.name
                )
                verb = "Created" if result.created else "Already exists:"
                print(f"{verb} {result.email} ({result.status}), profile {result.profile_id}")
                print(
                    "Next: create-business --owner-email "
                    f"{result.email} --name \"Your business\"."
                )
            else:
                result = create_business(
                    connection,
                    owner_email=arguments.owner_email,
                    name=arguments.name,
                    legal_name=arguments.legal_name,
                    country_code=arguments.country,
                    base_currency=arguments.currency,
                    timezone=arguments.timezone,
                    fiscal_year_start_month=arguments.fiscal_year_start_month,
                )
                verb = "Created" if result.created else "Already exists:"
                print(f"{verb} business {result.slug}, id {result.business_id}")
                print(f"Owner membership: {result.membership_status}")
                print(
                    "Local MCP for this business: set AMOEBA_MCP_BUSINESS_ID="
                    f"{result.business_id} and AMOEBA_MCP_PROFILE_ID to the owner's "
                    "profile id in backend/.env, or run `cli setup`, which does both."
                )
        finally:
            connection.close()
        return 0

    if arguments.command == "rotate-token-encryption-key":
        if len(arguments.new_key.strip()) < 32:
            raise ValueError("The new token encryption key must be at least 32 characters.")
        database_url = settings.database_url.get_secret_value()
        database_url = _psycopg2_dsn(database_url)
        connection = psycopg2.connect(database_url)
        try:
            current_key = token_secrets.token_encryption_key(settings)

            def _reencrypt(column: str) -> str:
                """Decrypt with the current key, re-encrypt with the new one."""
                return token_secrets.encrypt_token_sql_positional(
                    token_secrets.decrypt_token_sql_positional(column)
                )

            gmail_sql = f"""
                UPDATE amoeba.gmail_connections
                SET refresh_token_encrypted = {_reencrypt("refresh_token_encrypted")},
                    access_token_encrypted = {_reencrypt("access_token_encrypted")}
                WHERE refresh_token_encrypted IS NOT NULL
                   OR access_token_encrypted IS NOT NULL
            """
            stripe_sql = f"""
                UPDATE amoeba.stripe_connections
                SET api_key_encrypted = {_reencrypt("api_key_encrypted")}
                WHERE api_key_encrypted IS NOT NULL
                  AND length(api_key_encrypted) > 0
            """
            # The deployment's own Google client secret and Anthropic key, when
            # they were entered on the Setup screen rather than given to the
            # environment. Omitting them here would leave the deployment unable
            # to reach Google or Anthropic after a rotation that reported success.
            deployment_sql = f"""
                UPDATE amoeba.deployment_settings
                SET value_encrypted = {_reencrypt("value_encrypted")}
                WHERE length(value_encrypted) > 0
            """

            with connection:
                with connection.cursor() as cursor:
                    # All three statements share one transaction. A rotation
                    # that re-encrypted Gmail and then failed on Stripe would
                    # leave the halves under different keys, and no single key
                    # would open the database again.
                    cursor.execute(
                        gmail_sql,
                        (current_key, arguments.new_key, current_key, arguments.new_key),
                    )
                    gmail_rows = cursor.rowcount
                    cursor.execute(stripe_sql, (current_key, arguments.new_key))
                    stripe_rows = cursor.rowcount
                    cursor.execute(deployment_sql, (current_key, arguments.new_key))
                    deployment_rows = cursor.rowcount
                    print(
                        f"Re-encrypted {gmail_rows} Gmail connection(s), "
                        f"{stripe_rows} Stripe connection(s) and "
                        f"{deployment_rows} deployment setting(s)."
                    )
        finally:
            connection.close()
        return 0
    if arguments.command != "bootstrap-uat":
        return 2
    if settings.environment not in (Environment.LOCAL, Environment.TEST):
        raise ValueError("UAT bootstrap is available only in local or test environments.")
    database_url = settings.database_url.get_secret_value()
    database_url = _psycopg2_dsn(database_url)
    connection = psycopg2.connect(database_url)
    try:
        business_id = bootstrap_uat(
            connection,
            profile_email=arguments.profile_email,
            business_name=arguments.business_name,
        )
    finally:
        connection.close()
    print(business_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
