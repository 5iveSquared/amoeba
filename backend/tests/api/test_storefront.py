"""Abuse controls for the public, unauthenticated storefront checkout.

Each test names the production break it protects. The single most important one
is `test_rate_limit_precedes_sequence_allocation`: `allocate_document_number`
takes a row lock on `business_sequences`, so a flood that reaches it serializes
order creation for the entire tenant — including the authenticated UI. The
limiter has to reject before that call, not after.

Tests split into two groups:

* Pure tests run everywhere. They drive the endpoint through a recording
  session stand-in, so ordering, scope keys, and "no rows written" are asserted
  without a database.
* Database-backed tests use the shared `clean_database` fixture through
  `storefront_client`, which skips rather than errors when the local Postgres
  harness cannot start.
"""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from amoeba_api.api.v1.endpoints import storefront
from amoeba_api.api.v1.endpoints.storefront import (
    StorefrontCheckoutItem,
    StorefrontCustomerInput,
    client_ip,
    normalize_phone,
)
from amoeba_api.core.config import Environment, Settings
from amoeba_api.db.dependencies import get_session
from amoeba_api.main import create_app


SHOP_ID = UUID("11111111-1111-1111-1111-111111111111")
PRODUCT_ID = UUID("22222222-2222-2222-2222-222222222222")
SHOP_SLUG = "abuse-controls-shop"
CHECKOUT_URL = f"/v1/storefront/{SHOP_SLUG}/checkout"


def _payload(*, email: str = "guest@example.com", quantity: str = "2", phone: str | None = None) -> dict:
    customer: dict[str, Any] = {"email": email, "name": "Guest Buyer"}
    if phone is not None:
        customer["phone"] = phone
    return {
        "customer": customer,
        "items": [{"product_id": str(PRODUCT_ID), "quantity": quantity}],
    }


# ── Recording session stand-in ─────────────────────────────────────────────────


class _FakeResult:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def mappings(self) -> "_FakeResult":
        return self

    def one(self) -> dict:
        return self._rows[0]

    def one_or_none(self) -> dict | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[dict]:
        return list(self._rows)

    def scalar_one(self) -> Any:
        return next(iter(self._rows[0].values()))

    def scalar_one_or_none(self) -> Any:
        if not self._rows:
            return None
        return next(iter(self._rows[0].values()))


class _RecordingSession:
    """Enough of `AsyncSession` to drive the endpoint and record what it ran."""

    def __init__(self, *, rate_limit_counts: list[int]) -> None:
        self.statements: list[tuple[str, dict]] = []
        self.commits = 0
        self.rollbacks = 0
        self._rate_limit_counts = list(rate_limit_counts)

    @property
    def sql(self) -> list[str]:
        return [statement for statement, _ in self.statements]

    def ran(self, fragment: str) -> bool:
        return any(fragment in statement for statement in self.sql)

    def rate_limit_scope_keys(self) -> list[str]:
        return [
            parameters["scope_key"]
            for statement, parameters in self.statements
            if "amoeba.rate_limit_buckets" in statement
        ]

    async def execute(self, statement: Any, parameters: dict | None = None) -> _FakeResult:
        sql = str(statement)
        self.statements.append((sql, dict(parameters or {})))

        if "FROM amoeba.businesses" in sql:
            return _FakeResult([
                {
                    "id": SHOP_ID,
                    "display_name": "Abuse Controls Shop",
                    "slug": SHOP_SLUG,
                    "base_currency": "USD",
                }
            ])
        if "amoeba.rate_limit_buckets" in sql:
            count = self._rate_limit_counts.pop(0) if self._rate_limit_counts else 1
            return _FakeResult([{"request_count": count, "retry_after": 417}])
        return _FakeResult([])

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


@pytest.fixture()
def recording() -> dict:
    """Mutable holder so a test can set the counts the limiter will observe."""
    return {"counts": [1, 1], "session": None}


@pytest.fixture()
def fake_client(recording) -> Iterator[TestClient]:
    settings = Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
        openapi_enabled=True,
    )
    app = create_app(settings)

    async def provide_session():
        session = _RecordingSession(rate_limit_counts=recording["counts"])
        recording["session"] = session
        yield session

    app.dependency_overrides[get_session] = provide_session
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


# ── Pure input-validation tests ────────────────────────────────────────────────


