"""An MCP client signed in as a persona, using the SDK's own OAuth client."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from mcp import Client
from mcp.client.oauth import BrowserAuth
from mcp.types import ElicitResult

from tests.conftest import CLIENT_URL, Browser, Stack


@asynccontextmanager
async def agent(
    stack: Stack,
    persona: str = "dana",
    on_link: Callable[[str], str] | None = None,
    **options: Any,
) -> AsyncIterator[Client]:
    """`on_link` receives the approval URL and returns accept, decline or cancel."""

    async def open_url(url: str) -> None:
        await asyncio.to_thread(Browser(persona).open, url)

    async def elicit(_: Any, params: Any) -> ElicitResult:
        assert on_link is not None
        return ElicitResult(action=await asyncio.to_thread(on_link, params.url))  # type: ignore[arg-type]

    auth = BrowserAuth("Test Agent", client_metadata_url=CLIENT_URL, open_url=open_url)
    if on_link is not None:
        options["elicitation_callback"] = elicit
    async with Client(stack.mcp, auth=auth, **options) as client:
        yield client


async def execute(client: Client, proposal_id: str = "prop_demo_1") -> tuple[dict[str, Any], bool]:
    result = await client.call_tool("execute_proposal", {"proposal_id": proposal_id})
    return result.structured_content, bool(result.is_error)
