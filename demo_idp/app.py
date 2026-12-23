"""The demo sign-in service. Runs on its own origin, separate from the MCP server."""

import os
from pathlib import Path

from mcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.provider import construct_redirect_uri
from mcp.server.auth.routes import (
    AUTHORIZATION_PATH,
    TOKEN_PATH,
    build_metadata,
    create_auth_routes,
)
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from pydantic import AnyHttpUrl, AnyUrl
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from countersign.config import clean_origin
from demo_idp.client_metadata import LOOPBACK, Client, ClientDirectory, Download, download
from demo_idp.provider import PERSONAS, DemoProvider, SigningKey

SCOPES = ["payops:read", "payops:write"]
WEB_CLIENT_ID = "countersign-web"
templates = Jinja2Templates(Path(__file__).parent / "templates")

HEADERS = {
    # No form-action: Chrome applies it to the redirect after the form is sent, which would
    # block the trip back to the client.
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def create_app(
    issuer: str | None = None,
    server_url: str | None = None,
    key: SigningKey | None = None,
    fetch: Download = download,
) -> Starlette:
    env = os.environ
    issuer = clean_origin(
        issuer or env.get("COUNTERSIGN_ISSUER", "http://localhost:9000"), "COUNTERSIGN_ISSUER"
    )
    server_url = clean_origin(
        server_url or env.get("COUNTERSIGN_BASE_URL", "http://localhost:8000"),
        "COUNTERSIGN_BASE_URL",
    )
    if key is None:
        pem = env.get("DEMO_IDP_SIGNING_KEY")
        if not pem and issuer.startswith("https://"):
            raise ValueError("DEMO_IDP_SIGNING_KEY is required when deployed")
        key = SigningKey(pem)

    web_client = Client(
        client_id=WEB_CLIENT_ID,
        client_name="Countersign approvals",
        redirect_uris=[AnyUrl(f"{server_url}/auth/callback")],
        token_endpoint_auth_method="none",
        scope="payops:read",
    )
    provider = DemoProvider(
        issuer,
        key,
        ClientDirectory([web_client], " ".join(SCOPES), fetch),
        # Only our own approval pages may ask for a token that counts as a browser sign-in.
        {f"{server_url}/mcp": None, f"{server_url}/approvals": WEB_CLIENT_ID},
    )

    metadata = build_metadata(
        AnyHttpUrl(issuer),
        None,
        ClientRegistrationOptions(valid_scopes=SCOPES),
        RevocationOptions(),
    ).model_dump(mode="json", exclude_none=True)
    metadata |= {
        "issuer": issuer,  # Compared as an exact string, so no trailing slash.
        "jwks_uri": f"{issuer}/jwks.json",
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
        "token_endpoint_auth_methods_supported": ["none"],
    }
    public = {"Access-Control-Allow-Origin": "*", "Cache-Control": "public, max-age=300"}

    async def show_metadata(_: Request) -> Response:
        return JSONResponse(metadata, headers=public)

    async def show_keys(_: Request) -> Response:
        return JSONResponse(provider.key.jwks, headers=public)

    async def health(_: Request) -> Response:
        return PlainTextResponse("ok")

    async def show_login(request: Request) -> Response:
        ticket = request.query_params.get("ticket", "")
        pending = provider.pending.get(ticket)
        if pending is None:
            return PlainTextResponse("This sign-in has expired. Start again.", 400, HEADERS)
        redirect = pending.params.redirect_uri
        client_id = pending.client.client_id
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "ticket": ticket,
                "personas": PERSONAS.values(),
                "client_name": pending.client.client_name or "An application",
                "client_host": AnyUrl(client_id).host if "://" in client_id else None,
                "redirect_host": redirect.host,
                "loopback": redirect.host in LOOPBACK,
            },
            headers=HEADERS,
        )

    async def do_login(request: Request) -> Response:
        form = await request.form()
        persona = PERSONAS.get(str(form.get("persona", "")))
        target = provider.finish(str(form.get("ticket", "")), persona) if persona else None
        if target is None:
            return PlainTextResponse("This sign-in has expired. Start again.", 400, HEADERS)
        return RedirectResponse(target, 303, HEADERS)

    authorization = AuthorizationHandler(provider)

    async def authorize(request: Request) -> Response:
        """The SDK's handler, plus the issuer on error redirects.

        We advertise that every response names its issuer (RFC 9207), and clients must reject
        one that does not. The SDK leaves it off when it redirects with an error.
        """
        response = await authorization.handle(request)
        location = response.headers.get("location")
        if location and not location.startswith(f"{issuer}/login?"):
            response.headers["location"] = construct_redirect_uri(location, iss=issuer)
        return response

    token_route = next(
        route
        for route in create_auth_routes(provider, AnyHttpUrl(issuer))
        if route.path == TOKEN_PATH
    )
    return Starlette(
        routes=[
            Route("/.well-known/oauth-authorization-server", show_metadata),
            Route("/.well-known/openid-configuration", show_metadata),
            Route("/jwks.json", show_keys),
            Route("/healthz", health),
            Route("/login", show_login, methods=["GET"]),
            Route("/login", do_login, methods=["POST"]),
            Route(AUTHORIZATION_PATH, authorize, methods=["GET"]),
            token_route,
        ]
    )
