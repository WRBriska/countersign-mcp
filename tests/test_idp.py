"""The demo sign-in service."""

import base64
import hashlib
import socket
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx2
import pytest
from mcp.shared.auth import InvalidRedirectUriError
from pydantic import AnyUrl

from demo_idp.client_metadata import (
    BadClient,
    check_url,
    client_from_document,
    public_address,
)
from tests.conftest import CLIENT_DOCUMENT, CLIENT_URL, Stack, field_value

VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode()
REDIRECT = "http://127.0.0.1:4321/cimd/callback"


def authorize(stack: Stack, **changes: str) -> httpx2.Response:
    params = {
        "response_type": "code",
        "client_id": CLIENT_URL,
        "redirect_uri": REDIRECT,
        "code_challenge": CHALLENGE.rstrip("="),
        "code_challenge_method": "S256",
        "state": "s1",
        "resource": stack.mcp,
    } | changes
    query = urlencode({k: v for k, v in params.items() if v})
    return httpx2.get(f"{stack.idp}/authorize?{query}")


def get_code(stack: Stack) -> str:
    page = httpx2.get(authorize(stack).headers["location"])
    done = httpx2.post(
        f"{stack.idp}/login",
        data={"ticket": field_value(page.text, "ticket"), "persona": "dana"},
    )
    query = parse_qs(urlparse(done.headers["location"]).query)
    assert query["state"] == ["s1"] and query["iss"] == [stack.idp]
    return query["code"][0]


def redeem(stack: Stack, **changes: str) -> httpx2.Response:
    data = {
        "grant_type": "authorization_code",
        "client_id": CLIENT_URL,
        "redirect_uri": REDIRECT,
        "code_verifier": VERIFIER,
    } | changes
    return httpx2.post(f"{stack.idp}/token", data=data)


def refresh(stack: Stack, token: str) -> httpx2.Response:
    return httpx2.post(
        f"{stack.idp}/token",
        data={"grant_type": "refresh_token", "client_id": CLIENT_URL, "refresh_token": token},
    )


def test_code_works_once(stack: Stack) -> None:
    code = get_code(stack)
    assert redeem(stack, code=code).status_code == 200
    again = redeem(stack, code=code)
    assert (again.status_code, again.json()["error"]) == (400, "invalid_grant")


def test_wrong_verifier_or_redirect_is_refused(stack: Stack) -> None:
    assert redeem(stack, code=get_code(stack), code_verifier="w" * 64).status_code == 400
    other_port = REDIRECT.replace("4321", "4322")
    assert redeem(stack, code=get_code(stack), redirect_uri=other_port).status_code == 400


def test_reusing_a_refresh_token_ends_the_session(stack: Stack) -> None:
    first = redeem(stack, code=get_code(stack)).json()["refresh_token"]
    second = refresh(stack, first).json()["refresh_token"]
    assert refresh(stack, first).json()["error"] == "invalid_grant"
    assert refresh(stack, second).json()["error"] == "invalid_grant"


@pytest.mark.parametrize("resource", ["", "https://other.example.com/mcp", "approvals"])
def test_other_resources_are_refused(stack: Stack, resource: str) -> None:
    """In particular, no agent may ask for a token that counts as a browser sign-in."""
    if resource == "approvals":
        resource = stack.settings.approvals_audience
    location = authorize(stack, resource=resource).headers["location"]
    query = parse_qs(urlparse(location).query)
    assert location.startswith(REDIRECT)
    assert query["error"] == ["invalid_target"]
    assert query["iss"] == [stack.idp]


def test_unregistered_redirect_never_redirects(stack: Stack) -> None:
    for uri in ("https://evil.example.com/callback", "http://127.0.0.1:1/other"):
        response = authorize(stack, redirect_uri=uri)
        assert response.status_code == 400
        assert "location" not in response.headers


def test_sign_in_page_names_the_app_and_escapes_it(stack: Stack) -> None:
    stack.documents[CLIENT_URL]["client_name"] = "<script>alert(1)</script>"
    page = httpx2.get(authorize(stack).headers["location"])
    assert "<script>" not in page.text
    assert "agent.example.com" in page.text and "127.0.0.1" in page.text


def test_metadata_has_what_clients_look_for(stack: Stack) -> None:
    body = httpx2.get(f"{stack.idp}/.well-known/oauth-authorization-server").json()
    assert body["issuer"] == stack.idp
    assert body["client_id_metadata_document_supported"] is True
    assert body["authorization_response_iss_parameter_supported"] is True
    assert body["code_challenge_methods_supported"] == ["S256"]
    assert body["token_endpoint_auth_methods_supported"] == ["none"]


@pytest.mark.parametrize(
    "url",
    [
        "http://a.example.com/c",
        "https://a.example.com",
        "https://a.example.com/",
        "https://a.example.com:8443/c",
        "https://u:p@a.example.com/c",
        "https://a.example.com/c#f",
        "https://a.example.com/a/../c",
        "https://a.example.com/c\r\nHost: b",
        "https://a.example.com\\@b/c",
        "https://a.example.com:bad/c",
        "https:///c",
    ],
)
def test_bad_client_urls(url: str) -> None:
    with pytest.raises(BadClient):
        check_url(url)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "192.168.1.1",
        "100.64.0.1",
        "0.0.0.0",  # noqa: S104
        "224.0.0.1",
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
    ],
)
def test_private_addresses_are_never_fetched(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    def resolve(*_: Any, **__: Any) -> list[Any]:
        # One public answer must not excuse a private one.
        return [(0, 0, 0, "", ("93.184.215.14", 443)), (0, 0, 0, "", (address, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    with pytest.raises(BadClient):
        public_address("a.example.com")


@pytest.mark.parametrize(
    "changes",
    [
        {"client_id": "https://other.example.com/c"},
        {"token_endpoint_auth_method": "client_secret_post"},
        {"client_secret": "x"},
        {"redirect_uris": []},
        {"redirect_uris": ["http://evil.example.com/cb"]},
        {"redirect_uris": ["javascript:alert(1)"]},
    ],
)
def test_bad_documents(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        client_from_document(CLIENT_URL, CLIENT_DOCUMENT | changes, "payops:read")


def test_loopback_redirect_may_use_any_port_but_nothing_else() -> None:
    document = CLIENT_DOCUMENT | {
        "redirect_uris": ["http://localhost/callback", "https://a.example.com/cb"]
    }
    client = client_from_document(CLIENT_URL, document, "payops:read")
    assert client.validate_redirect_uri(AnyUrl("http://localhost:3118/callback"))
    for bad in (
        "http://localhost:3118/other",
        "http://127.0.0.1:3118/callback",
        "http://localhost.evil.com/callback",
        "http://x@localhost:3118/callback",
        "http://localhost:3118/callback#f",
        "https://a.example.com:444/cb",
    ):
        with pytest.raises(InvalidRedirectUriError):
            client.validate_redirect_uri(AnyUrl(bad))
