"""Reaching a field in a frame: which frame a selector is in, and acting in it.

A sign-in form is often an iframe (App Store Connect's ``idmsa.apple.com``, Newegg's
``secure.newegg.com``), and the page's own document holds none of its fields. A call
that takes a ``frame`` argument (``type_text``, ``type_secret``, ``click_element``)
asks :func:`reach` where its selector is. THE RULE, which keeps every call that names no
frame safe:

1. **No ``frame``: the page's own document first, always.** It keeps the whole wait it
   always had (``element_resolution.poll``'s), so a field the page draws late is waited
   for, and a page that has no frame answers exactly as it always did.
2. **A frame is looked in only after the page has had its chance**: when the page's
   document has finished loading (``readyState`` is ``complete``) and still has no match
   :data:`FRAME_GRACE_SECONDS` later. Before that a frame that already holds a match
   (a third party's widget, say) cannot beat a page that is still drawing its own.
3. **Automatically only in a frame of the page's own ORIGIN** (every frame on the way
   down is too): the page's own content. A selector that matches ONLY in a frame of
   another origin is refused, naming the frame(s) (:func:`_another_origin`), and the
   caller passes ``frame=`` to act there, so a third party's frame is never acted in by
   a call that did not ask for it. The frames are found by what Chrome reports and not
   by page script: those of the tab's own process (its frame tree; each is resolved in
   by :mod:`frame_scope`) and those Chrome serves from ANOTHER process (an iframe
   target; nodriver exposes each as its own ``Tab``, so the call is made on that tab).
4. **``frame=`` (a part of the frame's URL): the frames it names, any origin, at once.**
   The page's own document is not asked, and the wait is the same.
5. A selector that matches in more than one frame it may look in is refused, naming
   them, because typing into the wrong one of two sign-in forms is worse than not
   typing.

What it answers with is :class:`Reached`: the tab to act through, and the frame's URL
without query or fragment, which is what an answer and an error may carry (a query can
hold a token).
"""

from __future__ import annotations

import contextlib
import re
import time
from typing import TYPE_CHECKING, NamedTuple
from urllib.parse import urlsplit

