"""A provider login keeps the popups of its sealed tab open, then closes them.

A site's "Sign in with Google" very often opens Google in a pop-up window and goes on
by itself when that window reports back. ``login_seal.keep_popups`` is how a provider
login (``login_provider_account``) asks ``tab_open`` NOT to close such a window on
arrival; it stays sealed (no tool can name it), is listed by ``kept_popups``, and is
closed by ``login_close.popups`` (the login's cleanup) before the login ends. The fixtures are
``test_sealed_popup``'s.
"""

from __future__ import annotations

import asyncio

import anyio
import pytest

import test_popup_arming as base
from stealth_chrome_devtools_mcp.embedded import (
    login_close,
    login_flow,
    login_form,
    login_provider_account,
    login_providers,
    login_seal,
    tab_open,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from test_sealed_popup import _clean_seal, sealed_login_tab  # noqa: F401  PERMANENT(an autouse fixture, imported to apply here)

manager, launched = base.manager, base.launched
IID, SEALED, POPUP = base.IID, "T-sealed", "T-popup"
HOME = "https://accounts.example.com/signin"


def keep_all(url: str) -> bool:
    """A login that wants every popup."""
    return True


def only_home(url: str) -> bool:
    """A login that wants a popup only when it opens blank or at ``HOME``."""
    return url in ("", "about:blank") or url.startswith(HOME)


async def test_a_popup_is_kept_open_sealed_and_listed_while_a_login_asks(
    manager, launched
):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID, SEALED, keep_all)
    base.popup_in(browser, POPUP)

    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()

    assert browser.close_requests == []
    assert login_seal.kept_popups(IID, SEALED) == [POPUP]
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
    login_seal.keep_popups(IID, SEALED, keep_all)
    login_seal.stop_keeping(IID, SEALED, keep_all)
    base.popup_in(browser, POPUP)

    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()

    assert browser.close_requests == [POPUP]
    assert login_seal.kept_popups(IID, SEALED) == []
    assert not login_seal.popup_kept(POPUP)


async def test_keeping_is_counted_so_one_login_cannot_end_anothers(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID, SEALED, keep_all)
    login_seal.keep_popups(IID, SEALED, keep_all)
    login_seal.stop_keeping(IID, SEALED, keep_all)
    base.popup_in(browser, POPUP)

    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()

    assert browser.close_requests == []
    assert login_seal.kept_popups(IID, SEALED) == [POPUP]


async def test_close_kept_popups_closes_each_and_releases_the_seal(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID, SEALED, keep_all)
    base.popup_in(browser, POPUP)
    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()

    await login_close.popups(manager, IID, SEALED, 5.0)

    assert browser.close_requests == [POPUP]
    assert login_seal.kept_popups(IID, SEALED) == []
    assert not login_seal.is_sealed(IID, POPUP)


async def test_the_popup_of_a_kept_popup_is_kept_too(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID, SEALED, keep_all)
    base.popup_in(browser, "T-a")
    base.popup_in(browser, "T-b")

    browser._deliver(base.created("T-a", opener=SEALED))
    browser._deliver(base.created("T-b", opener="T-a"))
    await base.settle()

    assert login_seal.kept_popups(IID, SEALED) == ["T-a", "T-b"]
    assert browser.close_requests == []


async def test_the_popup_of_an_ordinary_tab_is_not_kept(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID, SEALED, keep_all)
    base.popup_in(browser, "T-agent-page")
    base.popup_in(browser, POPUP)

    browser._deliver(base.created(POPUP, opener="T-agent-page"))
    await base.settle()

    assert not login_seal.popup_kept(POPUP)
    assert login_seal.kept_popups(IID, SEALED) == []


def test_release_forgets_a_kept_popup():
    login_seal.begin(IID)
    login_seal.seal_tab(IID, SEALED)
    login_seal.keep_popups(IID, SEALED, keep_all)
    assert login_seal.seal_popup(SEALED, "T-1")
    assert login_seal.kept_popups(IID, SEALED) == ["T-1"]
    login_seal.release("T-1")
    assert login_seal.kept_popups(IID, SEALED) == []
    login_seal.stop_keeping(IID, SEALED, keep_all)
    login_seal.end(IID)
    assert not login_seal.any_sealing()


