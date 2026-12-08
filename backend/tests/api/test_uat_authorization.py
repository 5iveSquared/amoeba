import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from amoeba_api.api.dependencies import (
    BusinessAccess,
    require_permission,
)
from amoeba_api.core.config import Environment, Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.schemas.businesses import BusinessRead


FIRST_BUSINESS = uuid4()
UAT_BUSINESS = uuid4()


def _access(business_id):
    return BusinessAccess(
        membership_id=uuid4(),
        business=BusinessRead(
            id=business_id,
            legal_name="Amoeba UAT",
            display_name="Amoeba UAT",
            slug="amoeba-uat",
            business_type=None,
            country_code="US",
            timezone="America/New_York",
            base_currency="USD",
            status="active",
        ),
    )


class _PermissionResult:
    def __init__(self, allowed: bool):
        self.allowed = allowed

    def scalar_one(self):
        return self.allowed


class _PermissionSession:
    def __init__(self, allowed: bool, is_uat: bool = True):
        self.allowed = allowed
        self.is_uat = is_uat

    async def execute(self, statement, parameters):
        result = self.is_uat if "business_settings" in str(statement) else self.allowed
        return _PermissionResult(result)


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


def _database_access(connection, *, archived_role=False, cross_business_role=False):
    business_id = uuid4()
    user_id = uuid4()
    membership_id = uuid4()
    permission_id = uuid4()
    role_id = uuid4()
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.user_profiles (
                    id, auth_user_id, display_name, primary_email, status
                )
                VALUES (%s, %s, 'UAT Operator', 'operator@example.com', 'active')
                """,
                (user_id, uuid4()),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status
                )
                VALUES (%s, 'Amoeba UAT', 'Amoeba UAT', 'amoeba-uat', 'active')
                """,
                (business_id,),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.business_settings (business_id, namespace, settings)
                VALUES (%s, 'environment', '{"kind":"uat"}'::jsonb)
                """,
                (business_id,),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.business_memberships (
                    id, business_id, user_id, status, joined_at
                )
                VALUES (%s, %s, %s, 'active', now())
                """,
                (membership_id, business_id, user_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.permissions (
                    id, permission_key, module_key, risk_level
                )
                VALUES (%s, 'customers.write', 'crm', 'medium')
                """,
                (permission_id,),
            )
            if cross_business_role:
                other_business_id = uuid4()
                cursor.execute(
                    """
                    INSERT INTO amoeba.businesses (
                        id, legal_name, display_name, slug, status
                    )
                    VALUES (%s, 'Other', 'Other', 'other-business', 'active')
                    """,
                    (other_business_id,),
                )
                cursor.execute(
                    """
                    INSERT INTO amoeba.business_roles (
                        id, business_id, role_key, name, risk_ceiling
                    )
                    VALUES (%s, %s, 'other_operator', 'Other Operator', 'medium')
                    """,
                    (role_id, other_business_id),
                )
                cursor.execute("SET LOCAL session_replication_role = replica")
                cursor.execute(
                    """
                    INSERT INTO amoeba.membership_roles (
                        business_id, membership_id, role_id
                    )
                    VALUES (%s, %s, %s)
                    """,
                    (business_id, membership_id, role_id),
                )
                cursor.execute(
                    """
                    INSERT INTO amoeba.role_permissions (
                        business_id, role_id, permission_id
                    )
                    VALUES (%s, %s, %s)
                    """,
                    (business_id, role_id, permission_id),
                )
            else:
                cursor.execute(
                    """
                    INSERT INTO amoeba.business_roles (
                        id, business_id, role_key, name, risk_ceiling, archived_at
                    )
                    VALUES (%s, %s, 'uat_operator', 'UAT Operator', 'medium', %s)
                    """,
                    (role_id, business_id, None),
                )
                if archived_role:
                    cursor.execute(
                        """
                        UPDATE amoeba.business_roles
                        SET archived_at = now()
                        WHERE id = %s
                        """,
                        (role_id,),
                    )
                cursor.execute(
                    """
                    INSERT INTO amoeba.membership_roles (
                        business_id, membership_id, role_id
                    )
                    VALUES (%s, %s, %s)
                    """,
                    (business_id, membership_id, role_id),
                )
                cursor.execute(
                    """
                    INSERT INTO amoeba.role_permissions (
                        business_id, role_id, permission_id
                    )
                    VALUES (%s, %s, %s)
                    """,
                    (business_id, role_id, permission_id),
                )
    return _access_for_database(business_id, membership_id)


def _access_for_database(business_id, membership_id):
    return BusinessAccess(
        membership_id=membership_id,
        business=BusinessRead(
            id=business_id,
            legal_name="Amoeba UAT",
            display_name="Amoeba UAT",
            slug="amoeba-uat",
            business_type=None,
            country_code="US",
            timezone="America/New_York",
            base_currency="USD",
            status="active",
        ),
    )


def _require_database_write(connection, access):
    async def run():
        engine = create_async_engine(_async_database_url(connection))
        try:
            async with AsyncSession(engine) as session:
                return await require_permission(
                    access,
                    "customers.write",
                    session,
                    Settings(
                        environment=Environment.LOCAL,
                        uat_business_id=access.business.id,
                    ),
                )
        finally:
            await engine.dispose()

    return asyncio.run(run())


@pytest.fixture()
def local_settings():
    return Settings(
        environment=Environment.LOCAL,
        uat_business_id=UAT_BUSINESS,
    )


@pytest.mark.asyncio
async def test_a_business_that_is_not_uat_is_no_longer_refused_for_that_reason(
    local_settings,
):
    """The gate this replaced refused every business except the UAT one.

    That made a deployed Amoeba read-only: fifty-one endpoints returned 403 in
    staging and production whatever the caller was entitled to do. What decides
    now is the permission, and nothing else.
    """
    access = _access(FIRST_BUSINESS)

    assert (
        await require_permission(
            access, "customers.write", _PermissionSession(allowed=True), local_settings
        )
        is access
    )


@pytest.mark.asyncio
async def test_write_guard_rejects_missing_permission(local_settings):
    with pytest.raises(ApplicationError) as raised:
        await require_permission(
            _access(UAT_BUSINESS),
            "customers.write",
            _PermissionSession(allowed=False),
            local_settings,
        )

    assert raised.value.problem_type == "permission-denied"


@pytest.mark.asyncio
async def test_write_guard_returns_access_for_uat_operator(local_settings):
    access = _access(UAT_BUSINESS)

    assert (
        await require_permission(
            access,
            "customers.write",
            _PermissionSession(allowed=True),
            local_settings,
        )
        is access
    )


@pytest.mark.asyncio
async def test_write_guard_allows_test_environment():
    access = _access(UAT_BUSINESS)
    settings = Settings(
        environment=Environment.TEST,
        uat_business_id=UAT_BUSINESS,
    )

    assert (
        await require_permission(
            access,
            "customers.write",
            _PermissionSession(allowed=True),
            settings,
        )
        is access
    )


@pytest.mark.asyncio
async def test_writes_work_in_production_when_the_permission_is_held():
    """The point of the change. A deployed instance must not be read-only."""
    for environment in (Environment.STAGING, Environment.PRODUCTION):
        settings = Settings(
            environment=environment,
            database_url="postgresql+asyncpg://unused",
            supabase_url="https://example.supabase.co",
            supabase_jwt_audience="authenticated",
            gcs_bucket="amoeba-files",
            google_scheduler_token="s" * 40,
            token_encryption_key="k" * 40,
        )
        access = _access(FIRST_BUSINESS)

        assert (
            await require_permission(
                access, "customers.write", _PermissionSession(allowed=True), settings
            )
            is access
        )


@pytest.mark.asyncio
async def test_production_still_refuses_a_caller_without_the_permission():
    """Removing the environment gate must not become "production allows all".

    A role with nothing attached grants nothing, which is why this change opens
    no business that has not been deliberately provisioned.
    """
    settings = Settings(
        environment=Environment.PRODUCTION,
        database_url="postgresql+asyncpg://unused",
        supabase_url="https://example.supabase.co",
        supabase_jwt_audience="authenticated",
        gcs_bucket="amoeba-files",
        google_scheduler_token="s" * 40,
        token_encryption_key="k" * 40,
    )

    with pytest.raises(ApplicationError) as raised:
        await require_permission(
            _access(FIRST_BUSINESS),
            "customers.write",
            _PermissionSession(allowed=False),
            settings,
        )

    assert raised.value.problem_type == "permission-denied"


@pytest.mark.asyncio
async def test_the_uat_environment_marker_no_longer_decides_anything(local_settings):
    """`business_settings.environment.kind = 'uat'` was a second gate.

    It is not consulted now. A business without the marker is writable exactly
    when its caller holds the permission, like any other.
    """
    access = _access(UAT_BUSINESS)

    assert (
        await require_permission(
            access,
            "customers.write",
            _PermissionSession(allowed=True, is_uat=False),
            local_settings,
        )
        is access
    )


@pytest.mark.parametrize("cross_business_role", [False, True])
def test_write_guard_rejects_archived_or_cross_business_role(
    clean_database, cross_business_role
):
    access = _database_access(
        clean_database,
        archived_role=not cross_business_role,
        cross_business_role=cross_business_role,
    )

    with pytest.raises(ApplicationError) as raised:
        _require_database_write(clean_database, access)

    assert raised.value.problem_type == "permission-denied"
