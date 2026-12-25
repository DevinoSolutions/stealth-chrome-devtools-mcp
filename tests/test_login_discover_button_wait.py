"""A walk after a provider's button (``Ops.found``) keeps reading a page while it is
still being drawn, and gives a read that never answers up (T-22231, provider logins).

No browser: the scripted web of ``test_login_discover``. A page that shows its controls
one after the other (a single-page app) has no fixed time, so a walk that reads it once,
or for a fixed few seconds, or leaves it for the first sign-in link it shows, misses the
button that comes a moment later. The rules are the walk's: the button is read the same
way at every poll (``login_form.link_records``), and a page is left for a link only once
it has shown the same controls for ``DRAW_S``.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    login_discover,
    login_flow,
    login_form,
    vault_site,
)
from test_login_discover import (  # noqa: F401  PERMANENT(web is a fixture pytest finds in this module)
    HOME,
    SIGN_IN,
    anchor,
    link,
    web,
)

SITE = "amazon.ca"
BUTTON = "Sign in with Google"
ELSEWHERE = {"links": []}


@pytest.fixture
def scripted(web, monkeypatch):  # noqa: F811  PERMANENT(a fixture argument shadows its import)
    """The scripted web of ``test_login_discover`` (``make(pages)``), with short times in
    the walk's own proportions: a page is read for ``WAIT_S``, and a link waits
    ``DRAW_S`` for the page to stop changing. Set after the web's own, which are shorter."""
    monkeypatch.setattr(login_discover, "WAIT_S", 0.3)
    monkeypatch.setattr(login_discover, "DRAW_S", 0.25)
    monkeypatch.setattr(login_discover, "DRAW_MAX_S", 3.0)
    monkeypatch.setattr(login_discover, "POLL_S", 0.02)
    return web


def drawn_after(*steps):
    """A page whose controls are ``steps`` = ``[(seconds after the first read, record)]``
    drawn one after the other."""
    began = []

    def links():
        began.append(time.monotonic()) if not began else None
        waited = time.monotonic() - began[0]
        return [record for after, record in steps if waited >= after]

    return links


async def walk(site, budget=10.0):
    scope = vault_site.DiscoveryHosts(SITE)
    ops = login_flow.ops(None, scope, HOME, SITE)

    async def has_button(tab):
        records = await login_form.link_records(tab)
        return any(BUTTON in str(record.get("text")) for record in records)

    return await login_discover.discover(
        ops._replace(found=has_button), HOME, scope, budget
    )


def reached(found):
    assert isinstance(found, login_discover.Found), found
    return found.url


async def test_a_button_drawn_a_moment_after_the_first_read_is_found(scripted):
    page = drawn_after((0, link("Terms", None, 0)), (0.12, link(BUTTON, None, 1)))
    site = scripted({HOME: {"links": page}})
    assert reached(await walk(site)) == HOME


async def test_a_page_still_drawing_past_the_usual_wait_is_read_until_it_stops(
    scripted,
):
    """Controls appear every 0.1 s for 0.9 s, the button last: past ``WAIT_S``."""
    steps = [(i * 0.1, link(f"Item {i}", None, i)) for i in range(9)]
    steps.append((0.9, link(BUTTON, None, 9)))
    site = scripted({HOME: {"links": drawn_after(*steps)}})
    assert reached(await walk(site)) == HOME


async def test_a_link_is_not_followed_before_the_page_has_stopped_changing(scripted):
    """The site's own sign-in page shows a "Sign in" link at once and its provider
    button 0.12 s later: leaving by the link at the first read misses the button."""
    page = drawn_after((0, anchor("Sign in", SIGN_IN)), (0.12, link(BUTTON, None, 1)))
    site = scripted({HOME: {"links": page}, SIGN_IN: ELSEWHERE})
    assert reached(await walk(site)) == HOME
    assert site.visits == [HOME], "the link was followed before the page was drawn"


async def test_a_page_that_is_done_is_left_by_its_link(scripted):
    """Waiting for a button that never comes costs ``DRAW_S``, not the walk."""
    site = scripted(
        {
            HOME: {"links": [anchor("Sign in", SIGN_IN)]},
            SIGN_IN: {"links": [link(BUTTON, None, 0)]},
        }
    )
    began = time.monotonic()
    assert reached(await walk(site)) == SIGN_IN
    assert time.monotonic() - began < 2


async def test_a_page_that_shows_nothing_is_read_for_the_usual_wait_and_no_longer(
    scripted,
):
    site = scripted({HOME: {"links": []}})
    began = time.monotonic()
    found = await walk(site)
    assert found == login_discover.NO_FORM
    assert time.monotonic() - began < 2


async def test_a_page_that_never_stops_changing_is_given_up(scripted, monkeypatch):
    monkeypatch.setattr(login_discover, "DRAW_MAX_S", 0.8)
    counter = []

    def ticking():
        counter.append(1)
        return [link(f"Tick {len(counter)}", None, 0)]

    site = scripted({HOME: {"links": ticking}})
    began = time.monotonic()
    assert await walk(site) == login_discover.NO_FORM
    assert time.monotonic() - began < 3


async def test_a_poll_whose_read_never_answers_is_given_up(scripted, monkeypatch):
    """One CDP read has no bound of its own; it must not hold the walk until its
    budget (the first read of the controls here never returns)."""
    monkeypatch.setattr(login_discover, "READ_S", 0.15)
    site = scripted({HOME: {"links": [link(BUTTON, None, 0)]}})
    real, calls = site.records, []

    async def hangs_once(tab):
        calls.append(1)
        if len(calls) == 1:
            await asyncio.Event().wait()
        return await real(tab)

    monkeypatch.setattr(login_form, "link_records", hangs_once)
    assert reached(await walk(site, budget=3.0)) == HOME
