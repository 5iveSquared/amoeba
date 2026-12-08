import pkgutil
from importlib import import_module


def test_live_health_has_request_id(test_client):
    response = test_client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["x-request-id"].startswith("req_")


def test_valid_request_id_is_propagated(test_client):
    request_id = "req_01K1AMOEBATEST000000000000"

    response = test_client.get("/version", headers={"X-Request-ID": request_id})

    assert response.status_code == 200
    assert response.headers["x-request-id"] == request_id
    assert response.json() == {
        "service": "amoeba-api",
        "release": "test-release",
        "commit_sha": "test-sha",
    }


def test_invalid_request_id_is_replaced(test_client):
    response = test_client.get(
        "/health/live",
        headers={"X-Request-ID": "bad value with spaces"},
    )

    assert response.status_code == 200
    assert response.headers["x-request-id"].startswith("req_")
    assert response.headers["x-request-id"] != "bad value with spaces"


# Every path the API publishes. This is the contract that catches undocumented
# surface area: adding a route without adding it here is a failing test, and the
# list is the source for the PRD API Surface table.
PUBLISHED_PATHS = {
    "/health/live",
    "/health/ready",
    "/version",
    "/v1/me",
    "/v1/me/businesses",
    "/v1/workspace/home",
    "/v1/workspace/briefing",
    "/v1/me/nav-preferences",
    "/v1/workspace/invoices",
    "/v1/workspace/orders",
    "/v1/workspace/customers",
    "/v1/workspace/vendors",
    "/v1/workspace/products",
    "/v1/businesses",
    "/v1/businesses/{business_id}",
    "/v1/businesses/{business_id}/customers",
    "/v1/businesses/{business_id}/customers/{party_id}",
    "/v1/businesses/{business_id}/customers/{party_id}/archive",
    "/v1/businesses/{business_id}/vendors",
    "/v1/businesses/{business_id}/vendors/{party_id}",
    "/v1/businesses/{business_id}/vendors/{party_id}/archive",
    "/v1/businesses/{business_id}/orders",
    "/v1/businesses/{business_id}/orders/{order_id}",
    "/v1/businesses/{business_id}/orders/{order_id}/archive",
    "/v1/businesses/{business_id}/orders/{order_id}/attachments",
    "/v1/businesses/{business_id}/orders/{order_id}/attachments/{link_id}",
    "/v1/businesses/{business_id}/orders/{order_id}/submit-quote",
    "/v1/businesses/{business_id}/orders/{order_id}/send",
    "/v1/businesses/{business_id}/orders/{order_id}/confirm",
    "/v1/businesses/{business_id}/orders/{order_id}/cancel",
    "/v1/businesses/{business_id}/invoices",
    "/v1/businesses/{business_id}/invoices/{invoice_id}",
    "/v1/businesses/{business_id}/invoices/{invoice_id}/post",
    "/v1/businesses/{business_id}/invoices/{invoice_id}/send",
    "/v1/businesses/{business_id}/invoices/{invoice_id}/record-payment",
    "/v1/businesses/{business_id}/invoices/{invoice_id}/void",
    "/v1/businesses/{business_id}/vendor-bills",
    "/v1/businesses/{business_id}/vendor-bills/{bill_id}",
    "/v1/businesses/{business_id}/vendor-bills/{bill_id}/post",
    "/v1/businesses/{business_id}/vendor-bills/{bill_id}/pay",
    "/v1/businesses/{business_id}/vendor-bills/{bill_id}/reset-to-draft",
    "/v1/businesses/{business_id}/vendor-bills/{bill_id}/void",
    "/v1/businesses/{business_id}/vendor-bills/{bill_id}/reverse-payment",
    "/v1/businesses/{business_id}/products",
    "/v1/businesses/{business_id}/products/{product_id}",
    "/v1/businesses/{business_id}/products/{product_id}/archive",
    "/v1/businesses/{business_id}/products/{product_id}/images",
    "/v1/businesses/{business_id}/products/{product_id}/images/{link_id}",
    "/v1/businesses/{business_id}/collections",
    "/v1/businesses/{business_id}/uploads",
    "/v1/businesses/{business_id}/files/{file_object_id}",
    "/v1/businesses/{business_id}/accounting/chart-of-accounts",
    "/v1/businesses/{business_id}/accounting/journal-entries",
    "/v1/businesses/{business_id}/accounting/journal-entries/{entry_id}",
    "/v1/businesses/{business_id}/accounting/general-ledger",
    "/v1/businesses/{business_id}/accounting/reconciliation-status",
    "/v1/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/candidate-book-lines",
    "/v1/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/propose-matches",
    "/v1/businesses/{business_id}/accounting/bank-accounts",
    "/v1/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/archive",
    "/v1/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/statement-import",
    "/v1/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/statement-extract",
    "/v1/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/transactions",
    "/v1/businesses/{business_id}/accounting/bank-accounts/{bank_account_id}/reconciliations",
    "/v1/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}",
    "/v1/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/auto-match",
    "/v1/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/match",
    "/v1/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/unmatch",
    "/v1/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/close",
    "/v1/businesses/{business_id}/accounting/journal-entries/{entry_id}/reverse",
    "/v1/businesses/{business_id}/accounting/ledger-accounts",
    "/v1/businesses/{business_id}/accounting/ledger-accounts/{account_id}",
    "/v1/businesses/{business_id}/accounting/bank-transactions/{transaction_id}/categorize",
    "/v1/businesses/{business_id}/accounting/reconciliations/{reconciliation_id}/reopen",
    "/v1/businesses/{business_id}/accounting/bank-transactions/{bank_transaction_id}/exclude",
    "/v1/businesses/{business_id}/accounting/bank-transactions/{bank_transaction_id}/restore",
    "/v1/businesses/{business_id}/accounting/review-items",
    "/v1/businesses/{business_id}/accounting/agent/run",
    "/v1/businesses/{business_id}/accounting/proposals",
    "/v1/businesses/{business_id}/accounting/proposals/{proposal_id}/approve",
    "/v1/businesses/{business_id}/accounting/proposals/{proposal_id}/reject",
    "/v1/businesses/{business_id}/accounting/rules",
    "/v1/businesses/{business_id}/accounting/rules/candidates",
    "/v1/businesses/{business_id}/accounting/rules/{rule_id}/revoke",
    "/v1/businesses/{business_id}/tax-codes",
    "/v1/businesses/{business_id}/tax-periods",
    "/v1/businesses/{business_id}/tax-periods/{period_id}/lock",
    "/v1/businesses/{business_id}/tax-periods/{period_id}/unlock",
    "/v1/businesses/{business_id}/tax-prep",
    "/v1/businesses/{business_id}/tax-prep/transactions",
    "/v1/businesses/{business_id}/tax-prep/export.csv",
    "/v1/businesses/{business_id}/accounting/trial-balance",
    "/v1/businesses/{business_id}/accounting/profit-loss",
    "/v1/businesses/{business_id}/connectors/gmail",
    "/v1/connectors/gmail/scheduler",
    "/v1/businesses/{business_id}/connectors/stripe",
    "/v1/setup",
    "/v1/setup/{key}",
    "/v1/scheduled-jobs/{job_key}",
    "/v1/scheduled-jobs/{job_key}/run",
    "/v1/businesses/{business_id}/roles",
    "/v1/businesses/{business_id}/members",
    "/v1/businesses/{business_id}/search",
    "/v1/businesses/{business_id}/ask",
    "/v1/businesses/{business_id}/ask/conversations/{conversation_id}",
    "/v1/businesses/{business_id}/agents",
    "/v1/businesses/{business_id}/agents/{agent_key}",
    "/v1/businesses/{business_id}/agents/{agent_key}/grants",
    "/v1/businesses/{business_id}/agents/{agent_key}/runs",
    "/v1/businesses/{business_id}/agent-runs/{run_id}",
    "/v1/businesses/{business_id}/agent-tasks",
    "/v1/businesses/{business_id}/agent-tasks/{task_id}/cancel",
    "/v1/businesses/{business_id}/ai-budget",
    "/v1/businesses/{business_id}/approvals",
    "/v1/businesses/{business_id}/approvals/{kind}/{item_id}",
    "/v1/businesses/{business_id}/approvals/{kind}/{item_id}/decision",
    "/v1/businesses/{business_id}/automations",
    "/v1/businesses/{business_id}/audit-events",
    "/v1/businesses/{business_id}/audit-events/export.csv",
    "/v1/businesses/{business_id}/members/{membership_id}/role",
    "/v1/businesses/{business_id}/members/{membership_id}/status",
    "/v1/businesses/{business_id}/roles/{role_id}/permissions",
    "/v1/businesses/{business_id}/connectors/gmail/auth-url",
    "/v1/businesses/{business_id}/connectors/gmail/scan",
    "/v1/businesses/{business_id}/connectors/gmail/inbox",
    "/v1/businesses/{business_id}/connectors/gmail/inbox/{item_id}/approve",
    "/v1/businesses/{business_id}/connectors/gmail/inbox/{item_id}/dismiss",
    "/v1/businesses/{business_id}/connectors/gmail/trusted-senders",
    "/v1/businesses/{business_id}/connectors/gmail/trusted-senders/{trust_id}",
    "/v1/storefront/{shop_slug}",
    "/v1/storefront/{shop_slug}/products",
    "/v1/storefront/{shop_slug}/products/{product_id}",
    "/v1/storefront/{shop_slug}/checkout",
}

