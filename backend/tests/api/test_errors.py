import logging

import pytest
from fastapi import APIRouter

from amoeba_api.core.config import Environment, Settings
from amoeba_api.core.errors import ApplicationError
from amoeba_api.core.logging import (
    REDACTION,
    SecretRedactingFilter,
    secret_values,
)


def test_application_error_uses_problem_details(app, test_client):
    router = APIRouter()

    @router.get("/_test/conflict")
    async def conflict():
        raise ApplicationError(
            status_code=409,
            problem_type="conflict",
            title="Conflict",
            detail="The resource changed.",
        )

    app.include_router(router)

    response = test_client.get("/_test/conflict")

    assert response.status_code == 409
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json() == {
        "type": "https://api.amoeba.app/problems/conflict",
        "title": "Conflict",
        "status": 409,
        "detail": "The resource changed.",
        "request_id": response.headers["x-request-id"],
    }
    assert "traceback" not in response.text.lower()


def test_unhandled_error_hides_exception_detail(app, test_client):
    router = APIRouter()

    @router.get("/_test/unhandled")
    async def unhandled():
        raise RuntimeError("database-password-must-not-leak")

    app.include_router(router)

    response = test_client.get("/_test/unhandled")

    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["detail"] == "An unexpected error occurred."
    assert "database-password-must-not-leak" not in response.text


def test_unhandled_error_retains_request_id_and_cors_headers(app, test_client):
    router = APIRouter()

    @router.get("/_test/unhandled-with-origin")
    async def unhandled_with_origin():
        raise RuntimeError("private-provider-token")

    app.include_router(router)
    request_id = "req_01K1AMOEBACORS00000000000"

    response = test_client.get(
        "/_test/unhandled-with-origin",
        headers={
            "Origin": "http://localhost:3000",
            "X-Request-ID": request_id,
        },
    )

    assert response.status_code == 500
    assert response.headers["x-request-id"] == request_id
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert response.json()["request_id"] == request_id


def test_unhandled_error_log_is_correlated_and_sanitized(app, test_client, caplog):
    router = APIRouter()

    @router.get("/_test/unhandled-log")
    async def unhandled_log():
        raise RuntimeError("database-password-must-not-leak")

    app.include_router(router)
    request_id = "req_01K1AMOEBALOGS000000000000"

    with caplog.at_level(logging.ERROR, logger="amoeba_api"):
        response = test_client.get(
            "/_test/unhandled-log",
            headers={"X-Request-ID": request_id},
        )

    error_records = [
        record
        for record in caplog.records
        if record.name == "amoeba_api" and record.levelno == logging.ERROR
    ]
    assert response.status_code == 500
    assert len(error_records) == 1
    assert error_records[0].request_id == request_id
    assert error_records[0].exc_info is None
    assert "database-password-must-not-leak" not in error_records[0].getMessage()
    assert error_records[0].getMessage() == "Unhandled application error (RuntimeError)"


@pytest.fixture()
def leaky_settings() -> Settings:
    return Settings(
        environment=Environment.TEST,
        database_url=(
            "postgresql+asyncpg://amoeba:pg-secret-9f21@db.internal:5432/amoeba"
        ),
        supabase_url="https://exampleprojectref.supabase.co",
        supabase_jwt_audience="authenticated",
        gcs_bucket="amoeba-test-private",
        cors_origins=["http://localhost:3000"],
        google_client_secret="google-oauth-secret-4c8",
        google_scheduler_token="scheduler-token-77b",
        anthropic_api_key="sk-ant-not-a-real-key-000",
        openapi_enabled=True,
    )


def test_secret_values_cover_every_secret_field_and_the_dsn_password(leaky_settings):
    values = secret_values(leaky_settings)

    assert leaky_settings.database_url.get_secret_value() in values
    assert "pg-secret-9f21" in values
    assert "google-oauth-secret-4c8" in values
    assert "scheduler-token-77b" in values
    assert "sk-ant-not-a-real-key-000" in values


def test_unhandled_error_log_never_carries_secret_material(leaky_settings, caplog):
    """The 500 path must not put credentials into logs.

    A SQLAlchemy/asyncpg failure carries the whole DSN in its exception text, so
    this exercises both halves of the fix: the handler drops `exc_info`, and the
    redaction filter scrubs anything that still gets logged.
    """
    from amoeba_api.main import create_app

    app = create_app(leaky_settings)
    dsn = leaky_settings.database_url.get_secret_value()

    router = APIRouter()

    @router.get("/_test/db-failure")
    async def db_failure():
        raise RuntimeError(f"connection to {dsn} failed")

    app.include_router(router)

    from fastapi.testclient import TestClient

    with TestClient(app, raise_server_exceptions=False) as client:
        with caplog.at_level(logging.ERROR, logger="amoeba_api"):
            response = client.get("/_test/db-failure")

    assert response.status_code == 500
    for record in caplog.records:
        rendered = " ".join(
            part
            for part in (record.getMessage(), record.exc_text or "")
            if part
        )
        assert "pg-secret-9f21" not in rendered
        assert dsn not in rendered


def test_redacting_filter_scrubs_message_args_and_traceback(leaky_settings):
    redactor = SecretRedactingFilter(secret_values(leaky_settings))
    dsn = leaky_settings.database_url.get_secret_value()

    try:
        raise RuntimeError(f"could not connect to {dsn}")
    except RuntimeError:
        import sys

        record = logging.LogRecord(
            name="amoeba_api",
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="failed for %s using pg-secret-9f21",
            args=(dsn,),
            exc_info=sys.exc_info(),
        )

    assert redactor.filter(record) is True
    assert "pg-secret-9f21" not in record.getMessage()
    assert dsn not in record.getMessage()
    assert REDACTION in record.getMessage()
    assert "pg-secret-9f21" not in (record.exc_text or "")
