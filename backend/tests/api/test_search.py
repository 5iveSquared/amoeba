"""Workspace search — what the home screen's box does now that it does anything.

It is a finder, not an oracle: it returns records, never an interpretation of
them. Most of what is worth testing is the boundary of that promise — that it
does not match everything, does not surface entries that are not part of the
books, and admits when it has truncated.
"""

from uuid import UUID

import pytest
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.services.search import MINIMUM_QUERY_LENGTH, _escape, search_business

BUSINESS = UUID("10000000-0000-0000-0000-0000000000e1")
OTHER = UUID("10000000-0000-0000-0000-0000000000e2")


def _async_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


@pytest.fixture()
async def db(clean_database):
    with clean_database.cursor() as cursor:
        for bid, name, slug in (
            (BUSINESS, "Search Co", "search-co"),
            (OTHER, "Other Co", "other-co"),
        ):
            cursor.execute(
                "INSERT INTO amoeba.businesses (id, legal_name, display_name, slug) "
                "VALUES (%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",
                (bid, f"{name} LLC", name, slug),
            )
        cursor.executemany(
            "INSERT INTO amoeba.parties (business_id, party_type, display_name, status) "
            "VALUES (%s,%s,%s,'active')",
            [
                (BUSINESS, "organization", "SerpApi, LLC"),
                (BUSINESS, "organization", "Discount 50% Supplies"),
                (OTHER, "organization", "SerpApi, LLC"),
            ],
        )
    clean_database.commit()
    engine = create_async_engine(_async_url(clean_database), poolclass=NullPool)
    async with AsyncSession(engine) as session:
        yield session
    await engine.dispose()


@pytest.mark.anyio
async def test_it_finds_a_record_by_name(db) -> None:
    result = await search_business(db, business_id=BUSINESS, query="serpapi")

    titles = [r["title"] for g in result["groups"] for r in g["results"]]
    assert "SerpApi, LLC" in titles


@pytest.mark.anyio
async def test_it_does_not_reach_into_another_business(db) -> None:
    """Every query is business-scoped; the other tenant has an identical row."""
    result = await search_business(db, business_id=BUSINESS, query="serpapi")

    assert sum(len(g["results"]) for g in result["groups"]) == 1


@pytest.mark.anyio
async def test_a_one_character_query_is_refused_rather_than_answered(db) -> None:
    """Below two characters a query matches most of the database, and a page of
    everything is indistinguishable from a broken search."""
    result = await search_business(db, business_id=BUSINESS, query="s")

    assert result["too_short"] is True
    assert result["groups"] == []


@pytest.mark.anyio
async def test_blank_input_returns_nothing(db) -> None:
    assert (await search_business(db, business_id=BUSINESS, query="   "))["too_short"]


# ── Wildcards ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("50%", "50\\%"), ("a_b", "a\\_b"), ("back\\slash", "back\\\\slash"), ("plain", "plain")],
)
def test_like_wildcards_are_escaped(raw: str, expected: str) -> None:
    assert _escape(raw) == expected


@pytest.mark.anyio
async def test_a_percent_sign_matches_itself(db) -> None:
    """Unescaped, "50%" is the LIKE pattern for "anything starting 50" and would
    return most of the database — which reads as a broken search, not a
    wildcard."""
    result = await search_business(db, business_id=BUSINESS, query="50%")

    titles = [r["title"] for g in result["groups"] for r in g["results"]]
    assert titles == ["Discount 50% Supplies"]


@pytest.mark.anyio
async def test_a_bare_wildcard_cannot_dump_the_database(db) -> None:
    """`%` on its own is one character, so the minimum-length rule catches it
    before the escaping needs to. Two defences, and the outer one is the reason
    a lone wildcard can never return everything."""
    result = await search_business(db, business_id=BUSINESS, query="%")

    assert result["too_short"] is True
    assert result["groups"] == []


@pytest.mark.anyio
async def test_a_percent_inside_a_longer_query_still_matches_literally(db) -> None:
    result = await search_business(db, business_id=BUSINESS, query="% Sup")

    titles = [r["title"] for g in result["groups"] for r in g["results"]]
    assert titles == ["Discount 50% Supplies"]


# ── Honesty about truncation ──────────────────────────────────────────────────


@pytest.mark.anyio
async def test_the_response_states_its_own_cap(db) -> None:
    """A full group may be hiding more, and the caller has to be able to tell."""
    result = await search_business(db, business_id=BUSINESS, query="serpapi")

    assert result["per_group_limit"] >= 1
    assert result["query"] == "serpapi"


@pytest.mark.anyio
async def test_each_group_is_capped(db, clean_database) -> None:
    with clean_database.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO amoeba.parties (business_id, party_type, display_name, status) "
            "VALUES (%s,'organization',%s,'active')",
            [(BUSINESS, f"Widget Supplier {n}") for n in range(12)],
        )
    clean_database.commit()

    result = await search_business(db, business_id=BUSINESS, query="widget")

    group = next(g for g in result["groups"] if g["results"])
    assert len(group["results"]) == result["per_group_limit"]


@pytest.mark.anyio
async def test_minimum_length_is_stated_not_hidden(db) -> None:
    assert MINIMUM_QUERY_LENGTH == 2
