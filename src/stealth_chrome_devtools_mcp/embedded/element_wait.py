"""Waiting for an element to be in a state: ``wait_for_element``'s body.

The wait is :func:`frame_reach.locate`'s (the one rule every tool that takes a selector
follows: the page for the whole wait, then the frames once, ``frame=`` at once), and
what is waited for besides the element existing is the ``accept`` it is given: visible,
holding a text. ``dom_handler.wait_for_element`` is a delegation to :func:`wait`; it
moved here when the frame argument would have put ``dom_handler.py`` over its budget.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import frame_reach
from stealth_chrome_devtools_mcp.embedded.element_resolution import (
    node_is_visible,
    resolve_element,
)

if TYPE_CHECKING:
    from nodriver import Element, Tab


#: What a probe of an element that is being replaced or has gone raises: "not yet", as
#: it always was, never a failure of the wait.
_NOT_YET = (AttributeError, RuntimeError, ConnectionError)


async def wait(  # noqa: PLR0913  PERMANENT(function interface)
    tab: Tab,
    selector: str,
    timeout_ms: float,
    visible: bool,
    text_content: str | None,
    frame: str | None = None,
) -> bool | dict[str, object]:
    """``True`` when an element matching ``selector`` (visible, holding
    ``text_content``, as asked) is there within ``timeout_ms``, else ``False``; for an
    element in a frame ``{"found": True, "frame_url": ...}``. A selector only a frame
    of another origin has is refused, naming it, as for every tool
    (``frame_reach.locate``)."""

    async def probe(tab: Tab, selector: str, **_options: object) -> Element | None:
        # ``timeout=0``: ``locate``'s poll is the wait (F-884, ``element_resolution``).
        try:
            return await resolve_element(tab, selector, timeout=0)
        except _NOT_YET:
            return None

    async def accept(at: frame_reach.Reached) -> bool:
        try:
            if visible and not await node_is_visible(at.element, f"'{selector}'"):
                # Not visible, or gone since it was resolved: wait on. A read that
                # FAILED raises (``node_is_visible``), it never satisfies the wait.
                return False
            held = at.element.text_all if text_content else ""
        except _NOT_YET:
            return False
        return not text_content or text_content in held

    at = await frame_reach.locate(
        tab, selector, frame, timeout_ms / 1000, probe, accept=accept
    )
    if at is None:
        return False
    return True if at.url is None else {"found": True, "frame_url": at.url}
