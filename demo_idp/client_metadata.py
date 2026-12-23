"""Fetch a Client ID Metadata Document from a URL an anonymous visitor chose.

That makes this the most dangerous code in the demo: without care it would let anyone use our
server to reach private addresses. So: HTTPS on port 443 only, no redirects, every resolved
address must be public, and we connect to the address we checked rather than resolving twice.
"""

import asyncio
import http.client
import ipaddress
import json
import socket
import ssl
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlparse

from mcp.shared.auth import InvalidRedirectUriError, OAuthClientInformationFull
from pydantic import AnyUrl

MAX_BYTES = 20_000
TIMEOUT_SECONDS = 4
CACHE_SECONDS = 600
MAX_CACHED = 200
NAT64 = ipaddress.ip_network("64:ff9b::/96")
LOOPBACK = {"localhost", "127.0.0.1", "[::1]"}


class BadClient(ValueError):
    """The client identity is unusable."""


def check_url(url: str) -> tuple[str, str]:
    """Return (host, path) for an acceptable client ID URL."""
    if len(url) > 500 or any(c.isspace() or ord(c) < 32 for c in url) or "\\" in url:
        raise BadClient("malformed URL")
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError as exc:
        raise BadClient("malformed URL") from exc
    if parsed.scheme != "https" or not parsed.hostname or port not in (None, 443):
        raise BadClient("client ID must be an https URL on the standard port")
    if parsed.username or parsed.password or parsed.fragment or parsed.path in ("", "/"):
        raise BadClient("client ID must have a path and no credentials or fragment")
    if any(part in (".", "..") for part in parsed.path.split("/")):
        raise BadClient("client ID path must not contain dot segments")
    return parsed.hostname, parsed.path + (f"?{parsed.query}" if parsed.query else "")


def public_address(host: str) -> str:
    """Resolve once, and refuse if any answer is not a public address."""
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise BadClient("host does not resolve") from exc
    addresses = [str(answer[4][0]) for answer in answers]
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast:
            raise BadClient("host is not public")
        # These IPv6 forms carry an IPv4 address inside, which could be a private one.
        if isinstance(ip, ipaddress.IPv6Address) and (
            ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in NAT64
        ):
            raise BadClient("host is not public")
    return addresses[0]


class _PinnedConnection(http.client.HTTPSConnection):
    """Connects to one checked address, still verifying the certificate for the host name."""

    def __init__(self, host: str, address: str) -> None:
        self._tls = ssl.create_default_context()
        super().__init__(host, 443, timeout=TIMEOUT_SECONDS, context=self._tls)
        self._address = address

    def connect(self) -> None:
        raw = socket.create_connection((self._address, 443), TIMEOUT_SECONDS)
        self.sock = self._tls.wrap_socket(raw, server_hostname=self.host)


def _download(url: str) -> dict[str, Any]:
    host, path = check_url(url)
    connection = _PinnedConnection(host, public_address(host))
    try:
        connection.request("GET", path, headers={"Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:  # Redirects land here too, on purpose.
            raise BadClient("metadata document did not return 200")
        body = response.read(MAX_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise BadClient("metadata document could not be fetched") from exc
    finally:
        connection.close()
    if len(body) > MAX_BYTES:
        raise BadClient("metadata document is too large")
    try:
        document = json.loads(body)
    except ValueError as exc:
        raise BadClient("metadata document is not JSON") from exc
    if not isinstance(document, dict):
        raise BadClient("metadata document is not an object")
    return document


async def download(url: str) -> dict[str, Any]:
    check_url(url)
    # The whole fetch is bounded, so a slow drip cannot hold a worker's attention.
    try:
        return await asyncio.wait_for(asyncio.to_thread(_download, url), TIMEOUT_SECONDS * 2)
    except TimeoutError as exc:
        raise BadClient("metadata document timed out") from exc


def _is_loopback(uri: AnyUrl) -> bool:
    return uri.scheme == "http" and uri.host in LOOPBACK


class Client(OAuthClientInformationFull):
    """Exact redirect matching, except that loopback URIs may use any port (RFC 8252, 7.3)."""

    def validate_redirect_uri(self, redirect_uri: AnyUrl | None) -> AnyUrl:
        if redirect_uri is not None and _is_loopback(redirect_uri):
            for known in self.redirect_uris or []:
                if (
                    _is_loopback(known)
                    and (known.host, known.path, known.query)
                    == (redirect_uri.host, redirect_uri.path, redirect_uri.query)
                    and not (redirect_uri.username or redirect_uri.password)
                    and redirect_uri.fragment is None
                ):
                    return redirect_uri
            raise InvalidRedirectUriError("Redirect URI is not registered for this client")
        return super().validate_redirect_uri(redirect_uri)


def client_from_document(url: str, document: dict[str, Any], scope: str) -> Client:
    if document.get("client_id") != url:
        raise BadClient("client_id in the document does not match its URL")
    if document.get("token_endpoint_auth_method") not in (None, "none"):
        raise BadClient("only public clients are supported")
    if "client_secret" in document:
        raise BadClient("metadata documents must not contain a secret")
    redirects = document.get("redirect_uris")
    if not isinstance(redirects, list) or not 1 <= len(redirects) <= 20:
        raise BadClient("redirect_uris is required")
    uris = [AnyUrl(str(uri)) for uri in redirects]
    if not all(uri.scheme == "https" or _is_loopback(uri) for uri in uris):
        raise BadClient("redirect URIs must be https or loopback")
    name = document.get("client_name")
    return Client(
        client_id=url,
        client_name=name[:80] if isinstance(name, str) else None,
        redirect_uris=uris,
        token_endpoint_auth_method="none",
        grant_types=["authorization_code", "refresh_token"],
        scope=scope,
    )


Download = Callable[[str], Awaitable[dict[str, Any]]]


class ClientDirectory:
    """Known clients: the approval pages, plus anything with a valid metadata document."""

    def __init__(self, static: list[Client], scope: str, fetch: Download = download) -> None:
        self._static = {client.client_id: client for client in static}
        self._scope = scope
        self._fetch = fetch
        self._cache: OrderedDict[str, tuple[float, Client]] = OrderedDict()

    async def get(self, client_id: str) -> Client | None:
        if client := self._static.get(client_id):
            return client
        cached = self._cache.get(client_id)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            check_url(client_id)
            document = await self._fetch(client_id)
            client = client_from_document(client_id, document, self._scope)
        except ValueError:  # Includes BadClient and pydantic's validation errors.
            return None
        self._cache[client_id] = (time.monotonic() + CACHE_SECONDS, client)
        self._cache.move_to_end(client_id)
        while len(self._cache) > MAX_CACHED:
            self._cache.popitem(last=False)
        return client