# Routes served but deliberately kept out of the schema: OAuth callbacks and
# machine-to-machine endpoints. They are still API surface, so they are pinned
# here rather than left invisible.
UNPUBLISHED_PATHS = {
    "/v1/connectors/gmail/oauth/callback",
    "/v1/connectors/gmail/webhook",
    "/v1/connectors/gmail/send-reminders",
    "/v1/connectors/gmail/renew-watches",
    "/v1/connectors/gmail/scan-all",
    "/v1/scheduler/agent-tasks/run",
    "/v1/public/images/{file_object_id}",
}


def test_openapi_contains_only_implemented_routes(test_client):
    response = test_client.get("/openapi.json")

    assert response.status_code == 200
    published = set(response.json()["paths"])
    # Non-vacuity guard: an empty/near-empty document would make the equality
    # below trivially informative only if PUBLISHED_PATHS were also empty.
    assert len(published) > 50
    assert published == PUBLISHED_PATHS


def _endpoint_routers():
    """Every `router` exported by an endpoint module.

    Read from the modules rather than `app.routes` because FastAPI keeps
    included routers unflattened behind a private wrapper.
    """
    package = import_module("amoeba_api.api.v1.endpoints")
    for info in pkgutil.iter_modules(package.__path__):
        module = import_module(f"{package.__name__}.{info.name}")
        router = getattr(module, "router", None)
        if router is not None:
            yield router