async def test_a_popup_the_login_does_not_want_is_closed_and_counted(manager, launched):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID, SEALED, only_home)
    base.popup_in(browser, "T-ads")
    base.popup_in(browser, POPUP)

    browser._deliver(
        base.created("T-ads", opener=SEALED, url="https://ads.example.net/")
    )
    browser._deliver(base.created(POPUP, opener=SEALED, url=f"{HOME}?x=1"))
    await base.settle()

    assert browser.close_requests == ["T-ads"]
    assert login_seal.kept_popups(IID, SEALED) == [POPUP]
    assert login_seal.refused_popups(IID, SEALED) == 1
    login_seal.stop_keeping(IID, SEALED, only_home)
    assert login_seal.refused_popups(IID, SEALED) == 0


async def test_a_blank_popup_is_kept_for_a_login_that_wants_it_when_blank(
    manager, launched
):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID, SEALED, only_home)
    base.popup_in(browser, POPUP)

    browser._deliver(base.created(POPUP, opener=SEALED, url="about:blank"))
    await base.settle()

    assert browser.close_requests == []
    assert login_seal.kept_popups(IID, SEALED) == [POPUP]
    assert login_seal.refused_popups(IID, SEALED) == 0


SEALED_B, POPUP_B = "T-sealed-b", "T-popup-b"


async def test_a_popup_of_one_login_is_not_kept_for_another(manager, launched):
    """Two logins run in one browser. Only A asked to keep the popups of its tab, so a
    popup B's tab opens is closed as always, and neither kept nor counted for A."""
    browser = await sealed_login_tab(manager, launched)
    login_seal.begin(IID)
    login_seal.seal_tab(IID, SEALED_B)
    tab_open.mark_internal(browser, base.popup_in(browser, SEALED_B))
    login_seal.keep_popups(IID, SEALED, only_home)
    base.popup_in(browser, POPUP)
    base.popup_in(browser, POPUP_B)
    base.popup_in(browser, "T-ads-b")

    browser._deliver(base.created(POPUP, opener=SEALED))
    browser._deliver(base.created(POPUP_B, opener=SEALED_B))
    browser._deliver(
        base.created("T-ads-b", opener=SEALED_B, url="https://ads.example.net/")
    )
    await base.settle()

    assert login_seal.kept_popups(IID, SEALED) == [POPUP]
    assert login_seal.kept_popups(IID, SEALED_B) == []
    assert not login_seal.popup_kept(POPUP_B)
    assert sorted(browser.close_requests) == ["T-ads-b", POPUP_B]
    assert login_seal.refused_popups(IID, SEALED) == 0
    await login_close.popups(manager, IID, SEALED, 5.0)
    assert POPUP in browser.close_requests
    assert POPUP_B in browser.close_requests  # closed on arrival, once
    assert browser.close_requests.count(POPUP_B) == 1


async def test_each_login_keeps_and_counts_only_its_own_tabs_popups(manager, launched):
    """Both logins keep popups, with different wants: B's refused popup is not counted for
    A, and a popup of a popup is the root login's."""
    browser = await sealed_login_tab(manager, launched)
    login_seal.begin(IID)
    login_seal.seal_tab(IID, SEALED_B)
    tab_open.mark_internal(browser, base.popup_in(browser, SEALED_B))
    login_seal.keep_popups(IID, SEALED, only_home)
    login_seal.keep_popups(IID, SEALED_B, only_home)
    for target in (POPUP, "T-ads-b", "T-child-b"):
        base.popup_in(browser, target)

    browser._deliver(base.created(POPUP, opener=SEALED))
    browser._deliver(
        base.created("T-ads-b", opener=SEALED_B, url="https://ads.example.net/")
    )
    browser._deliver(base.created("T-child-b", opener="T-ads-b", url="about:blank"))
    await base.settle()

    assert login_seal.refused_popups(IID, SEALED) == 0
    assert login_seal.refused_popups(IID, SEALED_B) == 1
    assert login_seal.kept_popups(IID, SEALED) == [POPUP]
    assert login_seal.kept_popups(IID, SEALED_B) == ["T-child-b"]
    login_seal.stop_keeping(IID, SEALED_B, only_home)
    assert login_seal.refused_popups(IID, SEALED_B) == 0
    assert login_seal.refused_popups(IID, SEALED) == 0
    assert login_seal.kept_popups(IID, SEALED) == [POPUP]


