from collections.abc import AsyncIterator

from fastapi import FastAPI
from fastapi.testclient import TestClient

from amoeba_api.db.connection import Database
from amoeba_api.db.dependencies import get_database


class StubDatabase:
    def __init__(self, ready: bool) -> None:
        self.ready = ready

    async def check(self) -> bool:
        return self.ready


def client_with_database(app: FastAPI, database: StubDatabase) -> TestClient:
    async def override_database() -> AsyncIterator[Database]:
        yield database  # type: ignore[misc]

    app.dependency_overrides[get_database] = override_database
    return TestClient(app, raise_server_exceptions=False)


def test_ready_returns_200_when_database_is_available(app):
    with client_with_database(app, StubDatabase(True)) as client:
        response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_ready_returns_503_without_database_details(app):
    with client_with_database(app, StubDatabase(False)) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["detail"] == "A required dependency is unavailable."
    assert "postgres" not in response.text.lower()
    assert "secret" not in response.text.lower()
