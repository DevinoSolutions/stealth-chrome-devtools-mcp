"""Where a captcha widget is in the page's frame tree, at any depth (T-26931).

``captcha_clicker`` used to look only at the top document's own child frames. A
site that puts the provider's frame INSIDE a wrapper iframe of its own (Instagram's
sign-in: a ``/common/referer_frame.php`` frame holds reCAPTCHA Enterprise's anchor
frame) was never clicked. This module finds a provider frame wherever it is and
measures it in the TOP viewport, the one a mouse event is sent in.

**What Chrome says (measured, headless Chrome 158, nothing else enabled).** A frame
is a *local root* when Chrome lists it as an ``iframe`` target (it has a process, or
at least a view, of its own); every other frame is part of its parent's tree:

* ``Page.getFrameTree`` of a tab lists the frames of the tab's own local root, to
  any depth, and none of a target's. ``Target.getTargets`` lists every target with
  its ``parentFrameId``: the parent FRAME's id, which is a target id when the
  parent is a target of its own, so a target's chain climbs target by target to the
  tab's main frame. A frame is the same frame in both lists (a target's id is its
  frame's id).
* ``DOM.getFrameOwner`` and ``DOM.getBoxModel`` answer only in the session of the
  local root that holds the ``<iframe>`` element's document ("Frame with the given
  id does not belong to the target" anywhere else), and the quads are in THAT local
  root's viewport: the tab's quads already hold every in-process wrapper's
  position, border, padding, scroll and CSS scale; a target's quads are in the
  target's own viewport (unscaled, its scroll applied), so its position in the top
  viewport is its ``<iframe>``'s content box, and its scale the border box's quad
  over ``box.width`` (the border box's LAYOUT width) times its parent's.
* ``DOM.getNodeForLocation`` takes DOCUMENT coordinates of the session's own
  document, looks inside every in-process frame, and answers a target's
  ``<iframe>`` element where it meets one. ``Page.getLayoutMetrics`` of a target's
  session gives that document's scroll; its client size is the TOP's, so it is not
  a clip.
* Flattened sessions (``Target.attachToTarget``, ``flatten=True``) answer all of
  the above with no domain enabled in them: none is, because nodriver hands a child
  session's events to the tab's own handlers.

So a widget's chain is: the frames from the top document down to it, each one
measured in the session of the local root holding its parent's document, and
composed upward into the top viewport (``Measurer``). A chain is a run of
in-process frames followed by a run of targets (a frame below a target is a target
or, unseen by ``Page.getFrameTree`` of the tab, in the target's tree: not looked
for, so a provider frame in-process inside a wrapper that is itself out of process
is not found). Clicking checks, through every target of the chain, that its
``<iframe>`` is what is on top at the point (``lands_through``), and a wrapper
that shows only part of itself clips: the checkbox must be inside every
ancestor's content box (``CaptchaHit.clip``).

Nothing here is asked of a page with no provider frame (``provider_frames`` is the
same two calls as ever), and a widget that is a direct child costs the same calls as
before, to the call.
"""

from __future__ import annotations

import weakref
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, TypeVar

from nodriver import cdp
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded.captcha_geometry import Level, Step

_T = TypeVar("_T")

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator, Sequence

    from nodriver import Tab

    from stealth_chrome_devtools_mcp.embedded.captcha_geometry import CaptchaHit

    class Send(Protocol):
        """``captcha_clicker._send``: a command on the tab or on a session."""

        def __call__(
            self,
            tab: Tab,
            command: Generator[dict[str, object], dict[str, object], _T],
            session_id: str | None = None,
            /,
        ) -> Awaitable[_T]: ...

    TargetLister = Callable[[Tab], Awaitable[Sequence[cdp.target.TargetInfo]]]

#: Chrome's answer to a command for a target that no longer exists.
SESSION_GONE = -32001

#: Frames deep a chain is followed: more is a loop in a lying listing.
MAX_DEPTH = 16

#: The object group a scan's remote objects go into, released at the end of it.
OBJECT_GROUP = "stealth-captcha-scan"

#: Called ON the widget's ``<iframe>`` element: does its widget hold a response
#: token yet? Climbs out of shadow roots (Turnstile's is closed, but the element
#: handed in by ``DOM.resolveNode`` is already inside it) and then up a few
#: ancestors to the first one holding a response field, which every provider
#: renders next to its iframe.
SOLVED_JS = r"""
function () {
  let node = this;
  for (let root = node.getRootNode(); root && root.host; root = node.getRootNode()) {
    node = root.host;
  }
  const selector = 'input[name*="response"], textarea[name*="response"]';
  for (let scope = node.parentElement, depth = 0; scope && depth < 5;
       scope = scope.parentElement, depth += 1) {
    const fields = scope.querySelectorAll(selector);
    if (fields.length) {
      return Array.from(fields).some((f) => (f.value || '').length > 0);
    }
  }
  return false;
}
"""


