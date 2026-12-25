"""A sign-in page that has settled with nothing on it (T-22231).

A clean profile's first load of some sign-in pages is an error page that only sets the
cookie the page needs (Newegg's SSO, measured); the second load shows the form.
``login_flow`` loads such a page again, but only after the form wait ran out: 15 s
spent on a page that was never going to change, once, for every new user.

:func:`empty` is the earlier signal: the main document has been the current one for
:data:`SETTLE_S`, shows no form (the caller checks) and holds no frame, so there is
nothing still on its way (a sign-in form in an iframe is the commonest "no input on the
top document" case, and it is given the whole wait). Generic: it knows no site and no
URL, and outside a login it is never true, so the wait stays as long as it was.

A page still loading when it is called empty is loaded again, and the second wait is
whatever is left of the first one's budget (never less than ``RELOAD_WAIT_S``), so a
slow page that would have shown its form inside the old wait still does.

The same signal answers a second question (:func:`late_password`): a form with a
username and no password yet is either an identifier-first page or a one-form page
still drawing its password field. Pressing Enter on the second posts the username
alone (the site answers with an error, or a lockout counts it). Nothing on the page
says which it is until it has had :data:`SETTLE_S`, so a username is not submitted
alone before the document is that old; a password field that shows up inside the wait
turns the page into the one-form kind. An identifier-first page costs the rest of
that window (a few seconds) once per login.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import login_trace

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nodriver import Tab

#: How long the main document must have been current, with no form and no frame,
#: before the page is called settled.
SETTLE_S = 3.0


async def empty(tab: Tab) -> bool:
    """``True`` when the current document is older than :data:`SETTLE_S` and holds no
    frame. Read from the browser's frame tree, never from page script."""
    since = login_trace.since_load()
    if since is None or since[0] < SETTLE_S * 1000:
        return False
    tree = await tab.send(cdp.page.get_frame_tree())
    return not tree.child_frames


def said(waited_s: float) -> str:
    """The trace's own words for why the page was loaded again early."""
    return (
        f"the first page had settled with no form and no frame after "
        f"{int(waited_s * 1000)} ms, so it is loaded again now instead of waiting "
        f"for it"
    )


async def late_password(
    tab: Tab,
    state: dict[str, bool],
    hosts: list[str],
    wait_for: Callable[
        [Tab, float, Callable[[dict[str, bool], str], bool], list[str]],
        Awaitable[tuple[dict[str, bool], str]],
    ],
    at: Callable[[str], None],
) -> dict[str, bool]:
    """``state``, or the later reading that shows the password (or one-time code) field
    a young page was still drawing. ``state`` as it is when it already shows one, when
    the document is older than :data:`SETTLE_S` (or this is no login), or when none
    appears by then. ``wait_for`` is ``login_flow._wait_for``: it polls a condition,
    it does not sleep for a time."""
    since = login_trace.since_load()
    if state["password"] or state["otp"] or since is None:
        return state
    left = SETTLE_S - since[0] / 1000
    if left <= 0:
        return state
    at("waiting for a password field the page may still be drawing")
    later, _url = await wait_for(
        tab, left, lambda seen, _u: bool(seen["password"] or seen["otp"]), hosts
    )
    return later if later["password"] or later["otp"] else state
