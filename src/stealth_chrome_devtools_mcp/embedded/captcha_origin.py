"""Whose page a press went to, after it (a review, 2026-12-25).

``captcha_checkbox.landed_safely`` asks, right after it presses a box in the page,
whether the press went to something that was not there at the last check. Before this
module the answer was "a frame or a control is where it went": a box whose own widget
opens its challenge frame or a dialog over itself, which is what such a box does, read
as swapped and its whole page was banned. What a press may not reach is a page of
ANOTHER origin (a victim's frame, signed in as the user), so that is the only finding:
a frame whose origin is not the page's and which is not a captcha provider's
(``is_provider``, the clicker's own ``classify`` of the frame's URL), told from the page
script's view (a frame it cannot enter) and from Chrome's (through every shadow root:
the frames the box holds, the document of the node under the press, the frame that node
owns). A dialog, a button or a frame of the page's own origin is not one, and neither
is anything that cannot be asked.

What this cannot tell apart: a first-party widget that loads its challenge from a
third party's host that ``classify`` does not know looks exactly like a swapped-in
frame, and so does a frame the box's page opened over the box on purpose to take the
press. The first is a false ``unsafe`` (one press, then the page's origin is not
clicked again); the second is the finding. Same-origin content cannot be told from a
swap, and is not one: the page's own script can already do whatever a press on its own
content would.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast
from urllib.parse import urljoin, urlsplit

from nodriver import cdp

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nodriver import Tab


def origin_of(url: str) -> tuple[str, str, int | None] | None:
    """``(scheme, host, port)`` of an http(s) *url* with the default port filled in,
    else ``None``: ``about:blank``, ``data:`` and a sandboxed ``srcdoc`` are nobody's
    own origin."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    return (parts.scheme, parts.hostname.lower(), port)


def foreign(
    src: str, page_origin: str, is_provider: Callable[[str], object] | None
) -> bool:
    """Whether a frame loaded from *src* is a page of another origin than the one the
    box is on and is not one of the captcha providers' (``is_provider``, the clicker's
    own ``classify``): the only kind of thing a press may not land on."""
    if is_provider is not None and is_provider(src):
        return False
    if not src:  # a frame the page could not enter and that has no address: opaque
        return True
    mine = origin_of(page_origin)
    return mine is None or origin_of(urljoin(f"{page_origin}/", src)) != mine


async def frame_origins(
    tab: Tab, send: Callable[..., Awaitable[object]]
) -> tuple[str, dict[str, tuple[str, str]]]:
    """``(the top frame's origin, {frame id: (url, origin)})`` of the tab, as Chrome
    names them (an opaque origin is ``://`` or ``null``)."""
    tree = cast("cdp.page.FrameTree", await send(tab, cdp.page.get_frame_tree()))
    found: dict[str, tuple[str, str]] = {}
    stack = [tree]
    while stack:
        node = stack.pop()
        found[str(node.frame.id_)] = (node.frame.url, node.frame.security_origin or "")
        stack.extend(node.child_frames or [])
    return found[str(tree.frame.id_)][1], found


async def foreign_frame_at(  # noqa: PLR0913  PERMANENT(what was pressed and how to ask)
    tab: Tab,
    inside: list[cdp.dom.Node],
    located: cdp.dom.BackendNodeId,
    located_frame: cdp.page.FrameId,
    send: Callable[..., Awaitable[object]],
    is_provider: Callable[[str], object] | None,
) -> bool:
    """Whether, after a press, a frame of ANOTHER origin than the page's (and not a
    captcha provider's) is where it went, as Chrome sees it through every shadow root:
    a frame the box now holds, the document the node under the press is in, or the
    frame that node owns. The box's own widget opening its challenge or a dialog over
    itself is none of these. Not told: the frame is not in the tab's frame tree."""
    # the frames the box holds now (a frame owner element carries its child's id)
    asked: list[str] = [str(n.frame_id) for n in inside if n.frame_id is not None]
    if any(n.node_name.upper() in ("OBJECT", "EMBED") for n in inside[1:]):
        return True
    asked.append(str(located_frame))
    if all(n.backend_node_id != located for n in inside):
        node = cast(
            "cdp.dom.Node",
            await send(tab, cdp.dom.describe_node(backend_node_id=located)),
        )
        if node.node_name.upper() in ("OBJECT", "EMBED"):
            return True
        if node.frame_id is not None:
            asked.append(str(node.frame_id))
    top, frames = await frame_origins(tab, send)
    for frame_id in asked:
        if frame_id not in frames:
            continue
        url, origin = frames[frame_id]
        if origin != top and not (is_provider is not None and is_provider(url)):
            return True
    return False


__all__ = ["foreign", "foreign_frame_at", "frame_origins", "origin_of"]
