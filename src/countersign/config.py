"""Settings, read once from the environment. Production refuses unsafe defaults."""

import json
import os
import secrets
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

LOCAL_HOSTS = {"localhost", "127.0.0.1"}


def clean_origin(value: str, name: str) -> str:
    """Return an origin with no trailing slash, insisting on HTTPS away from localhost."""
    value = value.rstrip("/")
    parsed = urlparse(value)
    if parsed.path or parsed.query or parsed.fragment or not parsed.hostname:
        raise ValueError(f"{name} must be a bare origin such as https://example.com")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in LOCAL_HOSTS
    ):
        raise ValueError(f"{name} must use https unless it is localhost")
    return value


@dataclass(frozen=True)
class Settings:
    base_url: str = "http://localhost:8000"
    issuer: str = "http://localhost:9000"
    # Public keys pinned at deploy time. Without them the first request after a cold start
    # would have to wait for the sign-in service to wake up too.
    jwks: dict[str, Any] | None = None
    secret: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)
    web_client_id: str = "countersign-web"

    def __post_init__(self) -> None:
        clean_origin(self.base_url, "COUNTERSIGN_BASE_URL")
        clean_origin(self.issuer, "COUNTERSIGN_ISSUER")
        if len(self.secret) < 32:
            raise ValueError("COUNTERSIGN_SECRET must be at least 32 characters")

    @property
    def mcp_url(self) -> str:
        return f"{self.base_url}/mcp"

    @property
    def approvals_audience(self) -> str:
        """A different audience from /mcp, so an agent's token is useless for approving."""
        return f"{self.base_url}/approvals"

    @property
    def host(self) -> str:
        return urlparse(self.base_url).netloc

    @property
    def secure(self) -> bool:
        return self.base_url.startswith("https://")

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        base_url = clean_origin(
            env.get("COUNTERSIGN_BASE_URL", "http://localhost:8000"), "COUNTERSIGN_BASE_URL"
        )
        issuer = clean_origin(
            env.get("COUNTERSIGN_ISSUER", "http://localhost:9000"), "COUNTERSIGN_ISSUER"
        )
        secret = env.get("COUNTERSIGN_SECRET", "")
        if not secret:
            if base_url.startswith("https://"):
                raise ValueError("COUNTERSIGN_SECRET is required when deployed")
            secret = secrets.token_hex(32)
        raw_jwks = env.get("COUNTERSIGN_JWKS")
        return cls(
            base_url=base_url,
            issuer=issuer,
            jwks=json.loads(raw_jwks) if raw_jwks else None,
            secret=secret,
        )
