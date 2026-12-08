import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from amoeba_api.core.config import Environment, Settings


# Production refuses to boot without a scheduler token of at least 32
# characters, so every production `Settings(...)` below supplies one — otherwise
# these tests would pass for that reason rather than the one they are about.
PRODUCTION_SCHEDULER_TOKEN = "s" * 32
PRODUCTION_TOKEN_ENCRYPTION_KEY = "k" * 32


def test_env_example_documents_uat_business_id():
    project_root = Path(__file__).resolve().parents[3]
    assert "AMOEBA_UAT_BUSINESS_ID=" in (
        project_root / "backend/.env.example"
    ).read_text()


def test_readme_uses_the_port_npm_run_backend_uses():
    """The README and `npm run backend` must not drift apart on the port."""
    project_root = Path(__file__).resolve().parents[3]
    runbook = (project_root / "README.md").read_text()
    scripts = json.loads((project_root / "package.json").read_text())["scripts"]

    port_match = re.search(r"--port (\d+)", scripts["backend"])
    assert port_match is not None
    port = port_match.group(1)

    assert f"--port {port} --reload" in runbook
    assert f"http://127.0.0.1:{port}" in runbook


def test_test_settings_accept_dependency_injection():
    settings = Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://user:secret@db/amoeba",
        supabase_url="https://exampleprojectref.supabase.co",
        supabase_jwt_audience="authenticated",
        gcs_bucket="amoeba-test-private",
        cors_origins=["http://localhost:3000"],
    )

    assert settings.environment is Environment.TEST


def test_settings_loads_environment_from_documented_variable(monkeypatch):
    monkeypatch.setenv("AMOEBA_ENV", "staging")

    settings = Settings()

    assert settings.environment is Environment.STAGING


def test_openapi_defaults_enabled_outside_production():
    assert Settings(environment=Environment.LOCAL).openapi_enabled is True
    assert Settings(environment=Environment.TEST).openapi_enabled is True


def test_openapi_defaults_disabled_in_production():
    settings = Settings(
        environment=Environment.PRODUCTION,
        database_url="postgresql+asyncpg://user:secret@db/amoeba",
        supabase_url="https://exampleprojectref.supabase.co",
        supabase_jwt_audience="authenticated",
        gcs_bucket="amoeba-private",
        google_scheduler_token=PRODUCTION_SCHEDULER_TOKEN,
        token_encryption_key=PRODUCTION_TOKEN_ENCRYPTION_KEY,
    )

    assert settings.openapi_enabled is False


def test_production_ignores_an_explicit_openapi_override(monkeypatch):
    """Production never publishes the schema, env var or not.

    This previously asserted the opposite: that AMOEBA_OPENAPI_ENABLED=true
    re-enabled OpenAPI in production. That made a documented security property
    defeatable by one environment variable, so the guard now wins.
    """
    monkeypatch.setenv("AMOEBA_OPENAPI_ENABLED", "true")

    settings = Settings(
        environment=Environment.PRODUCTION,
        database_url="postgresql+asyncpg://user:secret@db/amoeba",
        supabase_url="https://exampleprojectref.supabase.co",
        supabase_jwt_audience="authenticated",
        gcs_bucket="amoeba-private",
        google_scheduler_token=PRODUCTION_SCHEDULER_TOKEN,
        token_encryption_key=PRODUCTION_TOKEN_ENCRYPTION_KEY,
    )

    assert settings.openapi_enabled is False


def test_production_ignores_an_explicit_openapi_keyword_override():
    settings = Settings(
        environment=Environment.PRODUCTION,
        database_url="postgresql+asyncpg://user:secret@db/amoeba",
        supabase_url="https://exampleprojectref.supabase.co",
        supabase_jwt_audience="authenticated",
        gcs_bucket="amoeba-private",
        google_scheduler_token=PRODUCTION_SCHEDULER_TOKEN,
        token_encryption_key=PRODUCTION_TOKEN_ENCRYPTION_KEY,
        openapi_enabled=True,
    )

    assert settings.openapi_enabled is False


