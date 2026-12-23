"""Runs both services over real HTTP, with a pretend browser and a pretend public client."""

import re
import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx2
import pytest
import uvicorn
from starlette.types import ASGIApp

from countersign.app import create_app as create_server
from countersign.config import Settings
from countersign.proposals import ProposalStore
from demo_idp.app import create_app as create_idp
from demo_idp.provider import SigningKey

CLIENT_URL = "https://agent.example.com/oauth/client.json"
CLIENT_DOCUMENT = {
    "client_id": CLIENT_URL,
    "client_name": "Test Agent",
    "redirect_uris": ["http://127.0.0.1/cimd/callback", "https://agent.example.com/callback"],
    "token_endpoint_auth_method": "none",
}


class Clock:
    def __init__(self) -> None:
        self.offset = 0.0

    def __call__(self) -> float:
        return time.time() + self.offset


class Browser:
    """Follows redirects and picks a persona when asked, like a visitor would."""

    def __init__(self, persona: str) -> None:
        self.persona = persona
        self.http = httpx2.Client(follow_redirects=True, timeout=10)
        self.sign_ins = 0

    def open(self, url: str) -> httpx2.Response:
        page = self.http.get(url)
        if page.url.path == "/login":
            assert page.status_code == 200, page.text
            self.sign_ins += 1
            page = self.http.post(
                str(page.url.copy_with(query=None)),
                data={"ticket": field_value(page.text, "ticket"), "persona": self.persona},
            )
        return page

    def decide(self, page: httpx2.Response, decision: str, **changes: str) -> httpx2.Response:
        data = {
            "csrf": field_value(page.text, "csrf"),
            "digest": field_value(page.text, "digest"),
            "decision": decision,
        }
        return self.http.post(str(page.url), data=data | changes)


def field_value(html: str, name: str) -> str:
    match = re.search(rf'name="{name}" value="([^"]+)"', html)
    assert match, f"no {name} field on the page"
    return match[1]


@dataclass
class Stack:
    server: str
    idp: str
    store: ProposalStore
    clock: Clock
    key: SigningKey
    settings: Settings
    documents: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def mcp(self) -> str:
        return f"{self.server}/mcp"


def _serve(app: ASGIApp, sock: socket.socket) -> tuple[uvicorn.Server, threading.Thread]:
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.005)
    return server, thread


def _bind() -> tuple[socket.socket, str]:
    sock = socket.create_server(("127.0.0.1", 0))
    return sock, f"http://127.0.0.1:{sock.getsockname()[1]}"


@pytest.fixture
def stack() -> Iterator[Stack]:
    server_sock, server_url = _bind()
    idp_sock, idp_url = _bind()
    documents: dict[str, dict[str, Any]] = {CLIENT_URL: dict(CLIENT_DOCUMENT)}

    async def fetch(url: str) -> dict[str, Any]:
        if url not in documents:
            raise ValueError("no such document")
        return documents[url]

    clock, key = Clock(), SigningKey()
    store = ProposalStore(clock)
    settings = Settings(base_url=server_url, issuer=idp_url)
    running = [
        _serve(create_server(settings, store), server_sock),
        _serve(create_idp(idp_url, server_url, key, fetch), idp_sock),
    ]
    yield Stack(server_url, idp_url, store, clock, key, settings, documents)
    for server, _ in running:
        server.should_exit = True
    for _, thread in running:
        thread.join(5)


def path_of(url: object) -> str:
    return urlparse(str(url)).path
