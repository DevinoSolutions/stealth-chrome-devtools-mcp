"""The frame a tab's selectors are resolved in (the frame scope).

``element_resolution`` resolves a selector in the DOCUMENT of the tab it is given. A
form that sits in an iframe is not in that document, so a selector for one of its
fields found nothing (an App Store Connect or Newegg sign-in frame). This module is the
one place a resolution is pointed at a frame instead, and ``element_resolution`` is
its only user: every query it makes (``resolve_element``, ``resolve_elements``, the
XPath path) asks :func:`current` first and, inside :func:`within`, asks this module
to run the same query in the frame. Everything above ``element_resolution`` (the
re-resolutions of ``text_entry`` and ``retry_detached``, ``click_element``) then
follows the frame without being told, because the selector it re-resolves is resolved
by the same function.

Only a frame Chrome serves from THIS tab's process needs this: its document is part of
the tab's own DOM tree (``DOM.getDocument`` with ``pierce``), under the frame owner's
``contentDocument``, and ``DOM.querySelector`` takes that document's node id. A frame
served from another process (an out-of-process iframe) is its own CDP target and
nodriver exposes it as its own ``Tab``, which ``element_resolution`` resolves in like
any other; ``frame_reach`` finds those and picks which frame a call is about.

The scope is a context variable keyed by the tab, so a call that is in a frame does not
change what any other call on the same tab resolves, and it needs no cleanup beyond the
``with``.
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import TYPE_CHECKING, Protocol

from nodriver import cdp
from nodriver.core import element as nd_element
from nodriver.core.connection import ProtocolException

if TYPE_CHECKING:
    from collections.abc import Generator, Iterator

    from nodriver import Element, Tab


class Located(Protocol):
    """Where a selector was found: the tab to act through, the frame to resolve in on
    it (``None``: its document) and the element (``frame_reach.Reached``)."""

    @property
    def tab(self) -> Tab: ...
    @property
    def scope(self) -> str | None: ...
    @property
    def element(self) -> Element: ...


#: ``{id(tab): frame id}`` of the frames the running call resolves in. A tab is
#: unhashable (nodriver's ``Connection`` defines ``__eq__`` and no ``__hash__``), so
#: its identity keys the map, as in ``element_resolution``'s document locks.
_SCOPES: contextvars.ContextVar[dict[int, str] | None] = contextvars.ContextVar(
    "frame_scope", default=None
)


@contextlib.contextmanager
def within(tab: Tab, frame_id: str | None) -> Generator[None]:
    """Resolve selectors on ``tab`` in the frame ``frame_id`` of its own process until
    the ``with`` ends; ``None`` leaves the scope as it is."""
    if frame_id is None:
        yield
        return
    token = _SCOPES.set({**(_SCOPES.get() or {}), id(tab): frame_id})
    try:
        yield
    finally:
        _SCOPES.reset(token)


def current(tab: Tab) -> str | None:
    """The frame the running call resolves in on ``tab``, or ``None`` (its document)."""
    return (_SCOPES.get() or {}).get(id(tab))


def _walk(root: cdp.dom.Node, *, frames: bool = True) -> Iterator[cdp.dom.Node]:
    """``root`` and every node below it: children, shadow roots, and (when ``frames``)
    the document of each frame its owners hold (which
    ``nodriver.core.util.filter_recurse`` does not enter). With ``frames`` false the
    walk stays in ``root``'s own document: a frame's owner element is in it, the frame's
    document is not."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(node.children or [])
        stack.extend(node.shadow_roots or [])
        if frames and node.content_document is not None:
            stack.append(node.content_document)


def _document(tree: cdp.dom.Node, frame_id: str) -> cdp.dom.Node | None:
    """The document of frame ``frame_id`` in the pierced ``tree``, or ``None`` when
    that frame is not in it (it navigated away, or is served from another process)."""
    for node in _walk(tree):
        held = node.content_document
        if held is not None and frame_id in (str(node.frame_id), str(held.frame_id)):
            return held
    return None


def _element(tab: Tab, tree: cdp.dom.Node, node_id: cdp.dom.NodeId) -> Element | None:
    for node in _walk(tree):
        if node.node_id == node_id:
            return nd_element.create(node, tab, tree)
    return None


async def _frame(tab: Tab, frame_id: str) -> tuple[cdp.dom.Node, cdp.dom.Node | None]:
    """The tab's pierced tree and the document of ``frame_id`` in it, fetched together
    (the caller holds the tab's document lock, so no other query can reset the node ids
    in between)."""
    tree = await tab.send(cdp.dom.get_document(-1, True))
    return tree, _document(tree, frame_id)


async def query_selector(tab: Tab, selector: str, frame_id: str) -> Element | None:
    """The first element ``selector`` (CSS) matches in the frame, or ``None``."""
    tree, document = await _frame(tab, frame_id)
    if document is None:
        return None
    found = await tab.send(cdp.dom.query_selector(document.node_id, selector.strip()))
    return _element(tab, tree, found) if found else None


async def query_selector_all(tab: Tab, selector: str, frame_id: str) -> list[Element]:
    """Every element ``selector`` (CSS) matches in the frame."""
    tree, document = await _frame(tab, frame_id)
    if document is None:
        return []
    found = await tab.send(
        cdp.dom.query_selector_all(document.node_id, selector.strip())
    )
    elements = (_element(tab, tree, node_id) for node_id in found)
    return [element for element in elements if element is not None]


async def xpath(tab: Tab, expression: str, frame_id: str) -> list[Element]:
    """Every element the XPath ``expression`` matches that is in the frame's document.

    ``DOM.performSearch`` answers for the tab's whole tree, frames included, so its
    results are kept when they are in the frame's OWN document and dropped otherwise:
    a frame nested in this one is another document, and a field in it is reached (and
    its URL read) as that frame's, never as this one's.
    """
    tree, document = await _frame(tab, frame_id)
    if document is None:
        return []
    search_id, count = await tab.send(cdp.dom.perform_search(expression, True))
    try:
        found = (
            await tab.send(cdp.dom.get_search_results(search_id, 0, count))
            if count
            else []
        )
    finally:
        # The search belongs to the document it was taken against: once that is gone
        # there is nothing to discard, and that must not mask the query's outcome.
        with contextlib.suppress(ProtocolException):
            await tab.send(cdp.dom.discard_search_results(search_id))
    inside = {node.node_id for node in _walk(document, frames=False)}
    elements = (_element(tab, tree, node_id) for node_id in found if node_id in inside)
    return [element for element in elements if element is not None]
