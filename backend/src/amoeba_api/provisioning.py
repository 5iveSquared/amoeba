"""The way into an empty installation: the first owner and their businesses.

Sign-in only ever links to a profile that already exists (see
`_claim_invitation` in `auth/dependencies.py`), so on a fresh database nobody
can get in. These two functions are the way out of that circle. They are run
from the command line by whoever holds database credentials (`cli setup`, or
`create-owner` and `create-business`), never exposed as an API, for the same
reason as `grant-role-permission`: an unguarded endpoint would exist forever to
solve a problem that occurs once.

The owner is `active` from the start, so the local MCP server can act as them
straight away with no web sign-in. Whoever ran the command already holds the
database, so making them wait for a sign-in protects nothing. Neither function
signs anyone in: if the owner later signs in to the web app with that address,
verified, sign-in links their identity to this profile.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from uuid import UUID

OWNER_ROLE_KEY = "owner"

# Default GL accounts every new business gets, so products have somewhere to
# post income and cost to. A real starter chart comes with the New business
# wizard; see docs/features/open-source-self-hosting.md, phase 2a.
DEFAULT_ACCOUNTS = (
    ("4000", "Product Sales", "income", "credit", "product_income_account_id"),
    ("4100", "Service Revenue", "income", "credit", "service_income_account_id"),
    ("5000", "Cost of Goods Sold", "expense_direct_cost", "debit", "product_expense_account_id"),
)

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class OwnerResult:
    profile_id: UUID
    email: str
    status: str
    created: bool


@dataclass(frozen=True)
class BusinessResult:
    business_id: UUID
    slug: str
    membership_status: str
    created: bool


def business_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise ValueError("Business name must contain letters or numbers.")
    return slug


def _normalise_email(email: str) -> str:
    email = email.strip()
    if not _EMAIL.match(email):
        raise ValueError(f"{email!r} is not an email address.")
    return email


def create_owner(connection, *, email: str, display_name: str | None = None) -> OwnerResult:
    """Create the person who will own this installation's first business,
    active straight away.

    Idempotent: a second run for the same address returns the profile the first
    one made. A profile still `invited` (made by an older version, or invited
    from the web app) is made active, with any business it was invited to. An
    address that already signed in is left as it is. A suspended or deactivated
    profile is refused rather than reopened, because reopening it would undo an
    administrator's decision.
    """
    email = _normalise_email(email)
    with connection:
        with connection.cursor() as cursor:
            # citext: the comparison ignores case, as admission's does.
            cursor.execute(
                "SELECT id, status FROM amoeba.user_profiles WHERE primary_email = %s",
                (email,),
            )
            existing = cursor.fetchall()
            if len(existing) > 1:
                raise ValueError(
                    f"{len(existing)} profiles share {email}; resolve that before "
                    "creating an owner, or sign-in will refuse every one of them."
                )
            if existing:
                profile_id, status = existing[0]
                if status in ("suspended", "deactivated"):
                    raise ValueError(
                        f"The profile for {email} is {status}. Reactivate it "
                        "deliberately rather than through create-owner."
                    )
                if status == "invited":
                    _activate(cursor, profile_id)
                    status = "active"
                return OwnerResult(profile_id, email, status, created=False)

            cursor.execute(
                """
                INSERT INTO amoeba.user_profiles (
                    display_name, primary_email, status, admitted_at
                )
                VALUES (%s, %s, 'active', now())
                RETURNING id
                """,
                (display_name or email.split("@", 1)[0], email),
            )
            return OwnerResult(cursor.fetchone()[0], email, "active", created=True)


def _activate(cursor, profile_id: UUID) -> None:
    cursor.execute(
        """
        UPDATE amoeba.user_profiles
        SET status = 'active', admitted_at = COALESCE(admitted_at, now()),
            updated_at = now()
        WHERE id = %s AND status = 'invited'
        """,
        (profile_id,),
    )
    cursor.execute(
        """
        UPDATE amoeba.business_memberships
        SET status = 'active', joined_at = COALESCE(joined_at, now()),
            updated_at = now()
        WHERE user_id = %s AND status = 'invited'
        """,
        (profile_id,),
    )


def create_business(
    connection,
    *,
    owner_email: str,
    name: str,
    legal_name: str | None = None,
    country_code: str = "US",
    base_currency: str = "USD",
    timezone: str = "America/New_York",
    fiscal_year_start_month: int = 1,
) -> BusinessResult:
    """Create a business owned by `owner_email`, with an Owner role holding
    every permission the installation defines.

    Idempotent for the same owner and name. A re-run also hands the owner any
    permission a migration has added since, so upgrading never leaves the one
    person who can grant permissions unable to use a new feature. Grants are
    only ever added here, never removed. A re-run changes nothing else: the
    default accounts are seeded only when the business is created.

    The membership opens with the profile: `active` straight away if the owner
    has already signed in, otherwise `invited`, which their first sign-in turns
    `active`.
    """
    owner_email = _normalise_email(owner_email)
    slug = business_slug(name)
    if not 1 <= fiscal_year_start_month <= 12:
        raise ValueError("Fiscal year start month must be between 1 and 12.")

    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, status FROM amoeba.user_profiles
                WHERE primary_email = %s AND status IN ('invited', 'active')
                """,
                (owner_email,),
            )
            owners = cursor.fetchall()
            if len(owners) != 1:
                raise ValueError(
                    f"No single invited or active profile for {owner_email}. "
                    "Run create-owner for that address first."
                )
            owner_id, owner_status = owners[0]

            cursor.execute("SELECT count(*) FROM amoeba.permissions")
            if cursor.fetchone()[0] == 0:
                raise ValueError(
                    "No permissions are installed. Apply the database migrations "
                    "before creating a business."
                )

            cursor.execute(
                """
                SELECT id FROM amoeba.businesses
                WHERE slug = %s AND archived_at IS NULL
                FOR UPDATE
                """,
                (slug,),
            )
            existing = cursor.fetchone()
            created = existing is None
            if created:
                cursor.execute(
                    """
                    INSERT INTO amoeba.businesses (
                        legal_name, display_name, slug, country_code, base_currency,
                        timezone, fiscal_year_start_month, status, created_by_user_id
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 'active', %s)
                    RETURNING id
                    """,
                    (
                        legal_name or name, name, slug, country_code.upper(),
                        base_currency.upper(), timezone, fiscal_year_start_month,
                        owner_id,
                    ),
                )
                business_id = cursor.fetchone()[0]
            else:
                business_id = existing[0]
                cursor.execute(
                    """
                    SELECT 1
                    FROM amoeba.business_memberships m
                    JOIN amoeba.membership_roles mr
                      ON mr.business_id = m.business_id AND mr.membership_id = m.id
                    JOIN amoeba.business_roles r
                      ON r.business_id = mr.business_id AND r.id = mr.role_id
                    WHERE m.business_id = %s AND m.user_id = %s
                      AND m.status IN ('invited', 'active') AND m.archived_at IS NULL
                      AND r.role_key = %s AND r.archived_at IS NULL
                    """,
                    (business_id, owner_id, OWNER_ROLE_KEY),
                )
                if cursor.fetchone() is None:
                    raise ValueError(
                        f"A business with the slug {slug!r} already exists and "
                        f"{owner_email} does not own it. Choose another name."
                    )

            membership_status = "active" if owner_status == "active" else "invited"
            cursor.execute(
                """
                INSERT INTO amoeba.business_memberships (
                    business_id, user_id, status, joined_at
                )
                VALUES (%s, %s, %s, CASE WHEN %s = 'active' THEN now() END)
                ON CONFLICT (business_id, user_id)
                    WHERE status <> 'removed' AND archived_at IS NULL
                DO UPDATE SET updated_at = now()
                RETURNING id, status
                """,
                (business_id, owner_id, membership_status, membership_status),
            )
            membership_id, membership_status = cursor.fetchone()

            cursor.execute(
                """
                INSERT INTO amoeba.business_roles (
                    business_id, role_key, name, description, is_system,
                    risk_ceiling, created_by_user_id
                )
                VALUES (%s, %s, 'Owner', 'Full control of this business', true,
                    'high', %s)
                ON CONFLICT (business_id, role_key) WHERE archived_at IS NULL
                DO UPDATE SET updated_at = now()
                RETURNING id
                """,
                (business_id, OWNER_ROLE_KEY, owner_id),
            )
            role_id = cursor.fetchone()[0]
            cursor.execute(
                """
                INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id)
                VALUES (%s, %s, %s)
                ON CONFLICT (business_id, membership_id, role_id) DO NOTHING
                """,
                (business_id, membership_id, role_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.role_permissions (business_id, role_id, permission_id)
                SELECT %s, %s, id FROM amoeba.permissions
                ON CONFLICT (business_id, role_id, permission_id) DO NOTHING
                """,
                (business_id, role_id),
            )
            # Only for a business this call created. A re-run exists to refresh
            # the owner's permissions; reseeding here would rename the owner's
            # accounts back and replace `default_accounts`, which product
            # creation reads, silently changing where sales post.
            if created:
                ensure_default_accounts(cursor, business_id)

    return BusinessResult(business_id, slug, membership_status, created)


def ensure_default_accounts(cursor, business_id: UUID) -> None:
    """Seed the product and service default GL accounts idempotently, and record
    their ids in business_settings so product creation can find them without
    hard-coding account codes."""
    default_account_ids: dict[str, str] = {}
    for account_code, name, account_type, normal_balance, settings_key in DEFAULT_ACCOUNTS:
        cursor.execute(
            """
            INSERT INTO amoeba.ledger_accounts (
                business_id, account_code, name, account_type, normal_balance
            )
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (business_id, account_code) DO UPDATE
                SET name = EXCLUDED.name
            RETURNING id
            """,
            (business_id, account_code, name, account_type, normal_balance),
        )
        default_account_ids[settings_key] = str(cursor.fetchone()[0])

    cursor.execute(
        """
        INSERT INTO amoeba.business_settings (business_id, namespace, settings)
        VALUES (%s, 'default_accounts', %s::jsonb)
        ON CONFLICT (business_id, namespace) WHERE archived_at IS NULL
        DO UPDATE SET settings = EXCLUDED.settings, updated_at = now()
        """,
        (business_id, json.dumps(default_account_ids)),
    )
