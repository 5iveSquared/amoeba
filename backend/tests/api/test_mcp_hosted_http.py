"""`/mcp` on the API: off by default, and when on, what Claude's OAuth needs.

Claude finds the authorization server from a `401` whose `WWW-Authenticate`
header points at protected resource metadata, and that metadata's `resource`
must equal the URL the user typed, exactly. Those two facts are what make the
connector connectable, so they are pinned here over real HTTP.
"""

import pytest
from fastapi.testclient import TestClient
from mcp.server.auth.provider import AccessToken

from amoeba_api.core.errors import ApplicationError
from amoeba_api.main import create_app
from amoeba_api.mcp import hosted

PUBLIC_URL = "https://api.example.test/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def _enabled(test_settings, **overrides):
    values = {"mcp_hosted_enabled": True, "mcp_public_url": PUBLIC_URL, **overrides}
    return test_settings.model_copy(update=values)


def _client(settings) -> TestClient:
    return TestClient(create_app(settings), base_url="https://api.example.test")


def test_mcp_not_mounted_when_disabled(test_settings):
    with _client(test_settings) as client:
        assert client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS).status_code == 404
        assert client.get(METADATA_PATH).status_code == 404
        assert client.get("/health/live").status_code == 200


def test_mcp_unauthenticated_gets_401_with_metadata(test_settings):
    with _client(_enabled(test_settings)) as client:
        response = client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)

    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer")
    assert f'resource_metadata="https://api.example.test{METADATA_PATH}"' in challenge


def test_protected_resource_metadata(test_settings):
    with _client(_enabled(test_settings)) as client:
        response = client.get(METADATA_PATH)

    assert response.status_code == 200
    body = response.json()
    assert body["resource"] == PUBLIC_URL
    assert body["authorization_servers"] == ["https://exampleprojectref.supabase.co/auth/v1"]


def test_mcp_rejects_an_invalid_token(test_settings, monkeypatch):
    async def refuse(self, token):
        return None

    monkeypatch.setattr(hosted.SupabaseTokenVerifier, "verify_token", refuse)
    with _client(_enabled(test_settings)) as client:
        response = client.post(
            "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": "Bearer bad"}
        )

    assert response.status_code == 401


def test_mcp_with_valid_token_lists_tools(test_settings, monkeypatch):
    async def accept(self, token):
        return AccessToken(token=token, client_id="claude", scopes=[], subject="someone")

    async def unadmitted(database):
        raise ApplicationError(
            status_code=403, problem_type="amoeba-admission-required",
            title="Amoeba admission required", detail="Not admitted.",
        )

    monkeypatch.setattr(hosted.SupabaseTokenVerifier, "verify_token", accept)
    monkeypatch.setattr(hosted, "_signed_in", unadmitted)
    headers = {**MCP_HEADERS, "Authorization": "Bearer good"}
    with _client(_enabled(test_settings)) as client:
        initialized = client.post("/mcp", json=INITIALIZE, headers=headers)
        listed = client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=headers
        )

    assert initialized.status_code == 200
    assert initialized.json()["result"]["serverInfo"]["name"] == "amoeba"
    assert listed.status_code == 200
    assert [t["name"] for t in listed.json()["result"]["tools"]] == ["businesses_list"]


@pytest.mark.parametrize(
    "public_url", ["", "http://api.example.test/mcp", "https://api.example.test/other"]
)
def test_enabled_without_public_url_refuses_to_start(test_settings, public_url):
    with pytest.raises(ValueError, match="AMOEBA_MCP_PUBLIC_URL"):
        create_app(_enabled(test_settings, mcp_public_url=public_url))


def test_api_routes_unchanged_when_enabled(test_settings):
    with _client(_enabled(test_settings)) as client:
        response = client.get("/v1/me")

    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/problem+json")


def test_wrong_host_is_refused(test_settings, monkeypatch):
    """DNS rebinding protection: only the public URL's host is served."""

    async def accept(self, token):
        return AccessToken(token=token, client_id="claude", scopes=[], subject="someone")

    monkeypatch.setattr(hosted.SupabaseTokenVerifier, "verify_token", accept)
    client = TestClient(create_app(_enabled(test_settings)), base_url="https://evil.example")
    with client:
        response = client.post(
            "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": "Bearer good"}
        )

    assert response.status_code == 421
