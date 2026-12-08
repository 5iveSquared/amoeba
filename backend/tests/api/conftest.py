import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from amoeba_api.core.config import Environment, Settings, get_settings
from amoeba_api.main import create_app


@pytest.fixture(autouse=True)
def hermetic_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep `Settings` from reading the developer's machine.

    `Settings.model_config` pins `env_file=".env"`, so constructing settings in
    a test would otherwise pick up `backend/.env` (and any exported
    `AMOEBA_*`/`ANTHROPIC_*` variable) and make assertions depend on whoever is
    running them. Tests that need a variable set it themselves with
    `monkeypatch.setenv`.
    """
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in list(os.environ):
        if name.startswith(("AMOEBA_", "ANTHROPIC_")):
            monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture()
def test_settings() -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://postgres:postgres@localhost/amoeba",
        supabase_url="https://exampleprojectref.supabase.co",
        supabase_jwt_audience="authenticated",
        gcs_bucket="amoeba-test-private",
        cors_origins=["http://localhost:3000"],
        release="test-release",
        commit_sha="test-sha",
        openapi_enabled=True,
    )


@pytest.fixture()
def app(test_settings: Settings):
    return create_app(test_settings)


@pytest.fixture()
def test_client(app) -> Iterator[TestClient]:
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client