class Unmeasured(Exception):  # noqa: N818  PERMANENT(not an error: a frame that has no box this time, detached or not laid out yet)
    """A frame of the chain could not be measured this time."""


def direct(frame_id: str) -> tuple[Step, ...]:
    """The chain of a frame that is a child of the top document."""
    return (Step(frame_id, None, False),)


async def provider_frames(
    tab: Tab, targets: TargetLister, send: Send, classify: Callable[[str], str | None]
) -> tuple[list[tuple[str, str, str]], dict[str, tuple[Step, ...]], bool]:
    """``(kind, frame_id, url)`` of every provider frame of ``tab``'s page, at any
    depth; each one's chain from the top document (``Step``); and whether any of them
    is out of process.

    *targets* lists the browser's targets (browser-wide, and the only place an
    out-of-process frame shows): a sweep hands every tab ONE shared answer, and a
    scan that knows of no such frame hands none. A target whose chain does not end at
    this tab's main frame (another tab's frame) is not this page's.
    """
    tree = await send(tab, cdp.page.get_frame_tree())
    main = str(tree.frame.id_)
    urls: dict[str, str] = {}
    parents: dict[str, str] = {}
    pending = [tree]
    while pending:
        node = pending.pop()
        for child in node.child_frames or []:
            frame_id = str(child.frame.id_)
            urls[frame_id] = child.frame.url + (child.frame.url_fragment or "")
            parents[frame_id] = str(node.frame.id_)
            pending.append(child)
    own = set(urls)  # the frames of the tab's own tree: not targets
    out_of_process: set[str] = set()
    for info in await targets(tab):
        target_id = str(info.target_id)
        if (
            info.type_ == "iframe"
            and info.parent_frame_id is not None
            and target_id not in own
        ):
            urls[target_id] = info.url
            parents[target_id] = str(info.parent_frame_id)
            out_of_process.add(target_id)
    frames: list[tuple[str, str, str]] = []
    paths: dict[str, tuple[Step, ...]] = {}
    for frame_id, url in urls.items():
        if (kind := classify(url)) is None:
            continue
        if (chain := _chain(frame_id, main, parents, out_of_process)) is None:
            continue
        frames.append((kind, frame_id, url))
        paths[frame_id] = chain
    return frames, paths, any(step.target for path in paths.values() for step in path)


def _chain(
    frame_id: str, main: str, parents: dict[str, str], targets: set[str]
) -> tuple[Step, ...] | None:
    """The frames from *main*'s child down to *frame_id*, or None when it does not
    descend from *main*."""
    chain: list[str] = []
    here = frame_id
    while here != main:
        parent = parents.get(here)
        if parent is None or len(chain) >= MAX_DEPTH:
            return None
        chain.append(here)
        here = parent
    chain.reverse()
    return tuple(
        Step(
            frame,
            # the target holding the document of this frame's parent (None: the tab)
            parents[frame] if parents[frame] in targets else None,
            frame in targets,
        )
        for frame in chain
    )


@dataclass(eq=False)
class Sessions:
    """The flattened sessions attached for one tab: one per target, once."""

    ids: dict[str, str] = field(default_factory=dict)

    async def get(self, tab: Tab, target_id: str, send: Send) -> str:
        if (known := self.ids.get(target_id)) is None:
            session = await send(
                tab,
                cdp.target.attach_to_target(
                    cdp.target.TargetID(target_id), flatten=True
                ),
            )
            known = self.ids[target_id] = str(session)
        return known

    def forget(self, session_id: str) -> None:
        """A session Chrome says is gone: attach anew next time."""
        for target_id in [t for t, s in self.ids.items() if s == session_id]:
            del self.ids[target_id]


#: Per tab, by ``id`` (a ``Tab`` is not hashable): its session book, gone with the tab.
_BOOKS: dict[int, tuple[weakref.ref[Tab], Sessions]] = {}


