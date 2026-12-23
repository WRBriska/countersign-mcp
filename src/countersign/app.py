"""Wires the MCP endpoint and the approval pages into one Starlette app."""

from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from countersign.config import Settings
from countersign.identity import TokenChecker
from countersign.proposals import ProposalStore
from countersign.server import READ, WRITE, build_mcp
from countersign.web import SESSION_SECONDS, Fetch, post_form, web_routes


def create_app(
    settings: Settings | None = None,
    store: ProposalStore | None = None,
    fetch: Fetch = post_form,
) -> Starlette:
    settings = settings or Settings.from_env()
    store = store or ProposalStore()
    checker = TokenChecker(settings)
    app = build_mcp(settings, checker, store).streamable_http_app(
        stateless_http=True,  # Only affects clients older than 2026-07-28.
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[settings.host], allowed_origins=[settings.base_url]
        ),
    )
    app.router.routes.extend(web_routes(settings, checker, store, fetch))

    async def resource_metadata(_: Request) -> Response:
        return JSONResponse(
            {
                "resource": settings.mcp_url,
                "authorization_servers": [settings.issuer],
                "scopes_supported": [READ, WRITE],
                "bearer_methods_supported": ["header"],
            },
            headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=300"},
        )

    # Ahead of the SDK's own route, which adds a slash to the issuer. Clients compare it with
    # the sign-in service's metadata as an exact string, so the two must match.
    app.router.routes.insert(
        0, Route("/.well-known/oauth-protected-resource/mcp", resource_metadata)
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret,
        session_cookie="__Host-countersign" if settings.secure else "countersign",
        max_age=SESSION_SECONDS,
        same_site="lax",
        https_only=settings.secure,
    )
    return app
