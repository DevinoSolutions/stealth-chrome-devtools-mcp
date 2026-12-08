"""Which element a re-resolve may land on (T-24648).

Resolution takes the FIRST match of a selector. When the page REMOVES the
element a tool resolved (not replaces it), what is first NOW is the next match
of a selector that names several: another element, which the re-run of
``element_resolution.retry_detached`` -- shared by ``click_element`` (T-10034),
``select_option``, ``upload_file`` and ``get_element_state`` (T-23749) -- used to
act on and answer as success. Measured on real Chrome: ``button`` over three
buttons, the first removed between resolution and click, the second was clicked
and the call said ok.

What tells a SUCCESSOR from "the next element" is when it came to be, not what it
looks like or where it sits (the first match is also what the next one becomes
when the first is removed): the page replaces an element with a node it creates
AFTER the resolution (a re-render, ``replaceWith(clone)``), while the next match
was on the page all along. So a run remembers, per selector, the element its
attempt resolved and the document snapshot it came from (``Element.tree``, which
resolving already fetched: no extra round trip), and :func:`keep` refuses a
re-run whose element is IN that snapshot -- and is not the attempt's own element,
which the page may have taken out and put back. A node the snapshot does not
hold is the successor, however the page changed it. The snapshot is searched only
after a departure. An element that carries no snapshot cannot be told, and passes.

A selector that matches ONE element has no next match, but it can still name a
node that was on the page (a hidden panel the page now shows): that is a
different element too, and is refused.

The state is a ``ContextVar`` so the attempts of ``retry_detached`` -- which
resolve through ``element_resolution.resolve_element`` -- need no new parameter,
and it belongs to ONE run: :func:`run` opens it and closes it, so nothing an
earlier call resolved is "the attempt before".
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import TYPE_CHECKING

from nodriver.core import util

from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Generator

    from nodriver import Element, cdp

#: For each selector the run's attempts resolved: the last element, and the
#: document snapshot it came from. ``None`` outside a run, and in one that opted out.
_RESOLVED: contextvars.ContextVar[
    dict[str, tuple[Element, cdp.dom.Node | None]] | None
] = contextvars.ContextVar("element_lineage_resolved", default=None)


@contextlib.contextmanager
def run(*, same_element: bool) -> Generator[None]:
    """One run of ``retry_detached``: remember what its attempts resolve.

    ``same_element=False`` is for a caller that gates its own successor
    (``text_entry``): :func:`keep` then checks nothing.
    """
    token = _RESOLVED.set({} if same_element else None)
    try:
        yield
    finally:
        _RESOLVED.reset(token)


def keep(selector: str, found: Element) -> None:
    """Remember ``found`` as ``selector``'s element; refuse a node already on the page.

    Raises ``ToolError`` BEFORE anything was sent to ``found``: it is raised by
    the resolution, and a re-run only happens while nothing has been sent.
    """
    seen = _RESOLVED.get()
    if seen is None:
        return
    before = seen.get(selector)
    seen[selector] = (found, getattr(found, "tree", None))
    if before is None:
        return
    previous, snapshot = before
    if snapshot is None or found.backend_node_id == previous.backend_node_id:
        return
    if util.filter_recurse(
        snapshot, lambda n: n.backend_node_id == found.backend_node_id
    ):
        raise ToolError(
            f"'{selector}' left the page after it was resolved, and what it "
            "names now is a different element that was already on the page; "
            "nothing was done to it. Query the elements again, or name the one "
            "you mean with a more specific selector"
        )
