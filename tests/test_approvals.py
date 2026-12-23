"""Attacks on the approval page."""

import asyncio

import pytest

from tests.agent import agent, execute
from tests.conftest import Browser, Stack, field_value


def pending_link(stack: Stack, persona: str = "dana") -> str:
    async def run() -> str:
        async with agent(stack, persona) as client:
            result, _ = await execute(client)
            return str(result["approval_url"])

    return asyncio.run(run())


def status(stack: Stack, url: str) -> str:
    return stack.store._by_ref[url.rsplit("/", 1)[1]].status


@pytest.mark.parametrize("other", ["sam", "lee"])
def test_link_sent_to_someone_else_is_useless(stack: Stack, other: str) -> None:
    url = pending_link(stack)
    victim, owner = Browser(other), Browser("dana")
    page = victim.open(url)
    assert page.status_code == 404
    assert "182.00" not in page.text and "Dana" not in page.text
    # Even with the owner's page contents in hand, their own session refuses.
    owner_page = owner.open(url)
    own_link = pending_link(stack, other)
    victim_page = victim.open(own_link)
    stolen = victim.http.post(
        url,
        data={
            "csrf": field_value(victim_page.text, "csrf"),
            "digest": field_value(owner_page.text, "digest"),
            "decision": "approve",
        },
    )
    assert stolen.status_code == 404
    assert status(stack, url) == "awaiting_approval"


def test_wrong_link_looks_the_same_as_someone_elses(stack: Stack) -> None:
    browser = Browser("sam")
    real = browser.open(pending_link(stack))
    fake = browser.open(f"{stack.server}/approvals/made-up")
    assert (real.status_code, real.text) == (fake.status_code, fake.text)


@pytest.mark.parametrize("changes", [{"csrf": "wrong"}, {"csrf": ""}])
def test_forged_form_is_refused(stack: Stack, changes: dict[str, str]) -> None:
    url = pending_link(stack)
    browser = Browser("dana")
    assert browser.decide(browser.open(url), "approve", **changes).status_code == 403
    assert status(stack, url) == "awaiting_approval"


def test_approval_covers_only_what_was_shown(stack: Stack) -> None:
    url = pending_link(stack)
    browser = Browser("dana")
    page = browser.open(url)
    stack.store._by_ref[url.rsplit("/", 1)[1]].amount_minor = 999_900
    browser.decide(page, "approve")
    assert status(stack, url) == "awaiting_approval"


def test_opening_the_page_changes_nothing(stack: Stack) -> None:
    url = pending_link(stack)
    browser = Browser("dana")
    browser.open(url)
    browser.http.get(url, params={"decision": "approve"})
    assert status(stack, url) == "awaiting_approval"


def test_agent_token_cannot_be_used_to_approve(stack: Stack) -> None:
    """An agent holds a bearer token. The approval page must not care."""
    url = pending_link(stack)
    response = Browser("dana").http.post(
        url,
        data={"decision": "approve"},
        headers={"Authorization": "Bearer anything"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith(stack.idp)
    assert status(stack, url) == "awaiting_approval"


def test_page_cannot_be_framed_or_cached(stack: Stack) -> None:
    page = Browser("dana").open(pending_link(stack))
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"


def test_callback_without_a_started_sign_in_is_refused(stack: Stack) -> None:
    response = Browser("dana").http.get(f"{stack.server}/auth/callback?code=x&state=y")
    assert response.status_code == 400
