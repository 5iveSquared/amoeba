"""Contract tests for the intentionally empty domain routers."""

from importlib import import_module

import pytest
from fastapi import APIRouter


# Domains that are still deliberate shells. `accounting`, `connectors`, `tax`
# and `automations` used to live here; all now serve real routes and are covered
# by the published surface contract in test_operational_routes.py instead.
DOMAIN_MODULES = (
    "websites",
    "documents",
    "audit",
)

IMPLEMENTED_DOMAIN_MODULES = (
    "accounting",
    "agents",
    "agent_tasks",
    "approvals",
    "automations",
    "connectors",
    "tax",
)


@pytest.mark.parametrize("domain", DOMAIN_MODULES)
def test_domain_module_exports_an_empty_router(domain: str) -> None:
    module = import_module(f"amoeba_api.api.v1.endpoints.{domain}")

    assert isinstance(module.router, APIRouter)
    assert module.router.routes == []


@pytest.mark.parametrize("domain", IMPLEMENTED_DOMAIN_MODULES)
def test_implemented_domain_module_exports_routes(domain: str) -> None:
    """The inverse guard: a domain that graduated must not silently regress."""
    module = import_module(f"amoeba_api.api.v1.endpoints.{domain}")

    assert isinstance(module.router, APIRouter)
    assert module.router.routes != []


def test_openapi_excludes_unimplemented_domain_routes() -> None:
    from amoeba_api.main import app

    paths = set(app.openapi()["paths"])

    assert "/v1/me" in paths
    assert "/v1/me/businesses" in paths
    assert "/v1/workspace/home" in paths
    assert "/v1/workspace/invoices" in paths
    assert "/v1/workspace/orders" in paths
    assert "/v1/businesses" in paths
    assert "/v1/businesses/{business_id}" in paths
    assert "/v1/businesses/{business_id}/customers" in paths
    assert "/v1/businesses/{business_id}/vendors" in paths
    assert "/v1/businesses/{business_id}/orders" in paths
    assert "/v1/businesses/{business_id}/products" in paths
    assert "/v1/businesses/{business_id}/collections" in paths
    assert "/v1/workspace/products" in paths
    for domain in DOMAIN_MODULES:
        prefix = f"/v1/{domain}"
        assert not any(
            path == prefix or path.startswith(f"{prefix}/") for path in paths
        )