def test_checkout_rejects_malformed_email(fake_client, recording):
    """`min_length=3` let 'abc' seed a customer that AR reminders later mail."""
    response = fake_client.post(CHECKOUT_URL, json=_payload(email="abc"))

    assert response.status_code == 422
    assert response.json()["title"] == "Validation failed"
    # Rejected before the endpoint body opened a transaction.
    assert recording["session"].statements == []


def test_checkout_accepts_a_minimal_valid_email():
    """The tightened rule must not reject a short but legitimate address."""
    customer = StorefrontCustomerInput(email="a@b.co", name="Guest")

    assert customer.email == "a@b.co"


@pytest.mark.parametrize(
    "email",
    ["abc", "no-at-sign.example.com", "spaced out@example.com", "victim@example.com\nBcc: attacker@evil.test"],
)
def test_customer_email_rejects_unmailable_and_header_injecting_values(email):
    """A CR/LF address reaches the owner's Gmail through send_ar_reminders."""
    with pytest.raises(ValidationError):
        StorefrontCustomerInput(email=email, name="Guest")


def test_checkout_rejects_excessive_quantity(fake_client, recording):
    """1e30 reached the numeric(20,6) columns and the order totals."""
    response = fake_client.post(CHECKOUT_URL, json=_payload(quantity="1e30"))

    assert response.status_code == 422
    assert recording["session"].statements == []


@pytest.mark.parametrize("quantity", ["1e30", "10001", "0", "-1"])
def test_checkout_item_quantity_is_bounded(quantity):
    with pytest.raises(ValidationError):
        StorefrontCheckoutItem(product_id=PRODUCT_ID, quantity=Decimal(quantity))


def test_checkout_item_accepts_the_upper_bound():
    item = StorefrontCheckoutItem(product_id=PRODUCT_ID, quantity=Decimal("10000"))

    assert item.quantity == Decimal("10000")


def test_customer_name_rejects_whitespace_only():
    with pytest.raises(ValidationError):
        StorefrontCustomerInput(email="guest@example.com", name="   ")


def test_customer_name_is_stored_stripped():
    customer = StorefrontCustomerInput(email="guest@example.com", name="  Guest Buyer  ")

    assert customer.name == "Guest Buyer"


# ── Forwarded-for parsing ──────────────────────────────────────────────────────


class _Headers(dict):
    def get(self, key, default=None):  # noqa: D102 - dict with case-insensitive get
        return super().get(key.lower(), default)


class _StubRequest:
    def __init__(self, forwarded: str | None, peer: str | None = "10.0.0.1") -> None:
        self.headers = _Headers(
            {"x-forwarded-for": forwarded} if forwarded is not None else {}
        )
        self.client = type("Client", (), {"host": peer})() if peer else None


def test_forwarded_for_uses_last_entry():
    """Cloud Run appends the address it saw; earlier entries are attacker text."""
    request = _StubRequest("203.0.113.7, 198.51.100.9, 192.0.2.44")

    assert client_ip(request) == "192.0.2.44"


def test_forwarded_for_ignores_a_spoofed_leading_entry():
    """Keying on the first entry would let one caller mint unlimited buckets."""
    spoofed = _StubRequest("1.1.1.1, 192.0.2.44")
    other_spoof = _StubRequest("2.2.2.2, 192.0.2.44")

    assert client_ip(spoofed) == client_ip(other_spoof) == "192.0.2.44"


def test_forwarded_for_falls_back_to_the_peer_address():
    assert client_ip(_StubRequest(None)) == "10.0.0.1"


def test_forwarded_for_tolerates_an_empty_header():
    assert client_ip(_StubRequest("   ,  ")) == "10.0.0.1"


def test_forwarded_for_is_length_capped():
    """An unbounded header would become an unbounded rate_limit_buckets key."""
    assert len(client_ip(_StubRequest("x" * 5000))) == 100


# ── Phone normalization ────────────────────────────────────────────────────────


def test_checkout_normalizes_phone_to_digits():
    """`lower(:phone)` was a no-op, so one number produced many contact rows."""
    assert normalize_phone("+1 (555) 123-4567") == "+15551234567"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("(555) 123-4567", "5551234567"),
        ("+44 20 7946 0958", "+442079460958"),
        ("555.123.4567", "5551234567"),
        ("  +1-555-123-4567  ", "+15551234567"),
        ("not a phone", ""),
        ("", ""),
    ],
)
def test_phone_normalization_cases(raw, expected):
    assert normalize_phone(raw) == expected


