"""The sidebar arrangement belongs to the person, not to the browser.

It used to live only in `localStorage`, so rearranging the sidebar on one
machine meant nothing on another, and clearing site data lost it. It now rides
along in the workspace payload the app already fetches and is saved back to the
account.

What is worth pinning here is not that a JSON blob round-trips. It is that the
profile written is always the caller's own — the id comes from the token, never
from the request — that one person's arrangement is invisible to another, and
that a stored value which no longer parses degrades to "never arranged" rather
than failing a workspace load over a sidebar.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.dependencies import get_session
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.config import Environment, Settings
from amoeba_api.main import create_app

BUSINESS = UUID("10000000-0000-0000-0000-0000000000f1")
PERSON = UUID("40000000-0000-0000-0000-0000000000f2")
COLLEAGUE = UUID("40000000-0000-0000-0000-0000000000f3")

ARRANGEMENT = {
    "order": [
        {"view": "home", "group": "Core"},
        {"view": "bills", "group": "Purchases"},
    ],
    "collapsed": ["Books", "Tax"],
}


def _principal(profile_id: UUID) -> Principal:
    return Principal(
        profile_id=profile_id, auth_user_id=profile_id, email=None, display_name="Test"
    )


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


def _settings() -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        openapi_enabled=True,
    )


def _seed(connection) -> None:
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                "VALUES (%s,'Nav Co LLC','Nav Co','nav-co')",
                (BUSINESS,),
            )
            for profile_id in (PERSON, COLLEAGUE):
                cursor.execute(
                    "INSERT INTO amoeba.user_profiles (id, auth_user_id, display_name, status) "
                    "VALUES (%s,%s,'Person','active')",
                    (profile_id, profile_id),
                )
                cursor.execute(
                    "INSERT INTO amoeba.business_memberships (id, business_id, user_id, status) "
                    "VALUES (%s,%s,%s,'active')",
                    (uuid4(), BUSINESS, profile_id),
                )


class _Caller:
    profile_id = PERSON


@pytest.fixture()
def engine(clean_database):
    _seed(clean_database)
    made = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    try:
        yield made
    finally:
        asyncio.run(made.dispose())


@pytest.fixture()
def client(engine) -> Iterator[TestClient]:
    app = create_app(_settings())
    app.dependency_overrides[get_principal] = lambda: _principal(_Caller.profile_id)

    async def provide_session() -> AsyncIterator[AsyncSession]:
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    _Caller.profile_id = PERSON
    yield TestClient(app, raise_server_exceptions=False)
    _Caller.profile_id = PERSON


def _home(client: TestClient):
    return client.get(f"/v1/workspace/home?business_id={BUSINESS}")


def _stored(connection, profile_id: UUID):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT nav_preferences FROM amoeba.user_profiles WHERE id = %s", (profile_id,)
        )
        value = cursor.fetchone()[0]
    connection.commit()
    return value


def test_an_untouched_sidebar_reports_no_arrangement(client) -> None:
    response = _home(client)

    assert response.status_code == 200, response.text
    # The workspace response drops null fields, so "never arranged" reaches the
    # app as an absent key — which the sidebar reads as "use the defaults".
    assert response.json()["data"].get("nav_preferences") is None


def test_an_arrangement_comes_back_with_the_workspace(client) -> None:
    saved = client.put("/v1/me/nav-preferences", json=ARRANGEMENT)
    assert saved.status_code == 200, saved.text

    data = _home(client).json()["data"]["nav_preferences"]
    assert data["collapsed"] == ["Books", "Tax"]
    assert [entry["view"] for entry in data["order"]] == ["home", "bills"]


def test_it_writes_only_the_caller_own_profile(client, clean_database) -> None:
    client.put("/v1/me/nav-preferences", json=ARRANGEMENT)

    # The colleague never arranged anything, and nothing the caller sent could
    # name them: the profile comes from the token.
    assert _stored(clean_database, COLLEAGUE) is None
    assert _stored(clean_database, PERSON) is not None


def test_one_person_arrangement_is_invisible_to_another(client) -> None:
    client.put("/v1/me/nav-preferences", json=ARRANGEMENT)

    _Caller.profile_id = COLLEAGUE
    assert _home(client).json()["data"].get("nav_preferences") is None


def test_rearranging_again_replaces_what_was_there(client) -> None:
    client.put("/v1/me/nav-preferences", json=ARRANGEMENT)
    client.put(
        "/v1/me/nav-preferences",
        json={"order": [{"view": "agents", "group": "Operating"}], "collapsed": []},
    )

    data = _home(client).json()["data"]["nav_preferences"]
    assert [entry["view"] for entry in data["order"]] == ["agents"]
    assert data["collapsed"] == []


def test_clearing_it_is_reported_as_no_arrangement(client) -> None:
    client.put("/v1/me/nav-preferences", json=ARRANGEMENT)
    client.put("/v1/me/nav-preferences", json={"order": [], "collapsed": []})

    # Empty is "I reset it", which reads the same to the sidebar as never
    # having arranged it: the defaults.
    data = _home(client).json()["data"]["nav_preferences"]
    assert data == {"order": [], "collapsed": []}


def test_a_junk_arrangement_is_refused(client) -> None:
    refused = client.put(
        "/v1/me/nav-preferences", json={"order": [{"view": 7}], "collapsed": "Books"}
    )

    assert refused.status_code == 422


def test_an_unreadable_stored_value_does_not_break_the_workspace(
    client, clean_database
) -> None:
    # Written by an older release, or by hand. A sidebar preference is not
    # worth failing a workspace load over.
    with clean_database.cursor() as cursor:
        cursor.execute(
            "UPDATE amoeba.user_profiles SET nav_preferences = %s::jsonb WHERE id = %s",
            ('{"order": "not a list"}', PERSON),
        )
    clean_database.commit()

    response = _home(client)

    assert response.status_code == 200, response.text
    # The workspace response drops null fields, so "never arranged" reaches the
    # app as an absent key — which the sidebar reads as "use the defaults".
    assert response.json()["data"].get("nav_preferences") is None