def sessions_of(tab: Tab) -> Sessions:
    key = id(tab)
    held = _BOOKS.get(key)
    if held is not None and held[0]() is tab:
        return held[1]

    def gone(ref: weakref.ref[Tab]) -> None:
        if (current := _BOOKS.get(key)) is not None and current[0] is ref:
            del _BOOKS[key]

    book = Sessions()
    _BOOKS[key] = (weakref.ref(tab, gone), book)
    return book


@dataclass(frozen=True)
class Placed:
    """Where one provider frame is, in the top viewport, and what a hit test needs."""

    x: float
    y: float
    width: float
    height: float
    scale: float
    #: What the top document's own hit test must answer: the ``<iframe>`` of the first
    #: frame of the chain that is a target (the frame's own when none is).
    owner: int
    #: The frame's own ``<iframe>`` element, and the session (None: the tab's) it lives
    #: in, for ``solved``.
    iframe: int
    session: str | None
    levels: tuple[Level, ...]
    clip: tuple[float, float, float, float] | None


@dataclass(frozen=True)
class _Box:
    """One frame of a chain, measured: its content box in the top viewport, the scale
    of its document there, and its ``<iframe>`` element (in *session*)."""

    x: float
    y: float
    width: float
    height: float
    scale: float
    owner: int
    session: str | None


class Measurer:
    """Measures chains of frames for one scan of one tab, each frame once."""

    def __init__(self, tab: Tab, send: Send) -> None:
        self.tab = tab
        self.send = send
        self._boxes: dict[str, _Box] = {}
        self._failed: set[str] = set()
        self._sessions: dict[str, str] = {}
        #: Sessions a ``solved`` ran in (to release their object group).
        self.resolved_in: set[str] = set()

    async def place(self, steps: Sequence[Step]) -> Placed:
        """Where the last frame of *steps* is. Raises ``Unmeasured`` when a frame of
        the chain has no box (detached, ``display: none``, not laid out yet) or cannot
        be asked (its target went)."""
        boxes = [await self._measure(step) for step in steps]
        *above, last = boxes
        first_target = next(
            (b for s, b in zip(steps, boxes, strict=True) if s.target), last
        )
        levels = tuple(
            Level(
                self._sessions[step.frame_id],
                box.x,
                box.y,
                box.scale,
                below.owner,
            )
            for step, box, below in zip(steps, boxes, boxes[1:], strict=False)
            if step.target
        )
        clip = None
        if above:
            clip = (
                max(b.x for b in above),
                max(b.y for b in above),
                min(b.x + b.width for b in above),
                min(b.y + b.height for b in above),
            )
        return Placed(
            last.x,
            last.y,
            last.width,
            last.height,
            last.scale,
            first_target.owner,
            last.owner,
            last.session,
            levels,
            clip,
        )

    async def _measure(self, step: Step) -> _Box:
        if step.frame_id in self._failed:
            raise Unmeasured
        if (known := self._boxes.get(step.frame_id)) is not None:
            return known
        try:
            box = await self._ask(step)
        except ProtocolException as err:
            # Detached since the listing, or not laid out yet (Chrome: "Could not
            # compute box model"), or its wrapper's target is gone: this frame only,
            # this scan only.
            self._failed.add(step.frame_id)
            if err.code == SESSION_GONE and step.owner_root is not None:
                sessions_of(self.tab).forget(self._sessions.get(step.owner_root, ""))
            raise Unmeasured from err
        self._boxes[step.frame_id] = box
        return box

    async def _ask(self, step: Step) -> _Box:
        session: str | None = None
        ox = oy = 0.0
        scale = 1.0
        if step.owner_root is not None:
            holder = self._boxes[step.owner_root]  # an ancestor: measured before it
            session = await sessions_of(self.tab).get(
                self.tab, step.owner_root, self.send
            )
            self._sessions[step.owner_root] = session
            ox, oy, scale = holder.x, holder.y, holder.scale
        owner, _ = await self.send(
            self.tab, cdp.dom.get_frame_owner(cdp.page.FrameId(step.frame_id)), session
        )
        model = await self.send(
            self.tab, cdp.dom.get_box_model(backend_node_id=owner), session
        )
        xs, ys = model.content[0::2], model.content[1::2]
        bxs = model.border[0::2]
        border = max(bxs) - min(bxs)
        return _Box(
            ox + scale * min(xs),
            oy + scale * min(ys),
            scale * (max(xs) - min(xs)),
            scale * (max(ys) - min(ys)),
            scale * border / model.width if model.width > 0 and border > 0 else scale,
            int(owner),
            session,
        )

    async def solved(self, placed: Placed) -> bool:
        """Whether the widget of *placed* holds a response token: ``SOLVED_JS``, run
        on its ``<iframe>`` in the session that element lives in. Raises
        ``Unmeasured`` when that session (a wrapper's) cannot answer."""
        if placed.session is not None:
            self.resolved_in.add(placed.session)
        try:
            remote = await self.send(
                self.tab,
                cdp.dom.resolve_node(
                    backend_node_id=cdp.dom.BackendNodeId(placed.iframe),
                    object_group=OBJECT_GROUP,
                ),
                placed.session,
            )
            if remote.object_id is None:
                return False
            answer, thrown = await self.send(
                self.tab,
                cdp.runtime.call_function_on(
                    SOLVED_JS,
                    object_id=remote.object_id,
                    return_by_value=True,
                    silent=True,
                ),
                placed.session,
            )
        except ProtocolException as err:
            if placed.session is None:
                raise  # the TAB's own session ending is the caller's to read
            # A wrapper's target went (or was replaced) since it was measured: this
            # widget, this scan. Only the tab's own session ending means the tab is.
            if err.code == SESSION_GONE:
                sessions_of(self.tab).forget(placed.session)
            raise Unmeasured from err
        return thrown is None and answer.value is True

    async def release(self) -> None:
        """Release the scan's object group: the tab's, as ever, and every other
        session a ``solved`` resolved in (one that is gone has nothing to release)."""
        await self.send(self.tab, cdp.runtime.release_object_group(OBJECT_GROUP))
        for session in self.resolved_in:
            try:
                await self.send(
                    self.tab, cdp.runtime.release_object_group(OBJECT_GROUP), session
                )
            except ProtocolException:
                sessions_of(self.tab).forget(session)


