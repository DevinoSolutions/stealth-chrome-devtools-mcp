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

import asyncio
import time
from types import SimpleNamespace

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    login_discover,
    login_flow,
    login_form,
    login_home,
    login_session,
    login_signout,
    page_natives,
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


async def test_a_login_url_with_no_form_asks_its_own_origin_not_https_on_the_host(
    monkeypatch,
):
    """The bed's ``reauth`` case: the entry's login URL is a signed-in home page with no
    form, on an origin that is not ``https`` on the default port. A real site's walk
    starts from its ``https`` root (``login_home.walk_root``); the bed says its own root
    through that one seam, and the look at "the home page" must then go to THAT root, or
    it opens a page the site never served and a signed-in profile reads as ``no_form``."""
    monkeypatch.setenv("STEALTH_MCP_VAULT_ALLOW_HTTP_LOOPBACK", "1")
    asked = []

    async def navigate(_tab, _url):
        return None

    async def wait_for(*_args, **_kwargs):
        return NO_FIELDS, "http://127.0.0.1:4344/"

    async def no_form(*_args):
        return "needs_user", "no form"

    async def already(ops, home):
        asked.append(home)
        return login_session.SIGNED_IN, ops

    monkeypatch.setattr(login_home, "walk_root", login_home.root)
    monkeypatch.setattr(login_flow, "_navigate", navigate)
    monkeypatch.setattr(login_flow, "_wait_for", wait_for)
    monkeypatch.setattr(login_flow, "_no_form", no_form)
    monkeypatch.setattr(login_session, "already", already)
    entry = {**ENTRY, "login_url": "http://127.0.0.1:4344/signin"}
    answer = await login_flow._find_form(None, entry, ["127.0.0.1"])
    assert answer == ("already_logged_in", login_session.SIGNED_IN)
    assert asked == ["http://127.0.0.1:4344/"]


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


# ------------------------------------------- a hidden "sign in" is an offer (M3)

HIDDEN_SIGN_IN = {"text": "Sign in", "label": "", "title": "", "href": "/signin"}
SWITCH = {
    "text": "Switch Accounts",
    "label": "",
    "title": "",
    "href": "https://www.amazon.ca/ap/signin?switch_account=picker",
}
HELP = {
    "text": "Need help? Learn how to sign in to your account and recover your password",
    "label": "",
    "title": "",
    "href": "https://www.amazon.ca/help/sign-in",
}


def test_a_closed_menu_holding_both_sign_in_and_sign_out_is_not_a_session():
    """A signed-out header's template: both are in the DOM, neither has a box."""
    assert not login_session.signed(
        NO_FIELDS, [HELLO], [SIGN_OUT], _allowed, [SIGN_OUT, HIDDEN_SIGN_IN]
    )


def test_hidden_switch_accounts_on_a_page_with_a_way_out_is_still_a_session():
    """The amazon.ca signed-in page: its hidden menu holds Switch Accounts and Sign Out."""
    assert login_session.signed(
        NO_FIELDS, [HELLO], [SIGN_OUT], _allowed, [SWITCH, SIGN_OUT]
    )


def test_a_long_help_sentence_that_mentions_signing_in_is_content_not_an_offer():
    assert login_session.signed(
        NO_FIELDS, [HELLO], [SIGN_OUT], _allowed, [SIGN_OUT, HELP]
    )


# ------------------------------------------- an anchor that cannot be parsed (M1)


@pytest.mark.parametrize("href", ["http://[", "https://[::1", "http://[bad]/logout"])
def test_an_anchor_whose_href_cannot_be_parsed_is_not_a_sign_out(href):
    row = {"text": "Sign Out", "label": "", "title": "", "href": href}
    assert login_signout.has_sign_out([row]) is False
    assert login_signout.has_sign_out([row], _allowed) is False


def test_one_unparseable_anchor_does_not_hide_the_others():
    bad = {"text": "Sign Out", "label": "", "title": "", "href": "http://["}
    assert login_signout.has_sign_out([bad, SIGN_OUT], _allowed) is True
    assert login_session.signed(NO_FIELDS, [HELLO], [bad, SIGN_OUT], _allowed)


# ------------------------------------------- the one way a page is read (M2)


class _Tab:
    """``send`` answers from a script: the frame tree, then each evaluation."""

    def __init__(self, *replies):
        self.replies = list(replies)

    async def send(self, _command, **_kwargs):
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _tree():
    return SimpleNamespace(frame=SimpleNamespace(id_="F"))


def _no_context():
    from nodriver.core.connection import ProtocolException

    return ProtocolException(
        {"code": -32000, "message": "Cannot find context with specified id"}
    )


@pytest.fixture
def _worlds(monkeypatch):
    async def world(_tab, _frame):
        return 1

    monkeypatch.setattr(login_form, "_world", world)
    monkeypatch.setattr(login_form, "CONTEXT_RETRY_S", 0)

    async def never(*_args, **_kwargs):
        raise AssertionError("a page was read outside login_form._evaluate")

    monkeypatch.setattr(page_natives, "run_in_world", never)


async def test_anchors_survive_a_navigation_between_the_world_and_the_read(_worlds):
    """Chrome -32000 "context with specified id": the world is asked for again."""
    answer = SimpleNamespace(value=[SIGN_OUT, "not a row"])
    tab = _Tab(_tree(), _no_context(), (answer, None))
    assert await login_session.anchors(tab) == [SIGN_OUT]


async def test_anchors_of_a_page_with_no_world_are_none(_worlds):
    tab = _Tab(_tree(), *[_no_context() for _ in range(login_form.CONTEXT_TRIES)])
    assert await login_session.anchors(tab) == []


def test_the_sign_outs_are_the_anchors_that_say_so():
    assert login_session.sign_outs([HELLO, SIGN_OUT, HIDDEN_SIGN_IN]) == [SIGN_OUT]


# ------------------------------------------- the look is part of the walk's budget (L3)


async def test_the_walk_gets_the_budget_the_look_at_the_home_page_left(monkeypatch):
    """``already`` loads and reads the home page BEFORE the walk: its time is the walk's
    to give up, or a slow site could pass the login's whole budget after the password."""
    spent = []

    async def already(ops, _home):
        await asyncio.sleep(0.3)
        return None, ops

    async def discover(_ops, _home, _trusted, budget):
        spent.append(budget)
        return "nothing"

    monkeypatch.setattr(login_session, "already", already)
    monkeypatch.setattr(login_discover, "discover", discover)
    await login_flow._find_form(None, dict(ENTRY), HOSTS)
    assert spent[0] < login_discover.SITE_BUDGET_S - 0.25
    assert spent[0] > login_discover.SITE_BUDGET_S - 5.0


def test_a_walk_is_never_left_with_nothing():
    long_ago = time.monotonic() - 1000.0
    assert login_session.remaining(25.0, long_ago) == login_session.WALK_FLOOR_S
    assert login_session.remaining(25.0, time.monotonic()) == pytest.approx(
        25.0, abs=0.5
    )
