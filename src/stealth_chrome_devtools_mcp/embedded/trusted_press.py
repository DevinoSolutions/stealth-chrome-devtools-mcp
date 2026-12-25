"""A press that only a real click can make: the coordinate click, with no fallback.

``click_element`` clicks with CDP mouse input (``click_target.click``) and, for an
element that has no point to aim at, falls back to the page's own ``el.click()``
(``click_target.synthetic_click``). The two are not the same press to a page: input
from the browser is **trusted** (``event.isTrusted``) and gives the page the user
activation a pop-up needs, while a script's ``el.click()`` is neither, and a provider's
own pages and a site's "Sign in with ..." button may ignore it.

A provider login (:mod:`login_provider_account`) presses a site's button, a chooser's
account row and a consent button, and each must be a click a person could have made.
So it uses THIS function, which is ``click_element``'s own sequence (scroll the element
into view, :func:`click_target.aim` where the click would land, then
:func:`click_target.click` there) WITHOUT the synthetic fallback: an element nothing
could click is not pressed, and the caller is told so. There is no second way to aim
or to send input here; both are ``click_target``'s.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import click_target
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from nodriver import Tab
    from nodriver.core.element import Element

#: How long the page is given to lay out after the element was scrolled into view
#: (``click_element`` waits the same before it aims).
SETTLE_S = 0.4


async def press(
    tab: Tab, element: Element, what: str, ledger: click_target.InputSent
) -> bool:
    """Click ``element`` (named ``what`` in a message) with the one coordinate click.

    ``True`` once the click was sent; ``False`` when the page says the element has left
    its document, with no input sent. Raises ``ToolError`` when no real click could
    reach it (it has no box, is hidden, covered or disabled, as
    :func:`click_target.reason` says) before any input, or when the click failed
    (``click_target.click``), possibly after input was sent: *ledger* says which
    (:class:`click_target.InputSent`), and a click that may have been delivered is
    never repeated.
    """
    # An element a caller described from a page-side object has no tree, and nodriver's
    # ``get_position`` (the click's point) reads its parent: ``update`` sets both.
    await element.update()
    await element.scroll_into_view()
    await asyncio.sleep(SETTLE_S)
    facts = await click_target.aim(element, what)
    if not click_target.connectivity(facts.get("connected"), what):
        return False
    why = click_target.reason(facts)
    if why is not None:
        raise ToolError(f"{what} cannot be clicked: {why}")
    await click_target.click(tab, element, what, facts, ledger)
    return True
