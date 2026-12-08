"""Administering what each role may do.

Until this existed the only code that had ever written a permission grant was
`bootstrap-uat`, hardcoded to one business and one role — so every other
business was administered from a database console, or not at all. Since writes
stopped being gated on the environment, these grants are the only thing between
a member and the books.
"""

from uuid import UUID

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.core.errors import ApplicationError
from amoeba_api.services import role_permissions as svc

BUSINESS = UUID("10000000-0000-0000-0000-0000000000c1")


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


@pytest.fixture()
async def seeded(clean_database):
    """A business with two roles and one member holding the first."""
    with clean_database.cursor() as cursor:
        # `clean_database` truncates every table in the schema, including the
        # `permissions` catalogue that a migration seeds — so reference data has
        # to be put back by any test that depends on it.
        cursor.executemany(
            "INSERT INTO amoeba.permissions (permission_key, module_key, risk_level) "
            "VALUES (%s,%s,%s) ON CONFLICT (permission_key) DO NOTHING",
            [
                ("accounting.write", "accounting", "high"),
                ("ledger.post", "accounting", "high"),
                ("orders.write", "commerce", "medium"),
                ("invoices.write", "invoicing", "medium"),
                ("customers.read", "crm", "low"),
                ("memberships.manage", "business", "high"),
            ],
        )
        cursor.execute(
            "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
            "VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",
            (BUSINESS, "Roles Co LLC", "Roles Co", "roles-co"),
        )
        cursor.execute(
            "INSERT INTO amoeba.business_roles "
            "(business_id, role_key, name, is_system, risk_ceiling) VALUES "
            "(%s,'owner','Owner',true,'high'), (%s,'contractor','Contractor',true,'medium')",
            (BUSINESS, BUSINESS),
        )
        cursor.execute(
            "INSERT INTO amoeba.user_profiles (id, display_name, status) "
            "VALUES (%s,'Someone','active') RETURNING id",
            (UUID("10000000-0000-0000-0000-0000000000c2"),),
        )
        profile_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO amoeba.business_memberships (business_id, user_id, status) "
            "VALUES (%s,%s,'active') RETURNING id",
            (BUSINESS, profile_id),
        )
        membership_id = cursor.fetchone()[0]
        cursor.execute(
            "SELECT id FROM amoeba.business_roles "
            "WHERE business_id=%s AND role_key='owner'",
            (BUSINESS,),
        )
        owner_role = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO amoeba.membership_roles (business_id, membership_id, role_id) "
            "VALUES (%s,%s,%s)",
            (BUSINESS, membership_id, owner_role),
        )
    clean_database.commit()

    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    async with AsyncSession(engine) as session:
        yield session
    await engine.dispose()


async def _role(session, role_key: str) -> UUID:
    return (await session.execute(text("""
        SELECT id FROM amoeba.business_roles
        WHERE business_id = :bid AND role_key = :key
    """), {"bid": BUSINESS, "key": role_key})).scalar_one()


# ── Reading ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_the_matrix_shows_every_role_and_permission(seeded) -> None:
    matrix = await svc.get_role_matrix(seeded, business_id=BUSINESS)

    assert {role["role_key"] for role in matrix["roles"]} == {"owner", "contractor"}
    assert {p["permission_key"] for p in matrix["permissions"]} >= {
        "accounting.write",
        "orders.write",
    }
    assert all(role["granted"] == [] for role in matrix["roles"])


@pytest.mark.anyio
async def test_the_matrix_counts_who_holds_each_role(seeded) -> None:
    """Revoking from a role nobody holds is harmless; revoking from the role
    three people have is the same click with a very different consequence."""
    matrix = await svc.get_role_matrix(seeded, business_id=BUSINESS)
    counts = {role["role_key"]: role["member_count"] for role in matrix["roles"]}

    assert counts == {"owner": 1, "contractor": 0}


# ── Writing ───────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_setting_permissions_grants_and_reports_what_changed(seeded) -> None:
    role_id = await _role(seeded, "owner")

    result = await svc.set_role_permissions(
        seeded,
        business_id=BUSINESS,
        role_id=role_id,
        permission_keys=["accounting.write", "orders.write"],
    )

    assert result["granted"] == ["accounting.write", "orders.write"]
    assert result["revoked"] == []


