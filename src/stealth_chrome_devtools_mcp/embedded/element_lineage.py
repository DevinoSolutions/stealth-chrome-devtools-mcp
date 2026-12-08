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
AFTER the resolution (``replaceWith(clone)``), while the next match was on the
page all along. So a run remembers, per selector, the element its attempt
resolved and the document snapshot it came from (``Element.tree``, which
resolving already fetched: no extra round trip), and :func:`keep` refuses a
re-run whose element is IN that snapshot -- and is not the attempt's own element,
which the page may have taken out and put back. The snapshot is searched only
after a departure. An element that carries no snapshot cannot be told, and passes.

What is and is NOT caught, in plain words. Caught: the page removes the element
and the NEXT match, which was already there, becomes the first. NOT caught: a
page that removes the element by RE-RENDERING the list (an ``innerHTML`` /
``outerHTML`` swap, a keyed remount, virtualized rows unmounting during a click's
scroll and settle) creates the next match as a NEW node too, so it is not in the
snapshot, looks like a successor, and the tool still acts on a different element
(pinned as a known limit in ``tests/test_e2e_reresolve_identity.py``, not as a
guarantee). Telling that apart would take a look-alike test, which would refuse
the legitimate replacement whose label changed; it is deliberately not done.
Also not caught: a node the page creates between the resolution and the
departure, and a successor in another frame (``filter_recurse`` does not enter a
frame's document).

A selector that matches ONE element has no next match, but it can still name a
node that was on the page (a hidden panel the page now shows): that is a
different element too, and is refused.

One document, as far as it can be told. Backend node ids count per renderer
process, so after a navigation to another process a node of the NEW document can
carry an id the OLD snapshot also holds. The snapshot therefore carries an
identity (:func:`_document`: its root node's backend id and the ORIGIN of its
URL, both fields of the ``Node`` already fetched, no round trip; the origin and
not the whole URL so that a ``pushState`` route change is still one document),
and the old snapshot is NOT searched for an element of a document of another
origin, or of a new document whose root differs in the same process. What it
cannot tell apart: a same-origin process swap (a COOP change, a reload after the
renderer was killed) whose root id collides, and opaque URLs (``about:``,
``data:``), which map to equal identities; there the old snapshot is still
searched and a call can be refused wrongly (never acted on wrongly). Whether the
id collision happens in real Chrome was not observed (see the CHANGELOG); the
guard is pinned hermetically.
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from nodriver.core import util

from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Generator

    from nodriver import Element, cdp

#: For each key the run's attempts resolved (a selector, or a text for the text
#: path): the last element, and the document snapshot it came from. ``None``
#: outside a run, and in one that opted out.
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


def _document(snapshot: object) -> tuple[object, object]:
    """Which document a snapshot is of: its root's backend id and its URL's origin."""
    url = getattr(snapshot, "document_url", None)
    origin = urlsplit(url)[:2] if isinstance(url, str) else None
    return getattr(snapshot, "backend_node_id", None), origin


def keep(selector: str, found: Element) -> None:
    """Remember ``found`` as ``selector``'s element; refuse a node already on the page.

    ``selector`` is the key the caller resolved by (the text path passes its text).
    Raises ``ToolError`` BEFORE anything was sent to ``found``: it is raised by
    the resolution, and a re-run only happens while nothing has been sent.
    """
    seen = _RESOLVED.get()
    if seen is None:
        return
    before = seen.get(selector)
    now = getattr(found, "tree", None)
    seen[selector] = (found, now)
    if before is None:
        return
    previous, snapshot = before
    if snapshot is None or found.backend_node_id == previous.backend_node_id:
        return
    if now is not None and _document(now) != _document(snapshot):
        return
    if util.filter_recurse(
        snapshot, lambda n: n.backend_node_id == found.backend_node_id
    ):
        raise ToolError(
            f"'{selector}' no longer names the element this call resolved: it "
            "now names a different element that was already on the page; "
            "nothing was done to it. Query the elements again, or name the one "
            "you mean with a more specific selector"
        )