from nodriver import cdp
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import element_lineage, frame_scope
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.element_resolution import (
    poll,
    resolve_element,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable

    from nodriver import Element, Tab

    #: ``element_resolution.resolve_element``'s shape, as a caller hands it in.
    Resolve = Callable[..., Awaitable[Element | None]]

#: The longest URL an answer or an error carries.
_URL_CAP = 200
#: How long a page's document must have been ``complete``, with no match, before a frame
#: is looked in for a call that named none. The poll is 0.5 s, so the page is asked
#: about three times first.
FRAME_GRACE_SECONDS = 1.0


class Reached(NamedTuple):
    """Where a selector is: ``tab`` to act through, and the frame it is in.

    ``url`` is ``None`` for the page's own document. ``scope`` is the frame to resolve
    in on ``tab`` when Chrome serves it from the tab's own process
    (:func:`frame_scope.within`), else ``None``: the frame IS ``tab``'s document.
    ``element`` is what the selector resolved to, so a page that has no frame is asked
    once, as it always was.
    """

    tab: Tab
    url: str | None
    scope: str | None
    element: Element


class _Frame(NamedTuple):
    tab: Tab
    frame_id: str
    url: str
    scope: str | None
    #: The frame and every frame on the way down to it are of the page's own origin.
    same_origin: bool


def shown(url: str) -> str:
    """``url`` without userinfo, query or fragment, bounded: the part of a frame's
    address that is safe to say in an answer or an error."""
    parts = urlsplit(url)
    if not parts.netloc:
        return re.split(r"[?#]", url, maxsplit=1)[0][:_URL_CAP]
    host = parts.netloc.rpartition("@")[2]
    return f"{parts.scheme}://{host}{parts.path}"[:_URL_CAP]


def _origin(url: str) -> tuple[str, str | None, int | None]:
    """``url``'s origin as a comparable value: scheme, host and port (the scheme's
    default when none is written). A URL that has no usable port is its own origin."""
    parts = urlsplit(url)
    try:
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        return (parts.scheme, parts.netloc, -1)
    return (parts.scheme, parts.hostname, port)


def _of_origin(url: str, page: tuple[str, str | None, int | None]) -> bool:
    """Whether a frame at ``url`` is of the page's origin. ``about:blank`` and
    ``about:srcdoc`` hold what their creator wrote and inherit its origin."""
    return urlsplit(url).scheme == "about" or _origin(url) == page


def _below(tree: cdp.page.FrameTree) -> list[cdp.page.Frame]:
    """Every frame under ``tree``'s root, in document order, at any depth."""
    frames: list[cdp.page.Frame] = []
    for child in tree.child_frames or []:
        frames.append(child.frame)
        frames.extend(_below(child))
    return frames


async def _iframe_tabs(tab: Tab) -> list[tuple[Tab, cdp.target.TargetInfo]]:
    """Every iframe target the browser has, with the ``Tab`` nodriver exposes it as (the
    same object each time, so the tab's document lock is the same lock)."""
    browser = getattr(tab, "browser", None)
    if browser is None:
        return []
    await browser.update_targets()
    return [
        (t, t.target)
        for t in browser.targets
        if isinstance(t.target, cdp.target.TargetInfo) and t.target.type_ == "iframe"
    ]


async def _frames(tab: Tab) -> list[_Frame]:
    """The frames below ``tab``'s document, at any depth and in any process.

    The tab's own frame tree names the frames of its process; an iframe target whose
    parent is a frame already named belongs to this page (the browser has the iframes
    of every tab), and its own tree names the frames below it in turn. Each frame says
    whether it is of the page's own origin, with every frame above it.
    """
    remote = await _iframe_tabs(tab)
    served = {str(info.target_id) for _, info in remote}
    found: list[_Frame] = []
    known: set[str] = set()
    own: dict[str, bool] = {}  # frame id -> it and every frame above it are the page's
    seen: set[str] = set()
    page: tuple[str, str | None, int | None] | None = None
    #: The tab to read, and the frame that holds it (``None``: the page itself).
    pending: list[tuple[Tab, str | None]] = [(tab, None)]
    while pending:
        owner, parent = pending.pop(0)
        try:
            tree = await owner.send(cdp.page.get_frame_tree())
        except Exception as error:  # noqa: BLE001  PERMANENT(a tab whose frame tree cannot be read has no frames to search; the page's own query raises for a dead connection first)
            debug_logger.log_debug(
                "frame_reach", "_frames", f"no frame tree: {type(error).__name__}"
            )
            continue
        if not isinstance(tree, cdp.page.FrameTree):
            continue
        root = str(tree.frame.id_)
        known.add(root)
        if parent is None:
            page = _origin(str(tree.frame.url))
            own[root] = True
        else:
            own[root] = own.get(parent, False) and _of_origin(
                str(tree.frame.url), page or ("", None, None)
            )
            found.append(_Frame(owner, root, str(tree.frame.url), None, own[root]))
        for frame in _below(tree):
            identity = str(frame.id_)
            known.add(identity)
            own[identity] = own.get(str(frame.parent_id), False) and _of_origin(
                str(frame.url), page or ("", None, None)
            )
            if identity not in served:
                found.append(
                    _Frame(owner, identity, str(frame.url), identity, own[identity])
                )
        for candidate, info in remote:
            target = str(info.target_id)
            if target not in seen and str(info.parent_frame_id) in known:
                seen.add(target)
                pending.append((candidate, str(info.parent_frame_id)))
    return found


async def _match(frame: _Frame, selector: str, resolve: Resolve) -> Element | None:
    """What ``selector`` matches first in ``frame`` now: one locked query, no waiting.
    A frame that went away under the query has no match."""
    try:
        # A probe of every frame is not the call's resolution: only the frame that is
        # chosen is remembered (``element_lineage``), and it is below.
        with (
            element_lineage.run(same_element=False),
            frame_scope.within(frame.tab, frame.scope),
        ):
            return await resolve(frame.tab, selector, timeout=0)
    except ProtocolException as error:
        debug_logger.log_debug(
            "frame_reach", "_match", f"a frame was not read: {type(error).__name__}"
        )
        return None


def _listing(frames: list[_Frame]) -> str:
    return "\n".join(f"  {shown(f.url)}" for f in frames) or "  (none)"


class _Loaded:
    """Whether the page's document has been ``complete`` for :data:`FRAME_GRACE_SECONDS`
    through the probes of one wait."""

    def __init__(self) -> None:
        self._since: float | None = None

    async def past_grace(self, tab: Tab) -> bool:
        try:
            complete = await tab.evaluate("document.readyState") == "complete"
        except Exception as error:  # noqa: BLE001  PERMANENT(a document that cannot be asked, mid-navigation, is not loaded; the page's own query raises for a dead connection)
            debug_logger.log_debug(
                "frame_reach", "_Loaded", f"readyState: {type(error).__name__}"
            )
            complete = False
        if not complete:
            self._since = None
            return False
        now = time.monotonic()
        if self._since is None:
            self._since = now
        return now - self._since >= FRAME_GRACE_SECONDS


async def _hits(
    frames: list[_Frame], selector: str, resolve: Resolve
) -> list[tuple[_Frame, Element]]:
    matched = [(f, await _match(f, selector, resolve)) for f in frames]
    return [(f, element) for f, element in matched if element is not None]


def _another_origin(selector: str, hits: list[tuple[_Frame, Element]]) -> ToolError:
    return ToolError(
        f"{selector!r} is only in a frame of another origin than this page, not in "
        "its own document or in a frame of its origin, so nothing was done; pass "
        "frame= (a part of the frame's URL, query included) to act in it. The frames "
        f"that match:\n{_listing([f for f, _ in hits])}"
    )


async def find(
    tab: Tab,
    selector: str,
    frame: str | None,
    timeout: float | None,  # noqa: ASYNC109  PERMANENT(the one wait, element_resolution.poll's)
    resolve: Resolve = resolve_element,
) -> Reached:
    loaded = _Loaded()

    async def probe() -> Reached | None:
        if frame is None:
            if own := await resolve(tab, selector, timeout=0):
                return Reached(tab, None, None, own)
            if not await loaded.past_grace(tab):
                return None  # the page may still be drawing it: no frame is asked yet
        frames = [f for f in await _frames(tab) if _named(f, frame)]
        # Named, any frame; not named, only the page's own origin, automatically.
        hits = await _hits(
            [f for f in frames if frame is not None or f.same_origin], selector, resolve
        )
        if not hits and frame is None:
            strangers = await _hits(
                [f for f in frames if not f.same_origin], selector, resolve
            )
            if strangers:
                raise _another_origin(selector, strangers)
        if len(hits) > 1:
            raise ToolError(
                f"{selector!r} matches in more than one frame, so nothing was done; "
                "pass frame= (a part of the frame's URL, query included) to pick one. "
                f"The frames that match:\n{_listing([f for f, _ in hits])}"
            )
        if not hits:
            return None
        (at, element) = hits[0]
        element_lineage.keep(selector, element)
        return Reached(at.tab, shown(at.url), at.scope, element)

    found = await poll(probe, timeout)
    if found:
        return found
    if frame is None:
        raise ToolError(f"Element not found: {selector}")
    frames = await _frames(tab)
    if not any(_named(f, frame) for f in frames):
        raise ToolError(
            f"no frame of this page has {frame!r} in its URL, so nothing was done. "
            f"The frames:\n{_listing(frames)}"
        )
    raise ToolError(f"Element not found: {selector} (in the frames named {frame!r})")


def _named(frame: _Frame, wanted: str | None) -> bool:
    return wanted is None or wanted.lower() in frame.url.lower()


@contextlib.asynccontextmanager
async def reach(
    tab: Tab,
    selector: str,
    frame: str | None = None,
    timeout: float | None = None,  # noqa: ASYNC109  PERMANENT(the one wait, element_resolution.poll's)
    resolve: Resolve = resolve_element,
) -> AsyncGenerator[Reached]:
    """Find where ``selector`` is (waiting for it, as an element is waited for) and
    resolve selectors there until the ``async with`` ends.

    Raises ``ToolError``: nothing matches (``Element not found``, as before), the
    selector matches in more than one frame, or ``frame`` names none.

    ``resolve`` is the caller's ``resolve_element``: the one seam an interaction's
    resolution goes through, so a test that replaces it in the caller's namespace
    still sees every resolution the call makes.
    """
    at = await find(tab, selector, frame, timeout, resolve)
    with frame_scope.within(at.tab, at.scope):
        yield at
