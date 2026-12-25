"""Closing the login's own tab, and knowing whether it is closed.

The sealed tab of a login (:func:`login_flow.sealed`) is closed at the end of it, and
the caller is told whether it is known closed: a tab that is not stays sealed and hidden
(``login_seal``) and the answer says so. What "closed" means is the browser's own target
list, read fresh, and nothing else:

* **A tab the browser no longer lists is closed**, whatever any call said on the way. A
  close that raised (``Target.closeTarget`` answering "No target with given id found", a
  step after a close failing) is a close that already happened when the list says so,
  and a login must not tell a person its tab "could not be closed" when it is gone.
* **A tab Chrome took the close of is waited for**, up to :data:`WAIT_S`: a page that is
  slow to unload leaves its target listed for a moment after ``closeTarget``, and asking
  again only draws the same "No target" answer. The wait is a poll of the list.
* **A tab the browser still lists is not closed**, and neither is one whose list could
  not be read: a real failure is never turned into a success. Each failing call is
  logged.

* **A pop-up a provider login kept** (:func:`popups`) is closed the same way, before the
  login's own tab, by the cleanup (bounded by its caller). It is then no longer the
  login's, whatever the close did: one that would not close stays sealed (it was sealed
  when it opened), as any tab that would not.

A leaf: it knows the browser, the tab's target and the browser manager's ``close_tab``.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import login_seal, tab_close, tab_open
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from nodriver import Browser, Tab

    from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager

#: How long a tab Chrome took the close of may stay listed before it counts as not
#: closed for this attempt (all attempts together stay under ``login_flow``'s budget).
WAIT_S = 3.0
POLL_S = 0.2


def _warn(where: str, what: str) -> None:
    debug_logger.log_warning("login_close", where, what)


async def is_open(browser: Browser, target: str) -> bool:
    """Whether Chrome still lists ``target`` (read fresh, not from a cache)."""
    await tab_open.update_targets(browser)
    return tab_open.find(browser, target) is not None


async def gone(browser: Browser, target: str) -> bool:
    """Whether ``target`` is closed: this backend closed the browser (T-25399: its tabs
    with it), or a fresh listing no longer has it. ``False`` when the listing could not
    be read: that proves nothing."""
    if tab_open.is_closed(browser):
        return True
    try:
        return not await is_open(browser, target)
    except Exception as error:  # noqa: BLE001  PERMANENT(a listing that fails is not proof of a closed tab; the attempt goes on and is reported by its caller)
        _warn("gone", f"the target list was not read ({type(error).__name__})")
        return False


async def gone_within(browser: Browser, target: str, seconds: float) -> bool:
    """Poll :func:`gone` until it is true or ``seconds`` have passed."""
    deadline = time.monotonic() + seconds
    while True:
        if await gone(browser, target):
            return True
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(POLL_S)


async def ask(
    browser_manager: BrowserManager,
    instance_id: str,
    browser: Browser | None,
    target: object,
) -> bool:
    """Ask Chrome to close ``target``; ``True`` when it took the request (or said the
    tab is already gone), ``False`` when it refused or could not be asked. Never raises:
    what became of the tab is read from the list, not from this."""
    try:
        if await browser_manager.close_tab(instance_id, str(target)):
            return True
    except Exception as error:  # noqa: BLE001  PERMANENT(a close that raised may still have closed the tab: the list decides, the failure is logged)
        _warn("ask", f"closing the tab failed ({type(error).__name__})")
    if browser is None:
        return False
    try:
        await tab_open.send(browser, cdp.target.close_target, target)
    except Exception as error:  # noqa: BLE001  PERMANENT(see above)
        if tab_close.is_already_gone(error):
            return True  # the state the close wanted: the list below confirms it
        _warn("ask", f"closing the tab failed ({type(error).__name__})")
        return False
    return True


async def close(
    browser_manager: BrowserManager,
    instance_id: str,
    tab: Tab,
    attempts: int,
    retry_s: float,
) -> bool:
    """Close ``tab`` and check it is gone, ``attempts`` times (the module doc): ``True``
    only when the browser's own listing no longer has it."""
    browser = await browser_manager.get_browser(instance_id)
    target = tab.target.target_id
    for attempt in range(attempts):
        if browser is not None and await gone(browser, str(target)):
            return True
        if (
            await ask(browser_manager, instance_id, browser, target)
            and browser is not None
            and await gone_within(browser, str(target), WAIT_S)
        ):
            return True
        if attempt < attempts - 1:
            await asyncio.sleep(retry_s)
    return False


async def popups(
    browser_manager: BrowserManager, instance_id: str, opener: str, budget_s: float
) -> None:
    """Close the pop-ups kept open for the login of the tab ``opener``
    (:func:`login_seal.keep_popups`), each after the guard has let it run (a popup
    closed before that left its opener inside ``window.open`` for good, T-19366), and
    release the seal of those the browser no longer lists, all within ``budget_s``.
    Whatever happens, even a cancellation, the budget or a failure, the login stops
    owning them (:func:`login_seal.drop_kept`); one that is still listed stays sealed.
    Never raises: the login's own tab is closed next."""
    if not login_seal.kept_popups(instance_id, opener):
        return
    try:
        async with asyncio.timeout(budget_s):
            browser = await browser_manager.get_browser(instance_id)
            for target in login_seal.kept_popups(instance_id, opener):
                await login_seal.wait_popup_released(
                    target, tab_open.POPUP_RELEASE_WAIT_SECONDS
                )
                if browser is not None and (
                    await gone(browser, target)
                    or (
                        await ask(browser_manager, instance_id, browser, target)
                        and await gone_within(browser, target, WAIT_S)
                    )
                ):
                    login_seal.release(target)
    except TimeoutError:
        _warn("popups", f"closing the pop-ups took over {budget_s:g} s")
    except Exception as error:  # noqa: BLE001  PERMANENT(cleanup runs every step; a pop-up that stayed open stays sealed)
        _warn("popups", f"closing the pop-ups failed ({type(error).__name__})")
    finally:
        login_seal.drop_kept(instance_id, opener)
