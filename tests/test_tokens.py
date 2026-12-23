"""Which tokens the MCP endpoint accepts."""

import time
from typing import Any

import httpx2
import jwt
import pytest

from countersign.config import Settings
from demo_idp.provider import SigningKey
from tests.conftest import Stack

DISCOVER = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "server/discover",
    "params": {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    },
}
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2026-07-28",
    "Mcp-Method": "server/discover",
}


def claims(stack: Stack, **changes: Any) -> dict[str, Any]:
    now = int(time.time())
    good = {
        "iss": stack.idp,
        "aud": stack.mcp,
        "sub": "dana",
        "client_id": "c",
        "tenant_id": "northwind",
        "role": "analyst",
        "scope": "payops:read payops:write",
        "iat": now,
        "exp": now + 60,
    }
    return {k: v for k, v in (good | changes).items() if v is not None}


def sign(stack: Stack, body: dict[str, Any], key: SigningKey | None = None) -> str:
    key = key or stack.key
    return jwt.encode(body, key.private, "ES256", headers={"kid": stack.key.kid})


def call(stack: Stack, token: str | None, **headers: str) -> httpx2.Response:
    auth = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx2.post(stack.mcp, json=DISCOVER, headers=HEADERS | auth | headers)


def test_good_token_is_accepted(stack: Stack) -> None:
    response = call(stack, sign(stack, claims(stack)))
    assert response.status_code == 200, response.text
    assert "2026-07-28" in response.json()["result"]["supportedVersions"]


@pytest.mark.parametrize(
    "changes",
    [
        {"exp": 1},
        {"exp": None},
        {"iss": "https://evil.example.com"},
        {"aud": "https://other.example.com/mcp"},
        {"aud": None},
        {"tenant_id": None},
        {"tenant_id": ""},
        {"role": "admin"},
        {"role": None},
        {"sub": None},
    ],
)
def test_bad_claims_are_refused(stack: Stack, changes: dict[str, Any]) -> None:
    assert call(stack, sign(stack, claims(stack, **changes))).status_code == 401


def test_browser_sign_in_token_does_not_work_here(stack: Stack) -> None:
    token = sign(stack, claims(stack, aud=stack.settings.approvals_audience))
    assert call(stack, token).status_code == 401


def test_other_signatures_are_refused(stack: Stack) -> None:
    body = claims(stack)
    kid = {"kid": stack.key.kid}
    assert call(stack, sign(stack, body, SigningKey())).status_code == 401
    assert call(stack, jwt.encode(body, None, "none", headers=kid)).status_code == 401  # type: ignore[arg-type]
    public = stack.key.jwks["keys"][0]["x"].ljust(43, "x")
    assert call(stack, jwt.encode(body, public, "HS256", headers=kid)).status_code == 401
    assert call(stack, "not-a-token").status_code == 401


def test_missing_scope_is_403(stack: Stack) -> None:
    assert call(stack, sign(stack, claims(stack, scope="other"))).status_code == 403


def test_no_token_points_to_the_sign_in_service(stack: Stack) -> None:
    response = call(stack, None)
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    url = challenge.split('resource_metadata="')[1].split('"')[0]
    metadata = httpx2.get(url).json()
    assert metadata["resource"] == stack.mcp
    assert metadata["authorization_servers"] == [stack.idp]


def test_foreign_host_and_origin_are_refused(stack: Stack) -> None:
    token = sign(stack, claims(stack))
    assert call(stack, token, Host="evil.example.com").status_code == 421
    assert call(stack, token, Origin="https://evil.example.com").status_code == 403


def test_unsafe_settings_are_refused() -> None:
    with pytest.raises(ValueError, match="https"):
        Settings(base_url="http://example.com")
    with pytest.raises(ValueError, match="32"):
        Settings(secret="short")


def test_deployed_server_needs_a_real_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COUNTERSIGN_BASE_URL", "https://pay.example.com")
    monkeypatch.setenv("COUNTERSIGN_ISSUER", "https://id.example.com")
    monkeypatch.delenv("COUNTERSIGN_SECRET", raising=False)
    with pytest.raises(ValueError, match="COUNTERSIGN_SECRET"):
        Settings.from_env()
