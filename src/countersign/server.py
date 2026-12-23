"""The MCP side: one tool, which cannot act until our own records say a person approved."""

from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer, RequestStateSecurity
from mcp.types import (
    CallToolResult,
    ElicitRequest,
    ElicitRequestURLParams,
    InputRequiredResult,
    TextContent,
    ToolAnnotations,
)
from pydantic import AnyHttpUrl

from countersign.config import Settings
from countersign.identity import Caller, McpTokenVerifier, TokenChecker, caller_from_claims
from countersign.proposals import Proposal, ProposalStore, Status

READ, WRITE = "payops:read", "payops:write"

INSTRUCTIONS = (
    "Demo payment operations server with synthetic data. No real money moves. "
    "Use execute_proposal to carry out a refund proposal. A person must approve it in their "
    "browser first. You cannot approve it for them."
)


def _reply(text: str, code: str, *, error: bool = False, **data: Any) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content={"code": code, **data},
        is_error=error,
    )


def current_caller() -> tuple[Caller, list[str]]:
    token = get_access_token()
    if token is None or token.claims is None:
        raise RuntimeError("no verified caller")  # Fail closed: never guess a tenant.
    return caller_from_claims(token.claims), token.scopes


def _can_open_links(ctx: Context) -> bool:
    capabilities = ctx.client_capabilities
    elicitation = capabilities.elicitation if capabilities else None
    return (ctx.protocol_version or "") >= "2026-07-28" and bool(elicitation and elicitation.url)


def build_mcp(settings: Settings, checker: TokenChecker, store: ProposalStore) -> MCPServer:
    mcp = MCPServer(
        "countersign",
        title="Countersign (demo)",
        instructions=INSTRUCTIONS,
        version="0.0.1",
        token_verifier=McpTokenVerifier(checker, settings.mcp_url),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(settings.issuer),
            resource_server_url=AnyHttpUrl(settings.mcp_url),
            required_scopes=[READ],
            scopes_supported=[READ, WRITE],
            validate_token_resource=True,
        ),
        # Shared key and fixed name, so an approval can resume on another instance.
        request_state_security=RequestStateSecurity(
            keys=[settings.secret.encode()], audience="countersign"
        ),
    )

    def approval_url(proposal: Proposal) -> str:
        return f"{settings.base_url}/approvals/{proposal.ref}"

    @mcp.tool(
        title="Execute a refund proposal",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=True,
            open_world_hint=False,
        ),
        structured_output=False,
    )
    async def execute_proposal(
        proposal_id: str, ctx: Context
    ) -> CallToolResult | InputRequiredResult:
        """Carry out a refund proposal. Demo proposals are prop_demo_1 to prop_demo_9.

        If approval is needed, the user is sent to a web page to review and approve it.
        After they approve, call this again with the same proposal_id.
        Safe to repeat: a proposal runs at most once.
        """
        caller, scopes = current_caller()
        if WRITE not in scopes or caller.role == "viewer":
            return _reply("This account can only view payments.", "forbidden", error=True)
        proposal = store.for_caller(caller, proposal_id)
        if proposal is None:
            return _reply("No such proposal.", "not_found", error=True)

        proposal = store.execute(proposal)
        if proposal.status is Status.SUCCEEDED:
            return _reply(
                f"Refunded {proposal.amount} for order {proposal.order} (simulated). "
                f"Receipt {proposal.receipt}.",
                "succeeded",
                proposal_id=proposal.proposal_id,
                receipt=proposal.receipt,
                amount_minor=proposal.amount_minor,
                currency=proposal.currency,
            )
        if proposal.status is not Status.AWAITING:
            return _reply(
                f"This proposal was {proposal.status}. Nothing was refunded.",
                f"proposal_{proposal.status}",
                error=True,
            )

        url = approval_url(proposal)
        answer = (ctx.input_responses or {}).get("approval")
        if answer is None and _can_open_links(ctx):
            return InputRequiredResult(
                input_requests={
                    "approval": ElicitRequest(
                        params=ElicitRequestURLParams(
                            message=(
                                f"Review a refund of {proposal.amount} for order "
                                f"{proposal.order}. Approve or reject it on the page, "
                                "then continue here."
                            ),
                            url=url,
                        )
                    )
                }
            )

        # The client's answer says only that the link was handled. It is never an approval.
        # Do not ask again in the same call: the user would see the same prompt unexplained.
        action = getattr(answer, "action", None)
        if action in ("decline", "cancel"):
            text = "The user did not open the approval page. Nothing was refunded."
        else:
            text = "Not approved yet. Nothing was refunded."
        return _reply(
            f"{text} They can approve at {url} and then ask you to try again.",
            "approval_pending",
            error=action == "accept",
            proposal_id=proposal.proposal_id,
            approval_url=url,
        )

    return mcp
