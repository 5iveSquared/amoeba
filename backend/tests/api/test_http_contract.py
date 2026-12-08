import pytest


PROTECTED_MOUNTED_ROUTES = (
    "/v1/me",
    "/v1/me/businesses",
    "/v1/workspace/home?business_id=all",
    "/v1/workspace/briefing?business_id=all",
    "/v1/workspace/invoices?business_id=all",
    "/v1/workspace/customers?business_id=all",
    "/v1/workspace/vendors?business_id=all",
    "/v1/businesses",
    "/v1/businesses/10000000-0000-0000-0000-000000000001",
    "/v1/businesses/10000000-0000-0000-0000-000000000001/customers",
    "/v1/businesses/10000000-0000-0000-0000-000000000001/vendors",
    "/v1/businesses/10000000-0000-0000-0000-000000000001/connectors/gmail",
    "/v1/businesses/10000000-0000-0000-0000-000000000001/connectors/gmail/auth-url",
    "/v1/businesses/10000000-0000-0000-0000-000000000001/connectors/gmail/inbox",
    "/v1/businesses/10000000-0000-0000-0000-000000000001/connectors/gmail/trusted-senders",
)


@pytest.mark.parametrize("path", PROTECTED_MOUNTED_ROUTES)
def test_every_protected_mounted_route_returns_the_problem_contract_without_bearer(
    test_client, path
):
    response = test_client.get(path)

    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {
        "type": "https://api.amoeba.app/problems/invalid-access-token",
        "title": "Authentication required",
        "status": 401,
        "detail": "A bearer access token is required.",
        "request_id": response.headers["x-request-id"],
    }


def test_cors_preflight_allows_the_frontend_auth_and_correlation_headers(test_client):
    response = test_client.options(
        "/v1/me",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization,x-request-id",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert response.headers["access-control-allow-credentials"] == "true"
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers
    assert "x-request-id" in allowed_headers


def test_cors_preflight_does_not_authorize_an_unknown_origin(test_client):
    response = test_client.options(
        "/v1/me",
        headers={
            "Origin": "https://untrusted.example",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_party_routes_declare_and_return_problem_details(test_client):
    document = test_client.get("/openapi.json").json()
    customer_detail = document["paths"][
        "/v1/businesses/{business_id}/customers/{party_id}"
    ]
    customer_patch = customer_detail["patch"]

    assert customer_detail["get"]["responses"]["404"]["content"] == {
        "application/problem+json": {
            "schema": {"$ref": "#/components/schemas/ProblemDetail"}
        }
    }
    assert customer_patch["responses"]["409"]["content"] == {
        "application/problem+json": {
            "schema": {"$ref": "#/components/schemas/ProblemDetail"}
        }
    }
    workspace_customers = document["paths"]["/v1/workspace/customers"]["get"]
    assert workspace_customers["responses"]["404"]["content"] == {
        "application/problem+json": {
            "schema": {"$ref": "#/components/schemas/ProblemDetail"}
        }
    }

    response = test_client.get(
        "/v1/businesses/10000000-0000-0000-0000-000000000001/customers/"
        "20000000-0000-0000-0000-000000000002",
        headers={"Authorization": "Bearer test-token"},
    )
    assert response.status_code in (401, 403, 404)
    assert response.headers["content-type"].startswith("application/problem+json")


def test_order_mutations_declare_problem_details(test_client):
    document = test_client.get("/openapi.json").json()
    order_path = document["paths"]["/v1/businesses/{business_id}/orders/{order_id}"]

    assert order_path["get"]["responses"]["404"]["content"] == {
        "application/problem+json": {
            "schema": {"$ref": "#/components/schemas/ProblemDetail"}
        }
    }
    assert order_path["patch"]["responses"]["409"]["content"] == {
        "application/problem+json": {
            "schema": {"$ref": "#/components/schemas/ProblemDetail"}
        }
    }
