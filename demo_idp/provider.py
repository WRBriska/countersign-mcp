"""Issues tokens to demo personas. The SDK's handlers do the protocol work, including PKCE.

Demo only. There are no passwords: anyone can be anyone. Codes and refresh tokens live in
memory, so this runs as a single instance and a restart asks people to sign in again.
"""

import hashlib
import secrets
import time
from dataclasses import dataclass
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from demo_idp.client_metadata import Client, ClientDirectory

ACCESS_SECONDS = 3600
REFRESH_SECONDS = 14 * 24 * 3600
CODE_SECONDS = 60
PENDING_SECONDS = 600
MAX_ITEMS = 10_000


@dataclass(frozen=True)
class Persona:
    subject: str
    name: str
    tenant_id: str
    tenant_name: str
    role: str


PERSONAS = {
    p.subject: p
    for p in (
        Persona("dana", "Dana", "northwind", "Northwind Outdoor", "analyst"),
        Persona("sam", "Sam", "northwind", "Northwind Outdoor", "approver"),
        Persona("lee", "Lee", "lumen", "Lumen Audio", "analyst"),
        Persona("vic", "Vic", "lumen", "Lumen Audio", "viewer"),
    )
}


class SigningKey:
    def __init__(self, pem: str | None = None) -> None:
        key = (
            load_pem_private_key(pem.encode(), None)
            if pem
            else ec.generate_private_key(ec.SECP256R1())
        )
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise ValueError("the signing key must be an EC P-256 key")
        self.private = key
        public: dict[str, Any] = jwt.algorithms.ECAlgorithm.to_jwk(key.public_key(), as_dict=True)
        # Derived from the key itself, so it is stable across restarts.
        self.kid = hashlib.sha256(f"{public['x']}.{public['y']}".encode()).hexdigest()[:16]
        self.jwks = {"keys": [{**public, "kid": self.kid, "use": "sig", "alg": "ES256"}]}


@dataclass
class Pending:
    client: OAuthClientInformationFull
    params: AuthorizationParams
    expires_at: float


class Refresh(RefreshToken):
    family: str


class DemoProvider:
    """Implements the SDK's authorization server provider protocol."""

    def __init__(
        self,
        issuer: str,
        key: SigningKey,
        clients: ClientDirectory,
        resources: dict[str, str | None],
    ) -> None:
        """`resources` maps each audience to the only client allowed to use it, or None for any."""
        self.issuer = issuer
        self.key = key
        self.clients = clients
        self.resources = resources
        self.pending: dict[str, Pending] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.refresh: dict[str, Refresh] = {}
        self.used_refresh: dict[str, tuple[str, float]] = {}

    def _prune(self) -> None:
        now = time.time()
        self.pending = {k: v for k, v in self.pending.items() if v.expires_at > now}
        self.codes = {k: v for k, v in self.codes.items() if v.expires_at > now}
        self.refresh = {k: v for k, v in self.refresh.items() if (v.expires_at or 0) > now}
        self.used_refresh = {k: v for k, v in self.used_refresh.items() if v[1] > now}

    # --- Authorization ---------------------------------------------------------------

    async def get_client(self, client_id: str) -> Client | None:
        return await self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        raise NotImplementedError("dynamic registration is off; use a client metadata document")

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        only_client = self.resources.get(params.resource or "", "missing")
        if only_client not in (None, client.client_id):
            raise AuthorizeError("invalid_target", "Unknown or missing resource")
        self._prune()
        if len(self.pending) >= MAX_ITEMS:
            raise AuthorizeError("temporarily_unavailable", "Too many sign-ins in progress")
        ticket = secrets.token_urlsafe(32)
        self.pending[ticket] = Pending(client, params, time.time() + PENDING_SECONDS)
        return f"{self.issuer}/login?ticket={ticket}"

    def finish(self, ticket: str, persona: Persona) -> str | None:
        """The visitor chose a persona. Returns where to send the browser."""
        self._prune()
        pending = self.pending.pop(ticket, None)
        if pending is None:
            return None
        params = pending.params
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or (pending.client.scope or "").split(),
            expires_at=time.time() + CODE_SECONDS,
            client_id=pending.client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject=persona.subject,
        )
        return construct_redirect_uri(
            str(params.redirect_uri), code=code, state=params.state, iss=self.issuer
        )

    # --- Tokens ----------------------------------------------------------------------

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        return self.codes.get(authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if self.codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "authorization code was already used")
        code = authorization_code
        return self._issue(
            code.client_id, code.subject, code.resource, code.scopes, secrets.token_hex(16)
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> Refresh | None:
        self._prune()
        if used := self.used_refresh.get(refresh_token):
            # A retired token came back, so someone has a copy. End the whole session.
            family = used[0]
            self.refresh = {k: v for k, v in self.refresh.items() if v.family != family}
            return None
        return self.refresh.get(refresh_token)

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: Refresh, scopes: list[str]
    ) -> OAuthToken:
        old = self.refresh.pop(refresh_token.token, None)
        if old is None:
            raise TokenError("invalid_grant", "refresh token was already used")
        self.used_refresh[old.token] = (old.family, time.time() + REFRESH_SECONDS)
        return self._issue(old.client_id, old.subject, old.resource, scopes, old.family)

    def _issue(
        self,
        client_id: str,
        subject: str | None,
        resource: str | None,
        scopes: list[str],
        family: str,
    ) -> OAuthToken:
        persona = PERSONAS[subject or ""]
        now = int(time.time())
        access = jwt.encode(
            {
                "iss": self.issuer,
                "aud": resource,
                "sub": persona.subject,
                "name": f"{persona.name} ({persona.role}, {persona.tenant_name})",
                "tenant_id": persona.tenant_id,
                "role": persona.role,
                "client_id": client_id,
                "scope": " ".join(scopes),
                "iat": now,
                "exp": now + ACCESS_SECONDS,
                "jti": secrets.token_hex(12),
            },
            self.key.private,
            algorithm="ES256",
            headers={"kid": self.key.kid, "typ": "at+jwt"},
        )
        refresh = secrets.token_urlsafe(32)
        self.refresh[refresh] = Refresh(
            token=refresh,
            client_id=client_id,
            scopes=scopes,
            expires_at=now + REFRESH_SECONDS,
            resource=resource,
            subject=subject,
            family=family,
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_SECONDS,
            scope=" ".join(scopes),
            refresh_token=refresh,
        )

    # Required by the protocol, unused: the resource server checks signatures itself.
    async def load_access_token(self, token: str) -> AccessToken | None:
        return None

    async def revoke_token(self, token: AccessToken | Refresh) -> None:
        return None

    async def exchange_identity_assertion(self, client: Any, params: Any) -> OAuthToken:
        raise TokenError("unsupported_grant_type")
