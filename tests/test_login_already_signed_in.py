"""A signed-in profile answers ``already_logged_in`` before a sign-in link is followed.

amazon.ca, 2026-12-23: the clone was signed in and the home page greeted the person with
an "Account" link; the walk ranked that link as a way in, followed it, followed "Login &
security" and typed on ``/ap/signin`` (a password re-entry page). The walk only looks
for a way in, so ``login_session.already`` asks the other question first, on positive
evidence: a sign-out control (Amazon keeps its own in a menu with no box until a hover),
no usable field, and no offer to sign in.

The wiring is pinned without a browser (``_find_form`` opens ``https://<site>/``, which
a loopback test site cannot serve); what the browser READS is pinned against real Chrome
on local pages in ``test_login_session_chrome.py``.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    login_discover,
    login_flow,
    login_session,
)

ENTRY = {"site": "amazon.ca", "hosts": ["www.amazon.ca"], "username": "u"}
HOSTS = ["www.amazon.ca"]
NO_FIELDS = {"username": False, "password": False, "otp": False}
HELLO = {
    "index": 0,
    "text": "Hello, Sam Account",
    "label": "",
    "title": "",
    "href": None,
}
SIGN_OUT = {
    "text": "Sign Out",
    "label": "",
    "title": "",
    "href": "https://www.amazon.ca/gp/flex/sign-out.html?action=sign-out",
}


def _allowed(url):
    return url.startswith("https://www.amazon.ca/")


# ------------------------------------------------------------- the wiring


class _Walked(Exception):  # noqa: N818  PERMANENT(a test's tripwire, not an error)
    """The walk ran: a link was about to be followed."""


async def test_a_home_that_shows_a_session_ends_the_login_before_the_walk(monkeypatch):
    walked = []

    async def already(ops, home):
        return (login_session.SIGNED_IN if home == "https://amazon.ca/" else None), ops

    async def discover(*_args):
        walked.append(1)
        raise _Walked

    monkeypatch.setattr(login_session, "already", already)
    monkeypatch.setattr(login_discover, "discover", discover)
    answer = await login_flow._find_form(None, dict(ENTRY), HOSTS)
    assert answer == ("already_logged_in", login_session.SIGNED_IN)
    assert walked == []


async def test_a_home_that_shows_no_session_is_walked_as_before(monkeypatch):
    async def already(ops, _home):
        return None, ops

    async def discover(_ops, home, _trusted, _budget):
        return f"walked from {home}"

    monkeypatch.setattr(login_session, "already", already)
    monkeypatch.setattr(login_discover, "discover", discover)
    answer = await login_flow._find_form(None, dict(ENTRY), HOSTS)
    assert answer[0] == "needs_user"
    assert "walked from https://amazon.ca/" in answer[1]


# ------------------------------------------------------------- one reading


def test_a_sign_out_control_and_no_field_and_no_offer_is_a_session():
    assert login_session.signed(NO_FIELDS, [HELLO], [SIGN_OUT], _allowed)


def test_an_account_link_alone_is_not_a_session():
    """A signed-out page can show "Account" too: nothing says a session is there."""
    assert not login_session.signed(NO_FIELDS, [HELLO], [], _allowed)


def test_a_visible_offer_to_sign_in_is_not_a_session_whatever_else_is_there():
    offer = {"index": 1, "text": "Sign in", "label": "", "title": "", "href": None}
    assert not login_session.signed(NO_FIELDS, [HELLO, offer], [SIGN_OUT], _allowed)


def test_a_switch_accounts_link_is_no_offer_on_a_page_with_a_way_out():
    switch = {
        "index": 1,
        "text": "Switch Accounts",
        "label": "",
        "title": "",
        "href": "https://www.amazon.ca/ap/signin?switch_account=picker",
    }
    assert login_session.signed(NO_FIELDS, [HELLO, switch], [SIGN_OUT], _allowed)


@pytest.mark.parametrize("kind", ["username", "password", "otp"])
def test_a_page_with_a_field_is_never_a_session(kind):
    assert not login_session.signed(
        {**NO_FIELDS, kind: True}, [HELLO], [SIGN_OUT], _allowed
    )


def test_a_sign_out_on_a_host_the_login_does_not_allow_is_not_evidence():
    elsewhere = {**SIGN_OUT, "href": "https://ads.example.net/account/sign-out"}
    assert not login_session.signed(NO_FIELDS, [HELLO], [elsewhere], _allowed)


async def test_the_walk_after_a_home_with_no_session_does_not_load_it_again():
    """The home page was loaded to be read; the walk that follows starts from it."""
    loads = []

    async def navigate(url):
        loads.append(url)

    ops = login_discover.Ops(
        None, navigate, None, lambda _u: True, lambda _u: None, lambda _s: None
    )
    walk = login_session._loaded(ops, "https://amazon.ca/")
    assert await walk.navigate("https://amazon.ca/") is None
    assert loads == []  # skipped once
    await walk.navigate("https://amazon.ca/")
    await walk.navigate("https://amazon.ca/ap/signin")
    assert loads == ["https://amazon.ca/", "https://amazon.ca/ap/signin"]
