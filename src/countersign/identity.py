"""Turn a signed token into a verified caller. The tenant comes from here and nowhere else."""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import jwt
from mcp.server.auth.provider import AccessToken

from countersign.config import Settings

logger = logging.getLogger(__name__)

ALGORITHMS = ["ES256", "RS256"]
ROLES = {"viewer", "analyst", "approver"}


@dataclass(frozen=True)
class Caller:
    issuer: str
    subject: str
    tenant_id: str
    role: str
    name: str


def caller_from_claims(claims: dict[str, Any]) -> Caller:
    tenant_id, role = claims.get("tenant_id"), claims.get("role")
    if not isinstance(tenant_id, str) or not tenant_id:
        raise jwt.InvalidTokenError("token has no tenant")
    if role not in ROLES:
        raise jwt.InvalidTokenError("token has no known role")
    return Caller(
        issuer=claims["iss"],
        subject=claims["sub"],
        tenant_id=tenant_id,
        role=role,
        name=str(claims.get("name") or claims["sub"]),
    )


class TokenChecker:
    """Checks signature, issuer, audience and expiry against the issuer's public keys."""

    def __init__(self, settings: Settings) -> None:
        self._issuer = settings.issuer
        self._pinned = jwt.PyJWKSet.from_dict(settings.jwks) if settings.jwks else None
        self._remote = jwt.PyJWKClient(f"{settings.issuer}/jwks.json", timeout=5)

    async def _key(self, token: str) -> Any:
        kid = jwt.get_unverified_header(token).get("kid")
        if self._pinned is not None:
            for key in self._pinned.keys:
                if key.key_id == kid:
                    return key.key
            raise jwt.InvalidTokenError("unknown signing key")
        return (await asyncio.to_thread(self._remote.get_signing_key_from_jwt, token)).key

    async def check(self, token: str, audience: str) -> dict[str, Any]:
        claims: dict[str, Any] = jwt.decode(
            token,
            await self._key(token),
            algorithms=ALGORITHMS,
            audience=audience,
            issuer=self._issuer,
            options={"require": ["exp", "iat", "iss", "aud", "sub", "client_id"]},
        )
        caller_from_claims(claims)
        return claims


class McpTokenVerifier:
    """The SDK's token hook, for the /mcp endpoint only."""

    def __init__(self, checker: TokenChecker, audience: str) -> None:
        self._checker = checker
        self._audience = audience

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await self._checker.check(token, self._audience)
        except jwt.PyJWTError as exc:
            # The reason is for our log. The client only ever sees "invalid_token".
            logger.info("token rejected: %s", type(exc).__name__)
            return None
        return AccessToken(
            token=token,
            client_id=claims["client_id"],
            scopes=str(claims.get("scope", "")).split(),
            expires_at=int(claims["exp"]),
            resource=self._audience,
            subject=claims["sub"],
            claims=claims,
        )