@pytest.mark.anyio
async def test_the_set_is_replaced_not_added_to(seeded) -> None:
    """The property the whole endpoint rests on.

    If it were additive, the only way to remove a permission would be a second
    call nobody remembers to make — and a permission left behind is exactly the
    failure that matters here.
    """
    role_id = await _role(seeded, "owner")
    await svc.set_role_permissions(
        seeded, business_id=BUSINESS, role_id=role_id,
        permission_keys=["accounting.write", "orders.write", "invoices.write"],
    )

    result = await svc.set_role_permissions(
        seeded, business_id=BUSINESS, role_id=role_id,
        permission_keys=["orders.write"],
    )

    assert result["revoked"] == ["accounting.write", "invoices.write"]
    assert result["unchanged"] == ["orders.write"]

    matrix = await svc.get_role_matrix(seeded, business_id=BUSINESS)
    owner = next(r for r in matrix["roles"] if r["role_key"] == "owner")
    assert owner["granted"] == ["orders.write"]


@pytest.mark.anyio
async def test_an_empty_set_revokes_everything(seeded) -> None:
    role_id = await _role(seeded, "owner")
    await svc.set_role_permissions(
        seeded, business_id=BUSINESS, role_id=role_id,
        permission_keys=["accounting.write"],
    )

    result = await svc.set_role_permissions(
        seeded, business_id=BUSINESS, role_id=role_id, permission_keys=[]
    )

    assert result["revoked"] == ["accounting.write"]
    matrix = await svc.get_role_matrix(seeded, business_id=BUSINESS)
    assert all(role["granted"] == [] for role in matrix["roles"])


@pytest.mark.anyio
async def test_one_role_is_changed_without_disturbing_another(seeded) -> None:
    owner = await _role(seeded, "owner")
    contractor = await _role(seeded, "contractor")
    await svc.set_role_permissions(
        seeded, business_id=BUSINESS, role_id=owner,
        permission_keys=["accounting.write"],
    )

    await svc.set_role_permissions(
        seeded, business_id=BUSINESS, role_id=contractor,
        permission_keys=["orders.write"],
    )

    matrix = await svc.get_role_matrix(seeded, business_id=BUSINESS)
    granted = {r["role_key"]: r["granted"] for r in matrix["roles"]}
    assert granted == {"owner": ["accounting.write"], "contractor": ["orders.write"]}


# ── Refusals ──────────────────────────────────────────────────────────────────


@pytest.mark.anyio
async def test_an_unknown_permission_is_refused_rather_than_ignored(seeded) -> None:
    """A typo would otherwise be stored as "no permission", which reads on
    screen as a deliberate denial rather than a mistake."""
    role_id = await _role(seeded, "owner")

    with pytest.raises(ApplicationError) as raised:
        await svc.set_role_permissions(
            seeded, business_id=BUSINESS, role_id=role_id,
            permission_keys=["accounting.write", "accounting.wrte"],
        )

    assert raised.value.problem_type == "unknown-permission"
    assert "accounting.wrte" in raised.value.detail


@pytest.mark.anyio
async def test_a_typo_grants_nothing_at_all(seeded) -> None:
    """The refusal must be before any write, not after a partial one."""
    role_id = await _role(seeded, "owner")

    with pytest.raises(ApplicationError):
        await svc.set_role_permissions(
            seeded, business_id=BUSINESS, role_id=role_id,
            permission_keys=["orders.write", "nope.write"],
        )

    matrix = await svc.get_role_matrix(seeded, business_id=BUSINESS)
    assert all(role["granted"] == [] for role in matrix["roles"])


@pytest.mark.anyio
async def test_a_role_from_another_business_is_not_found(seeded) -> None:
    with pytest.raises(ApplicationError) as raised:
        await svc.set_role_permissions(
            seeded, business_id=BUSINESS,
            role_id=UUID("10000000-0000-0000-0000-00000000dead"),
            permission_keys=[],
        )

    assert raised.value.problem_type == "role-not-found"


# ── The unenforced ceiling ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("risk", "ceiling", "over"),
    [
        ("high", "medium", True),
        ("high", "high", False),
        ("medium", "medium", False),
        ("low", "medium", False),
        ("medium", "low", True),
    ],
)
def test_the_ceiling_comparison(risk: str, ceiling: str, over: bool) -> None:
    assert svc.exceeds_ceiling(permission_risk=risk, role_ceiling=ceiling) is over


@pytest.mark.anyio
async def test_a_grant_above_the_ceiling_is_reported_but_allowed(seeded) -> None:
    """`risk_ceiling` has been stored and unenforced since roles existed.

    Surfacing it is honest; refusing would make a value nobody has ever honoured
    suddenly load-bearing, and silently invalidate whatever people rely on now.
    """
    contractor = await _role(seeded, "contractor")  # capped at medium

    result = await svc.set_role_permissions(
        seeded, business_id=BUSINESS, role_id=contractor,
        permission_keys=["accounting.write"],  # high
    )

    assert result["granted"] == ["accounting.write"]
    assert svc.exceeds_ceiling(permission_risk="high", role_ceiling="medium")
