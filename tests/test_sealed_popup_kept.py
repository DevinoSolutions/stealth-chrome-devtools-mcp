"""A provider login keeps the popups of its sealed tab open, then closes them.

A site's "Sign in with Google" very often opens Google in a pop-up window and goes on
by itself when that window reports back. ``login_seal.keep_popups`` is how a provider
login (``login_provider_account``) asks ``tab_open`` NOT to close such a window on
arrival; it stays sealed (no tool can name it), is listed by ``kept_popups``, and is
closed by ``tab_open.close_kept_popups`` before the login ends. The fixtures are
``test_sealed_popup``'s.
"""

from __future__ import annotations

import pytest

import test_popup_arming as base
from stealth_chrome_devtools_mcp.embedded import login_seal, tab_open
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from test_sealed_popup import _clean_seal, sealed_login_tab  # noqa: F401  PERMANENT(an autouse fixture, imported to apply here)

manager, launched = base.manager, base.launched
IID, SEALED, POPUP = base.IID, "T-sealed", "T-popup"


async def test_a_popup_is_kept_open_sealed_and_listed_while_a_login_asks(
    manager, launched
):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID)
    base.popup_in(browser, POPUP)

    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()

    assert browser.close_requests == []
    assert login_seal.kept_popups(IID) == [POPUP]
    assert login_seal.popup_kept(POPUP)
    assert login_seal.is_sealed(IID, POPUP)
    with pytest.raises(ToolError):
        login_seal.refuse_if_sealed(
            "execute_script", {"instance_id": IID, "tab_id": POPUP}
        )
    assert POPUP not in [
        str(t.target.target_id) for t in tab_open.visible_tabs(browser)
    ]


async def test_a_popup_is_closed_as_always_when_no_login_asked(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID)
    login_seal.stop_keeping(IID)
    base.popup_in(browser, POPUP)

    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()

    assert browser.close_requests == [POPUP]
    assert login_seal.kept_popups(IID) == []
    assert not login_seal.popup_kept(POPUP)


async def test_keeping_is_counted_so_one_login_cannot_end_anothers(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID)
    login_seal.keep_popups(IID)
    login_seal.stop_keeping(IID)
    base.popup_in(browser, POPUP)

    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()

    assert browser.close_requests == []
    assert login_seal.kept_popups(IID) == [POPUP]


async def test_close_kept_popups_closes_each_and_releases_the_seal(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID)
    base.popup_in(browser, POPUP)
    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()

    await tab_open.close_kept_popups(browser, IID)

    assert browser.close_requests == [POPUP]
    assert login_seal.kept_popups(IID) == []
    assert not login_seal.is_sealed(IID, POPUP)


async def test_the_popup_of_a_kept_popup_is_kept_too(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID)
    base.popup_in(browser, "T-a")
    base.popup_in(browser, "T-b")

    browser._deliver(base.created("T-a", opener=SEALED))
    browser._deliver(base.created("T-b", opener="T-a"))
    await base.settle()

    assert login_seal.kept_popups(IID) == ["T-a", "T-b"]
    assert browser.close_requests == []


async def test_the_popup_of_an_ordinary_tab_is_not_kept(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID)
    base.popup_in(browser, "T-agent-page")
    base.popup_in(browser, POPUP)

    browser._deliver(base.created(POPUP, opener="T-agent-page"))
    await base.settle()

    assert not login_seal.popup_kept(POPUP)
    assert login_seal.kept_popups(IID) == []


def test_release_forgets_a_kept_popup():
    login_seal.begin(IID)
    login_seal.seal_tab(IID, SEALED)
    login_seal.keep_popups(IID)
    assert login_seal.seal_popup(SEALED, "T-1")
    assert login_seal.kept_popups(IID) == ["T-1"]
    login_seal.release("T-1")
    assert login_seal.kept_popups(IID) == []
    login_seal.stop_keeping(IID)
    login_seal.end(IID)
    assert not login_seal.any_sealing()
