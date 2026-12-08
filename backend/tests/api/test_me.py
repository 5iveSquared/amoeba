from uuid import UUID

from fastapi.testclient import TestClient

from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal


def test_me_rejects_missing_bearer_token(test_client):
    response = test_client.get("/v1/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_test_principal_override_returns_admitted_profile(app):
    principal = Principal(
        profile_id=UUID("00000000-0000-0000-0000-000000000001"),
        auth_user_id=UUID("00000000-0000-0000-0000-000000000002"),
        email="owner@example.com",
        display_name="Owner",
    )
    app.dependency_overrides[get_principal] = lambda: principal

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/v1/me")

    assert response.status_code == 200
    assert response.json() == {
        "data": {
            "id": "00000000-0000-0000-0000-000000000001",
            "email": "owner@example.com",
            "display_name": "Owner",
        }
    }