def test_settings_do_not_read_the_developer_dotenv():
    """The hermetic-settings fixture keeps backend/.env out of the tests."""
    assert Settings.model_config["env_file"] is None
    assert Settings(environment=Environment.LOCAL).database_url.get_secret_value() == ""


def test_production_requires_a_scheduler_token():
    """An unset token makes `_scheduler_auth` accept the literal "Bearer "."""
    with pytest.raises(ValidationError, match="google_scheduler_token"):
        Settings(
            environment=Environment.PRODUCTION,
            database_url="postgresql+asyncpg://user:secret@db/amoeba",
            supabase_url="https://exampleprojectref.supabase.co",
            supabase_jwt_audience="authenticated",
            gcs_bucket="amoeba-private",
        )


def test_production_rejects_a_short_scheduler_token():
    with pytest.raises(ValidationError, match="at least 32 characters"):
        Settings(
            environment=Environment.PRODUCTION,
            database_url="postgresql+asyncpg://user:secret@db/amoeba",
            supabase_url="https://exampleprojectref.supabase.co",
            supabase_jwt_audience="authenticated",
            gcs_bucket="amoeba-private",
            google_scheduler_token="too-short",
            token_encryption_key=PRODUCTION_TOKEN_ENCRYPTION_KEY,
        )


def test_production_rejects_wildcard_cors():
    with pytest.raises(ValidationError):
        Settings(
            environment=Environment.PRODUCTION,
            database_url="postgresql+asyncpg://user:secret@db/amoeba",
            supabase_url="https://exampleprojectref.supabase.co",
            supabase_jwt_audience="authenticated",
            gcs_bucket="amoeba-private",
            google_scheduler_token=PRODUCTION_SCHEDULER_TOKEN,
            cors_origins=["*"],
        )


@pytest.mark.parametrize(
    "supabase_url",
    [
        "http://exampleprojectref.supabase.co",
        "not-a-url",
        "https:///missing-host",
        "https://not a host",
    ],
)
def test_production_requires_https_supabase_url_with_hostname(supabase_url):
    with pytest.raises(ValidationError):
        Settings(
            environment=Environment.PRODUCTION,
            database_url="postgresql+asyncpg://user:secret@db/amoeba",
            supabase_url=supabase_url,
            supabase_jwt_audience="authenticated",
            gcs_bucket="amoeba-private",
            google_scheduler_token=PRODUCTION_SCHEDULER_TOKEN,
        )


def test_settings_repr_does_not_expose_database_secret():
    settings = Settings(
        environment=Environment.TEST,
        database_url="postgresql+asyncpg://user:very-secret@db/amoeba",
        supabase_url="https://exampleprojectref.supabase.co",
        supabase_jwt_audience="authenticated",
        gcs_bucket="amoeba-test-private",
        cors_origins=[],
    )

    assert "very-secret" not in repr(settings)


def test_gmail_settings_parse_from_env(monkeypatch):
    monkeypatch.setenv("AMOEBA_GOOGLE_CLIENT_ID", "client-id")
    monkeypatch.setenv("AMOEBA_GOOGLE_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("AMOEBA_GOOGLE_PUBSUB_TOPIC", "projects/proj/topics/t")
    monkeypatch.setenv("AMOEBA_GOOGLE_SCHEDULER_TOKEN", "sched-token")
    monkeypatch.setenv("AMOEBA_FRONTEND_URL", "http://localhost:3000")
    s = Settings()
    assert s.google_client_id == "client-id"
    assert s.google_client_secret.get_secret_value() == "client-secret"
    assert s.google_pubsub_topic == "projects/proj/topics/t"
    assert s.google_scheduler_token.get_secret_value() == "sched-token"
    assert s.frontend_url == "http://localhost:3000"