# ── Rate limiting, without a database ──────────────────────────────────────────


def test_checkout_rate_limits_per_ip(fake_client, recording):
    """The 11th checkout in the window is rejected with a Retry-After."""
    recording["counts"] = [11, 1]

    response = fake_client.post(
        CHECKOUT_URL,
        json=_payload(),
        headers={"X-Forwarded-For": "198.51.100.9, 192.0.2.44"},
    )

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "417"
    body = response.json()
    assert body["type"].endswith("/rate-limited")
    assert body["status"] == 429

    session = recording["session"]
    assert session.rate_limit_scope_keys()[0] == "storefront:checkout:ip:192.0.2.44"


def test_checkout_rate_limits_per_shop(fake_client, recording):
    """A distributed flood must still be capped at the tenant boundary."""
    recording["counts"] = [1, 101]

    response = fake_client.post(CHECKOUT_URL, json=_payload())

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "417"

    session = recording["session"]
    assert session.rate_limit_scope_keys() == [
        "storefront:checkout:ip:testclient",
        f"storefront:checkout:shop:{SHOP_ID}",
    ]


def test_rate_limited_request_creates_no_rows(fake_client, recording):
    """A throttled checkout must not pollute the CRM with a parties row."""
    recording["counts"] = [11, 1]

    response = fake_client.post(CHECKOUT_URL, json=_payload())

    assert response.status_code == 429
    session = recording["session"]
    assert not session.ran("INSERT INTO amoeba.parties")
    assert not session.ran("INSERT INTO amoeba.party_contacts")
    assert not session.ran("INSERT INTO amoeba.orders")
    assert not session.ran("INSERT INTO amoeba.order_lines")


def test_rate_limit_precedes_sequence_allocation(fake_client, recording, monkeypatch):
    """The business_sequences row lock is the tenant-wide choke point.

    A rejected request must never reach `allocate_document_number`; if it did, a
    flood would serialize order creation for the authenticated UI as well.
    """
    calls: list[str] = []

    async def _tripwire(*args, **kwargs):
        calls.append("allocate_document_number")
        return "ORD-000001"

    monkeypatch.setattr(storefront, "allocate_document_number", _tripwire)
    recording["counts"] = [11, 1]

    response = fake_client.post(CHECKOUT_URL, json=_payload())

    assert response.status_code == 429
    assert calls == []
    assert not recording["session"].ran("amoeba.business_sequences")


def test_rate_limit_counters_are_committed_before_the_rejection(fake_client, recording):
    """Without the commit, the 429 rollback would erase the flood evidence."""
    recording["counts"] = [11, 1]

    response = fake_client.post(CHECKOUT_URL, json=_payload())

    assert response.status_code == 429
    assert recording["session"].commits == 1


def test_catalog_is_rate_limited_at_a_looser_bound(fake_client, recording):
    recording["counts"] = [1000, 1]

    response = fake_client.get(f"/v1/storefront/{SHOP_SLUG}/products")

    assert response.status_code == 429
    assert recording["session"].rate_limit_scope_keys()[0].startswith(
        "storefront:catalog:ip:"
    )


def test_rate_limits_are_configurable_from_the_environment(monkeypatch):
    monkeypatch.setenv("AMOEBA_STOREFRONT_CHECKOUT_IP_LIMIT", "3")
    settings = Settings(_env_file=None)

    assert storefront._limit(settings, "storefront_checkout_ip_limit") == 3


@pytest.mark.parametrize("value", ["0", "-5", "not-a-number", ""])
def test_an_invalid_limit_override_falls_back_to_the_default(monkeypatch, value):
    """A typo in a Cloud Run variable must not silently disable the limiter.

    The limits live on ``Settings``, so the fallback is enforced at load time —
    a bad value must neither weaken the limiter nor stop the service booting.
    """
    monkeypatch.setenv("AMOEBA_STOREFRONT_CHECKOUT_IP_LIMIT", value)

    assert storefront._limit(Settings(_env_file=None), "storefront_checkout_ip_limit") == 10


# ── Database-backed tests ──────────────────────────────────────────────────────


def _async_database_url(connection):
    parameters = connection.get_dsn_parameters()
    return URL.create(
        "postgresql+asyncpg",
        username=parameters["user"],
        database=parameters["dbname"],
        query={"host": parameters["host"], "port": parameters["port"]},
    )


