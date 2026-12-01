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
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded import login_trace

if TYPE_CHECKING:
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
