"""The browser side: sign in, review, approve. Deliberately unreachable through MCP."""

import base64
import hashlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import urlencode

import httpx2
import jwt
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from countersign.config import Settings
from countersign.identity import Caller, TokenChecker, caller_from_claims
from countersign.proposals import NotAllowed, NotOpen, ProposalStore

logger = logging.getLogger(__name__)
templates = Jinja2Templates(Path(__file__).parent / "templates")

SESSION_SECONDS = 3600
Fetch = Callable[[str, dict[str, str]], Awaitable[dict[str, object]]]

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


async def post_form(url: str, data: dict[str, str]) -> dict[str, object]:
    async with httpx2.AsyncClient(timeout=10) as client:
        response = await client.post(url, data=data)
        response.raise_for_status()
        body: dict[str, object] = response.json()
        return body


def web_routes(
    settings: Settings, checker: TokenChecker, store: ProposalStore, fetch: Fetch = post_form
) -> list[Route]:
    redirect_uri = f"{settings.base_url}/auth/callback"

    def page(request: Request, name: str, status: int = 200, **context: object) -> Response:
        return templates.TemplateResponse(
            request, name, context, status_code=status, headers=HEADERS
        )

    def signed_in(request: Request) -> Caller | None:
        user = request.session.get("user")
        if not user or user["until"] < time.time():
            return None
        return Caller(**user["caller"])

    def refuse(request: Request, caller: Caller) -> Response:
        return page(request, "refused.html", 404, caller=caller)

    async def home(request: Request) -> Response:
        return page(request, "home.html", mcp_url=settings.mcp_url)

    async def health(_: Request) -> Response:
        return PlainTextResponse("ok")

    async def review(request: Request) -> Response:
        ref = request.path_params["ref"]
        caller = signed_in(request)
        if caller is None:
            return start_sign_in(request, ref)
        try:
            proposal = store.for_review(caller, ref)
        except NotAllowed:
            return refuse(request, caller)
        csrf = request.session.setdefault("csrf", secrets.token_urlsafe(24))
        return page(request, "review.html", p=proposal, caller=caller, csrf=csrf)

    async def decide(request: Request) -> Response:
        ref = request.path_params["ref"]
        caller = signed_in(request)
        if caller is None:
            return start_sign_in(request, ref)
        form = await request.form()
        expected = request.session.get("csrf", "")
        sent = str(form.get("csrf", ""))
        if not expected or not secrets.compare_digest(sent.encode(), expected.encode()):
            return PlainTextResponse("Please reload the page and try again.", 403, HEADERS)
        decision = form.get("decision")
        if decision not in ("approve", "reject"):
            return PlainTextResponse("Choose approve or reject.", 400, HEADERS)
        try:
            store.decide(caller, ref, str(form.get("digest", "")), decision == "approve")
        except NotAllowed:
            return refuse(request, caller)
        except NotOpen:
            pass  # The review page shows the current state.
        return RedirectResponse(f"/approvals/{ref}", 303, HEADERS)

    def start_sign_in(request: Request, ref: str) -> Response:
        verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        request.session.clear()
        request.session["flow"] = {"verifier": verifier, "state": state, "ref": ref}
        query = urlencode(
            {
                "response_type": "code",
                "client_id": settings.web_client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": challenge.decode().rstrip("="),
                "code_challenge_method": "S256",
                "scope": "payops:read",
                "resource": settings.approvals_audience,
            }
        )
        return RedirectResponse(f"{settings.issuer}/authorize?{query}", 303, HEADERS)

    async def callback(request: Request) -> Response:
        flow = request.session.pop("flow", None)
        params = request.query_params
        state, code = params.get("state", ""), params.get("code")
        if (
            flow is None
            or not code
            or not secrets.compare_digest(state.encode(), flow["state"].encode())
            or params.get("iss", settings.issuer) != settings.issuer
        ):
            return PlainTextResponse("Sign-in failed. Open the link again.", 400, HEADERS)
        try:
            tokens = await fetch(
                f"{settings.issuer}/token",
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": settings.web_client_id,
                    "code_verifier": flow["verifier"],
                    "resource": settings.approvals_audience,
                },
            )
            claims = await checker.check(str(tokens["access_token"]), settings.approvals_audience)
        except (httpx2.HTTPError, jwt.PyJWTError, KeyError, ValueError) as exc:
            logger.warning("browser sign-in failed: %s", type(exc).__name__)
            return PlainTextResponse("Sign-in failed. Open the link again.", 502, HEADERS)
        request.session.clear()
        request.session["user"] = {
            "caller": vars(caller_from_claims(claims)),
            "until": int(time.time()) + SESSION_SECONDS,
        }
        return RedirectResponse(f"/approvals/{flow['ref']}", 303, HEADERS)

    async def sign_out(request: Request) -> Response:
        request.session.clear()
        return PlainTextResponse("Signed out. Open the link again to sign in.", 200, HEADERS)

    return [
        Route("/", home),
        Route("/healthz", health),
        Route("/approvals/{ref}", review, methods=["GET"]),
        Route("/approvals/{ref}", decide, methods=["POST"]),
        Route("/auth/callback", callback),
        Route("/auth/sign-out", sign_out, methods=["POST"]),
    ]