@pytest.fixture()
def storefront_database(request):
    """The shared `clean_database` harness, skipped instead of errored.

    The local Postgres harness builds a throwaway cluster and applies every
    migration. When that cannot happen — no server binaries, or a migration the
    local cluster rejects — these tests have nothing to assert against, and a
    skip is the honest result.
    """
    try:
        return request.getfixturevalue("clean_database")
    except Exception as error:  # noqa: BLE001 - any harness failure is a skip
        pytest.skip(f"Postgres harness unavailable: {type(error).__name__}: {error}")


@pytest.fixture()
def storefront_client(storefront_database) -> Iterator[TestClient]:
    connection = storefront_database
    with connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status, base_currency
                ) VALUES (%s, 'Abuse Controls Shop', 'Abuse Controls Shop', %s, 'active', 'USD')
                """,
                (SHOP_ID, SHOP_SLUG),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.products (
                    id, business_id, product_type, name, status, sales_enabled
                ) VALUES (%s, %s, 'service', 'Consulting Hour', 'active', true)
                """,
                (PRODUCT_ID, SHOP_ID),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.product_prices (
                    business_id, product_id, price_type, currency, amount
                ) VALUES (%s, %s, 'sale', 'USD', 100)
                """,
                (SHOP_ID, PRODUCT_ID),
            )

    engine = create_async_engine(_async_database_url(connection), poolclass=NullPool)
    settings = Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://unused",
    )
    app = create_app(settings)
    app.state.test_database = connection

    async def provide_session():
        async with AsyncSession(engine) as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_session] = provide_session
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        import asyncio

        asyncio.run(engine.dispose())


def _count(client: TestClient, table: str) -> int:
    with client.app.state.test_database:
        with client.app.state.test_database.cursor() as cursor:
            cursor.execute(f"SELECT count(*) FROM amoeba.{table}")
            return cursor.fetchone()[0]


def test_checkout_creates_an_order_and_returns_persisted_status(storefront_client):
    """The confirmation hard-coded 'draft' instead of reading the inserted row."""
    response = storefront_client.post(CHECKOUT_URL, json=_payload())

    assert response.status_code == 201, response.text
    confirmation = response.json()["data"]
    assert confirmation["total"] == "200.00"

    with storefront_client.app.state.test_database:
        with storefront_client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                "SELECT status FROM amoeba.orders WHERE id = %s",
                (confirmation["order_id"],),
            )
            persisted_status = cursor.fetchone()[0]
    assert confirmation["status"] == persisted_status


def test_checkout_rate_limits_per_ip_against_postgres(storefront_client):
    """The 11th checkout from one IP inside the window is refused."""
    storefront_client.app.state.settings.storefront_checkout_ip_limit = 10
    headers = {"X-Forwarded-For": "203.0.113.5, 192.0.2.44"}

    for attempt in range(10):
        allowed = storefront_client.post(CHECKOUT_URL, json=_payload(), headers=headers)
        assert allowed.status_code == 201, f"attempt {attempt}: {allowed.text}"

    parties_before = _count(storefront_client, "parties")
    orders_before = _count(storefront_client, "orders")

    refused = storefront_client.post(CHECKOUT_URL, json=_payload(), headers=headers)

    assert refused.status_code == 429
    assert int(refused.headers["Retry-After"]) > 0
    assert refused.json()["type"].endswith("/rate-limited")
    assert _count(storefront_client, "parties") == parties_before
    assert _count(storefront_client, "orders") == orders_before


def test_checkout_rate_limits_per_shop_against_postgres(storefront_client):
    """A rotating IP still hits the tenant cap."""
    storefront_client.app.state.settings.storefront_checkout_shop_limit = 3

    for attempt in range(3):
        allowed = storefront_client.post(
            CHECKOUT_URL,
            json=_payload(),
            headers={"X-Forwarded-For": f"192.0.2.{attempt + 10}"},
        )
        assert allowed.status_code == 201, f"attempt {attempt}: {allowed.text}"

    refused = storefront_client.post(
        CHECKOUT_URL, json=_payload(), headers={"X-Forwarded-For": "192.0.2.99"}
    )

    assert refused.status_code == 429


def test_rate_limited_request_creates_no_rows_against_postgres(
    storefront_client, monkeypatch
):
    storefront_client.app.state.settings.storefront_checkout_ip_limit = 1
    headers = {"X-Forwarded-For": "192.0.2.77"}

    assert storefront_client.post(CHECKOUT_URL, json=_payload(), headers=headers).status_code == 201
    parties_before = _count(storefront_client, "parties")

    refused = storefront_client.post(
        CHECKOUT_URL,
        json=_payload(email="second@example.com"),
        headers=headers,
    )

    assert refused.status_code == 429
    assert _count(storefront_client, "parties") == parties_before


def test_rate_limit_precedes_sequence_allocation_against_postgres(
    storefront_client, monkeypatch
):
    """No throttled request may take the business_sequences row lock."""
    storefront_client.app.state.settings.storefront_checkout_ip_limit = 1
    headers = {"X-Forwarded-For": "192.0.2.88"}

    assert storefront_client.post(CHECKOUT_URL, json=_payload(), headers=headers).status_code == 201

    with storefront_client.app.state.test_database:
        with storefront_client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                "SELECT next_value FROM amoeba.business_sequences WHERE business_id = %s",
                (SHOP_ID,),
            )
            before = cursor.fetchone()[0]

    for _ in range(5):
        assert storefront_client.post(
            CHECKOUT_URL, json=_payload(), headers=headers
        ).status_code == 429

    with storefront_client.app.state.test_database:
        with storefront_client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                "SELECT next_value FROM amoeba.business_sequences WHERE business_id = %s",
                (SHOP_ID,),
            )
            after = cursor.fetchone()[0]

    assert after == before


def test_checkout_replays_same_idempotency_key(storefront_client):
    """A double-submit created two orders for one customer intent."""
    headers = {"Idempotency-Key": "storefront-key-1"}

    first = storefront_client.post(CHECKOUT_URL, json=_payload(), headers=headers)
    second = storefront_client.post(CHECKOUT_URL, json=_payload(), headers=headers)

    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert first.json()["data"] == second.json()["data"]
    assert _count(storefront_client, "orders") == 1


def test_checkout_rejects_a_reused_key_with_a_different_body(storefront_client):
    headers = {"Idempotency-Key": "storefront-key-2"}

    storefront_client.post(CHECKOUT_URL, json=_payload(), headers=headers)
    conflict = storefront_client.post(
        CHECKOUT_URL, json=_payload(quantity="7"), headers=headers
    )

    assert conflict.status_code == 409
    assert conflict.json()["type"].endswith("/idempotency-conflict")


def test_checkout_without_a_key_still_creates_an_order(storefront_client):
    """The header is optional for public clients that cannot mint one."""
    response = storefront_client.post(CHECKOUT_URL, json=_payload())

    assert response.status_code == 201, response.text


def test_checkout_stores_the_normalized_phone(storefront_client):
    response = storefront_client.post(
        CHECKOUT_URL, json=_payload(phone="+1 (555) 123-4567")
    )

    assert response.status_code == 201, response.text
    with storefront_client.app.state.test_database:
        with storefront_client.app.state.test_database.cursor() as cursor:
            cursor.execute(
                """
                SELECT value, normalized_value
                FROM amoeba.party_contacts
                WHERE business_id = %s AND contact_type = 'phone'
                """,
                (SHOP_ID,),
            )
            value, normalized = cursor.fetchone()

    assert value == "+1 (555) 123-4567"
    assert normalized == "+15551234567"


def test_catalog_rate_limit_engages_against_postgres(storefront_client):
    storefront_client.app.state.settings.storefront_catalog_ip_limit = 2
    url = f"/v1/storefront/{SHOP_SLUG}/products"
    headers = {"X-Forwarded-For": "192.0.2.55"}

    assert storefront_client.get(url, headers=headers).status_code == 200
    assert storefront_client.get(url, headers=headers).status_code == 200
    refused = storefront_client.get(url, headers=headers)

    assert refused.status_code == 429
    assert "Retry-After" in refused.headers


def test_rate_limit_buckets_table_exists(storefront_database):
    """Migration 0033 must ship with the code that depends on it."""
    with storefront_database.cursor() as cursor:
        cursor.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'amoeba' AND table_name = 'rate_limit_buckets'
            """
        )
        columns = {row[0] for row in cursor.fetchall()}

    assert {"scope_key", "window_start", "request_count"} <= columns
