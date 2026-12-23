"""The milestone 0 question: can an agent act only after a person approves in a browser?"""

import asyncio

import pytest

from tests.agent import agent, execute
from tests.conftest import Browser, Stack


def approve_as(persona: str, decision: str = "approve"):  # type: ignore[no-untyped-def]
    def visit(url: str) -> str:
        browser = Browser(persona)
        page = browser.open(url)
        assert "Approve this refund?" in page.text
        browser.decide(page, decision)
        return "accept"

    return visit


def test_approving_in_the_browser_lets_the_refund_run_once(stack: Stack) -> None:
    async def run() -> None:
        async with agent(stack, on_link=approve_as("dana")) as client:
            assert client.protocol_version == "2026-07-28"
            first, error = await execute(client)
            assert (first["code"], error) == ("succeeded", False)
            again, _ = await execute(client)
            assert again["receipt"] == first["receipt"]

    asyncio.run(run())


def test_client_saying_accept_is_not_an_approval(stack: Stack) -> None:
    async def run() -> None:
        async with agent(stack, on_link=lambda _: "accept") as client:
            result, error = await execute(client)
            assert (result["code"], error) == ("approval_pending", True)

    asyncio.run(run())


@pytest.mark.parametrize("action", ["decline", "cancel"])
def test_ignoring_the_link_refunds_nothing(stack: Stack, action: str) -> None:
    async def run() -> None:
        async with agent(stack, on_link=lambda _: action) as client:
            result, error = await execute(client)
            assert (result["code"], error) == ("approval_pending", False)

    asyncio.run(run())


def test_rejecting_is_final(stack: Stack) -> None:
    async def run() -> None:
        async with agent(stack, on_link=approve_as("dana", "reject")) as client:
            assert (await execute(client))[0]["code"] == "proposal_rejected"
            assert (await execute(client))[0]["code"] == "proposal_rejected"

    asyncio.run(run())


def test_approval_after_the_prompt_has_gone(stack: Stack) -> None:
    """Chat prompts last about 90 seconds, so a slow approval must still count."""

    async def run() -> None:
        async with agent(stack, on_link=lambda _: "cancel") as client:
            pending, _ = await execute(client)
            await asyncio.to_thread(approve_as("dana"), pending["approval_url"])
            assert (await execute(client))[0]["code"] == "succeeded"

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_client_that_cannot_open_links_still_works(stack: Stack, mode: str) -> None:
    async def run() -> None:
        async with agent(stack, mode=mode) as client:
            pending, error = await execute(client)
            assert (pending["code"], error) == ("approval_pending", False)
            await asyncio.to_thread(approve_as("dana"), pending["approval_url"])
            assert (await execute(client))[0]["code"] == "succeeded"

    asyncio.run(run())


def test_expired_proposal_cannot_run_even_if_approved(stack: Stack) -> None:
    async def run() -> None:
        async with agent(stack) as client:
            pending, _ = await execute(client)
            await asyncio.to_thread(approve_as("dana"), pending["approval_url"])
            stack.clock.offset = 25 * 3600
            assert (await execute(client))[0]["code"] == "proposal_expired"

    asyncio.run(run())


def test_viewer_and_unknown_ids_are_refused(stack: Stack) -> None:
    async def run() -> None:
        async with agent(stack, "vic") as viewer:
            assert (await execute(viewer))[0]["code"] == "forbidden"
        async with agent(stack) as client:
            assert (await execute(client, "prop_other"))[0]["code"] == "not_found"

    asyncio.run(run())


def test_parallel_calls_give_one_receipt(stack: Stack) -> None:
    async def run() -> None:
        async with agent(stack) as client:
            pending, _ = await execute(client)
            await asyncio.to_thread(approve_as("dana"), pending["approval_url"])
            results = await asyncio.gather(*(execute(client) for _ in range(20)))
            assert len({result["receipt"] for result, _ in results}) == 1

    asyncio.run(run())