def test_route_enumeration_is_not_vacuous():
    """Guard the guard.

    FastAPI 0.141 does not flatten `include_router` into `app.routes` — it keeps
    a private `_IncludedRouter` wrapper, so a loop over `app.routes` sees 8
    entries instead of the ~77 real ones and any contract built on it passes
    while checking nothing. `_endpoint_routers()` reads the endpoint modules
    directly to avoid that; this test fails if it ever stops seeing routes.
    """
    routes = [route for router in _endpoint_routers() for route in router.routes]

    assert len(routes) > 50


def test_unpublished_routes_are_pinned():
    """Nothing may be added with include_in_schema=False unnoticed."""
    routes = [route for router in _endpoint_routers() for route in router.routes]
    assert len(routes) > 50  # see test_route_enumeration_is_not_vacuous

    hidden = {
        f"/v1{route.path}"
        for route in routes
        if getattr(route, "include_in_schema", True) is False
    }

    assert hidden == UNPUBLISHED_PATHS


def test_openapi_documents_common_errors_as_problem_details(test_client):
    document = test_client.get("/openapi.json").json()

    for path, methods in document["paths"].items():
        for method, operation in methods.items():
            error_response = operation["responses"]["500"]
            assert set(error_response["content"]) == {"application/problem+json"}, (
                path,
                method,
            )
            assert error_response["content"]["application/problem+json"]["schema"] == {
                "$ref": "#/components/schemas/ProblemDetail"
            }

    ready_responses = document["paths"]["/health/ready"]["get"]["responses"]
    assert ready_responses["503"]["content"][
        "application/problem+json"
    ]["schema"] == {"$ref": "#/components/schemas/ProblemDetail"}
