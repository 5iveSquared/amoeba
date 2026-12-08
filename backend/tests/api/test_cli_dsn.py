"""Converting the application's database URL into one psycopg2 accepts.

Every CLI command connects with psycopg2 while the application itself uses
asyncpg, so each has to translate the stored URL. Swapping the driver prefix
looked sufficient and was not: asyncpg spells its TLS option `?ssl`, which
psycopg2 rejects as an unknown parameter — and `?ssl` is exactly how the URL
arrives from a hosted database.

The result was that `grant-role-permission` and `rotate-token-encryption-key`
both failed against production while working locally, where the URL carries no
TLS parameter at all. Nothing caught it because nothing had ever run either
command against a hosted database.
"""

import pytest

from amoeba_api.cli import _psycopg2_dsn


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        # The shape that broke it: asyncpg's bare `?ssl`.
        (
            "postgresql+asyncpg://u:p@host:5432/db?ssl",
            "postgresql://u:p@host:5432/db?sslmode=require",
        ),
        (
            "postgresql+asyncpg://u:p@host:5432/db?ssl=true",
            "postgresql://u:p@host:5432/db?sslmode=require",
        ),
        (
            "postgresql+asyncpg://u:p@host:5432/db?ssl=require",
            "postgresql://u:p@host:5432/db?sslmode=require",
        ),
        # No TLS parameter — the local case, which is why this went unnoticed.
        (
            "postgresql+asyncpg://u:p@localhost:5432/amoeba",
            "postgresql://u:p@localhost:5432/amoeba",
        ),
        # Already a libpq URL: left alone rather than mangled.
        (
            "postgresql://u:p@host:5432/db?sslmode=require",
            "postgresql://u:p@host:5432/db?sslmode=require",
        ),
    ],
)
def test_the_url_becomes_something_libpq_accepts(given: str, expected: str) -> None:
    assert _psycopg2_dsn(given) == expected


def test_other_parameters_survive_the_conversion() -> None:
    """Only the TLS option is asyncpg-specific; the rest must pass through."""
    converted = _psycopg2_dsn(
        "postgresql+asyncpg://u:p@host:5432/db?ssl=true&application_name=amoeba"
    )
    assert "sslmode=require" in converted
    assert "application_name=amoeba" in converted


def test_the_converted_url_actually_parses() -> None:
    """The real assertion: psycopg2 itself must accept it.

    Comparing strings only proves the shape I expected; this proves the shape
    the library expects, which is what failed in production.
    """
    psycopg2 = pytest.importorskip("psycopg2")

    parsed = psycopg2.extensions.parse_dsn(
        _psycopg2_dsn("postgresql+asyncpg://u:p@host:5432/db?ssl")
    )

    assert parsed["sslmode"] == "require"
    assert parsed["host"] == "host"
    assert parsed["dbname"] == "db"


def test_the_unconverted_url_is_what_psycopg2_refuses() -> None:
    """Pins the bug itself, so a future 'simplification' cannot reintroduce it."""
    psycopg2 = pytest.importorskip("psycopg2")

    with pytest.raises(psycopg2.ProgrammingError):
        psycopg2.extensions.parse_dsn("postgresql://u:p@host:5432/db?ssl")