async def test_the_browser_ending_forgets_every_login_of_it_and_no_other(
    manager, launched
):
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID, SEALED, keep_all)
    login_seal.keep_popups("other-instance", "T-x", keep_all)
    base.popup_in(browser, POPUP)
    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()

    login_seal.release_instance(IID)

    assert login_seal.kept_popups(IID, SEALED) == []
    assert login_seal.refused_popups(IID, SEALED) == 0
    assert ("other-instance", "T-x") in login_seal._keeping
    assert IID not in {key[0] for key in login_seal._keeping}


# ------------------------------------- the popups are closed by the cleanup, bounded


async def _kept_popup(manager, launched):
    """A sealed login tab with one popup kept open for it; the tab and the browser."""
    browser = await sealed_login_tab(manager, launched)
    login_seal.keep_popups(IID, SEALED, keep_all)
    base.popup_in(browser, POPUP)
    browser._deliver(base.created(POPUP, opener=SEALED))
    await base.settle()
    assert login_seal.kept_popups(IID, SEALED) == [POPUP]
    tab = tab_open.find(browser, SEALED)
    tab.browser = browser  # what a real nodriver Tab carries
    return browser, tab


@pytest.fixture
def _cleanup_steps(monkeypatch):
    """The cleanup's own steps for the login TAB (clearing, closing) are not what is
    tested here: they answer at once."""

    async def nothing(*_args, **_kwargs):
        return None

    async def closed(*_args, **_kwargs):
        return True

    monkeypatch.setattr(login_form, "clear_passwords", nothing)
    monkeypatch.setattr(login_flow, "_close_tab", closed)


async def test_the_cleanup_closes_the_popups_of_its_login(
    manager, launched, _cleanup_steps
):
    browser, tab = await _kept_popup(manager, launched)

    assert await login_flow._cleanup(manager, IID, tab) is True

    assert browser.close_requests == [POPUP]
    assert login_seal.kept_popups(IID, SEALED) == []
    assert not login_seal.is_sealed(IID, POPUP)
    assert not login_seal.any_sealing()


async def test_a_cancelled_login_still_has_its_popups_closed_by_the_shielded_cleanup(
    manager, launched, _cleanup_steps
):
    """anyio's scopes are level-triggered: every await of a cancelled login raises again,
    so a close awaited by the login itself never ran. The cleanup is a task of its own."""
    browser, tab = await _kept_popup(manager, launched)

    with anyio.CancelScope() as scope:
        scope.cancel()
        await login_flow._finish(manager, IID, tab)
    await asyncio.gather(*login_flow._CLEANUPS)

    assert browser.close_requests == [POPUP]
    assert login_seal.kept_popups(IID, SEALED) == []
    assert not login_seal.any_sealing()


async def test_a_popup_that_will_not_close_is_bounded_dropped_and_stays_sealed(
    manager, launched, _cleanup_steps, monkeypatch
):
    """A close Chrome never answers holds the cleanup (and the seal) for its budget only;
    the popup is no longer the login's, and it stays sealed as any tab that would not."""
    browser, tab = await _kept_popup(manager, launched)

    async def never(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(login_close, "ask", never)
    monkeypatch.setattr(login_flow, "POPUP_BUDGET_S", 0.2)

    async with asyncio.timeout(5):
        assert await login_flow._cleanup(manager, IID, tab) is True

    assert login_seal.kept_popups(IID, SEALED) == []
    assert not login_seal.popup_kept(POPUP)
    assert login_seal.is_sealed(IID, POPUP)
    assert not login_seal.sealing(IID)


async def test_the_drive_does_not_wait_on_a_popup_close(manager, launched, monkeypatch):
    """The provider login's own call ends when its walk does: a close that never answers
    is the cleanup's, bounded there."""
    browser, tab = await _kept_popup(manager, launched)

    async def hangs(*_args, **_kwargs):
        await asyncio.Event().wait()

    async def walked(*_args, **_kwargs):
        return "needs_user", "nothing to do"

    monkeypatch.setattr(login_close, "ask", hangs)
    monkeypatch.setattr(tab_open, "send", hangs)
    monkeypatch.setattr(login_provider_account, "_go", walked)

    async with asyncio.timeout(2):
        answer = await login_provider_account._drive(
            tab, {"site": "shop.example"}, login_providers.PROVIDERS["google"], IID, "x"
        )

    assert answer == ("needs_user", "nothing to do")
    assert login_seal.kept_popups(IID, SEALED) == [POPUP]  # for the cleanup to close