#: What a frame may differ by between two measurements of the same place: layout
#: rounds, so equal boxes are not always bit-equal.
_SAME_PX = 0.5
_SAME_SCALE = 0.001


async def unmoved(tab: Tab, send: Send, hit: CaptchaHit) -> bool:
    """Whether every wrapper of *hit*'s chain that is a target of its own is still
    where the click point was worked out. ``lands_through`` asks each wrapper's
    session at the point's place in the wrapper's document, from where the scan put
    the wrapper: a wrapper that has moved since (the page scrolled, a banner pushed
    it down, a page moving it as the mouse comes) still answers its ``<iframe>`` on top
    there, and the press would land on the wrapper's own page. So the whole chain is
    measured again, and nothing is pressed unless every box, scale and offset of it
    (the widget's own, so a wrapper's scroll too) is what the point came from."""
    if not hit.levels:
        return True  # the top document's hit test alone answers (the clicker's)
    try:
        now = await Measurer(tab, send).place(hit.steps)
    except Unmeasured:
        return False
    if len(now.levels) != len(hit.levels):
        return False
    return all(
        a.session == b.session
        and a.owner == b.owner
        and abs(a.x - b.x) <= _SAME_PX
        and abs(a.y - b.y) <= _SAME_PX
        and abs(a.scale - b.scale) <= _SAME_SCALE
        for a, b in zip(now.levels, hit.levels, strict=True)
    ) and (
        abs(now.x - hit.iframe_x) <= _SAME_PX
        and abs(now.y - hit.iframe_y) <= _SAME_PX
        and abs(now.width - hit.iframe_width) <= _SAME_PX
        and abs(now.height - hit.iframe_height) <= _SAME_PX
        and abs(now.scale - hit.scale) <= _SAME_SCALE
    )


async def lands_through(
    tab: Tab, send: Send, hit: CaptchaHit, cx: float, cy: float
) -> bool:
    """Whether a click at top-viewport point ``(cx, cy)`` also reaches *hit*'s
    widget through every wrapper of its chain that is a target of its own: in each
    one's session, at the point in its document, what is on top must be the next
    ``<iframe>`` down (the top document's own hit test is the clicker's)."""
    for level in hit.levels:
        if level.scale <= 0:
            return False
        try:
            view = (await send(tab, cdp.page.get_layout_metrics(), level.session))[4]
            node, frame_id, _ = await send(
                tab,
                cdp.dom.get_node_for_location(
                    x=round((cx - level.x) / level.scale + view.page_x),
                    y=round((cy - level.y) / level.scale + view.page_y),
                ),
                level.session,
            )
        except ProtocolException as err:  # "No node found at given location"
            if err.code == SESSION_GONE:
                sessions_of(tab).forget(level.session)
            return False
        if int(node) != level.owner and str(frame_id) != hit.frame_id:
            return False
    return True
