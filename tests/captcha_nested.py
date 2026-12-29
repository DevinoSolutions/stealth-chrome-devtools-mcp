"""A page whose iframes nest, answering the CDP a captcha scan sends, with no browser.

``CaptchaTab`` (``tests/test_captcha_clicker.py``) holds every iframe as a direct
child of the page. This one holds a TREE of them, and answers the way Chrome does
for one (each answer below was measured, headless Chrome 158, and is written up in
``captcha_frames``' docstring):

* a frame is a *local root* (``target=True``: Chrome lists it as an ``iframe``
  target, and a flattened session on it answers for its own document) or lives in
  its parent's process, in the parent's tree;
* ``DOM.getFrameOwner`` and ``DOM.getBoxModel`` answer only in the session of the
  local root that holds the owner ``<iframe>``'s document (anything else is "Frame
  with the given id does not belong to the target"), and the quads are in THAT
  root's viewport: not the top page's, whatever the nesting;
* ``DOM.getNodeForLocation`` takes DOCUMENT coordinates (the viewport point plus
  that root's scroll), looks inside every frame of the root's own process and stops
  at the ``<iframe>`` element of one that is a local root of its own.

What a press would reach is worked out from the same tree, apart from the
product's geometry (``landing``), so a click that was composed wrongly lands on the
wrong frame here instead of passing because both sides share a mistake.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nodriver.core.connection import ProtocolException

from test_captcha_clicker import (
    PAGE_WORLD,
    VIEWPORT,
    CaptchaTab,
    _frame_json,
)

NOT_OURS = "Frame with the given id does not belong to the target."
NO_NODE = "No node found at given location"


@dataclass
class Nested:
    """One ``<iframe>`` of the page. ``x``/``y``/``width``/``height`` are its
    border box in its PARENT document's coordinates (its layout size, unscaled)."""

    frame_id: str
    parent: str
    url: str
    x: float = 0.0
    y: float = 0.0
    width: float = 300.0
    height: float = 150.0
    border: float = 0.0
    padding: float = 0.0
    scale: float = 1.0
    target: bool = False
    #: Its OWN document's scroll.
    scroll: tuple[float, float] = (0.0, 0.0)
    #: What its checkbox element reads (None: the frame's script throws).
    checkbox: str | None = None
    solved: bool = False
    box_error: str | None = None

    @property
    def inset(self) -> float:
        return self.border + self.padding


class NestedTab(CaptchaTab):
    """A page of nested iframes (``nodes``), answering a scan's CDP."""

    def __init__(self, *nodes: Nested, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.nodes = list(nodes)
        #: ``(document frame id, x, y, width, height)`` in that document's viewport:
        #: an element of the page over whatever is under it.
        self.overlays: list[tuple[str, float, float, float, float]] = []
        #: What each press reached, by frame id (or ``"overlay"``).
        self.landed: list[str] = []

    # -- the tree ------------------------------------------------------------

    def node(self, frame_id: str) -> Nested:
        return next(n for n in self.nodes if n.frame_id == frame_id)

    def root_of(self, frame_id: str) -> str | None:
        """The target whose process holds *frame_id*'s document (None: the page's)."""
        if frame_id == self.main:
            return None
        found = self.node(frame_id)
        return found.frame_id if found.target else self.root_of(found.parent)

    def _scroll_of(self, doc: str) -> tuple[float, float]:
        return self.scroll if doc == self.main else self.node(doc).scroll

    def _content_map(
        self, frame_id: str, root: str | None
    ) -> tuple[float, float, float]:
        """Where *frame_id*'s document viewport sits in *root*'s viewport:
        ``(x, y, scale)``."""
        if frame_id == (root or self.main):
            return 0.0, 0.0, 1.0
        found = self.node(frame_id)
        px, py, ps = self._content_map(found.parent, root)
        sx, sy = self._scroll_of(found.parent)
        cx = found.x - sx + found.scale * found.inset
        cy = found.y - sy + found.scale * found.inset
        return px + ps * cx, py + ps * cy, ps * found.scale

    def _children(self, doc: str) -> list[Nested]:
        return [n for n in self.nodes if n.parent == doc]

    def _local_tree(
        self, frame_id: str, url: str, parent: str | None
    ) -> dict[str, Any]:
        out: dict[str, Any] = {"frame": _frame_json(frame_id, url, parent)}
        kids = [
            self._local_tree(n.frame_id, n.url, frame_id)
            for n in self._children(frame_id)
            if not n.target
        ]
        if kids:
            out["childFrames"] = kids
        return out

    # -- what a point reaches -------------------------------------------------

    def _extent(self, doc: str) -> tuple[float, float]:
        if doc == self.main:
            return VIEWPORT
        found = self.node(doc)
        return (
            found.width - 2 * found.inset,
            found.height - 2 * found.inset,
        )

    def _hit(self, doc: str, vx: float, vy: float, *, press: bool) -> tuple[Any, str]:
        """What is at viewport point (*vx*, *vy*) of *doc*, looking only inside its
        process: ``(node id, the frame it is in)``, or for a *press* the frame (or
        ``"overlay"``) that would receive it."""
        for index, (frame, x, y, w, h) in reversed(list(enumerate(self.overlays))):
            if frame == doc and x <= vx <= x + w and y <= vy <= y + h:
                return (9000 + index, "overlay" if press else doc)
        sx, sy = self._scroll_of(doc)
        for child in reversed(self._children(doc)):
            ex, ey = child.x - sx, child.y - sy
            w, h = child.width * child.scale, child.height * child.scale
            if not (ex <= vx <= ex + w and ey <= vy <= ey + h):
                continue
            owner = 1000 + self.nodes.index(child)
            inside = (
                (vx - ex) / child.scale - child.inset,
                (vy - ey) / child.scale - child.inset,
            )
            cw, ch = self._extent(child.frame_id)
            if not (0 <= inside[0] <= cw and 0 <= inside[1] <= ch):
                return (owner, doc)  # its own border
            if child.target and not press:
                return (owner, doc)  # one session's answer stops at the <iframe>
            return self._hit(child.frame_id, *inside, press=press)
        return (8000, doc)  # the document's own body

    def landing(self, x: float, y: float) -> str:
        """The frame (or ``"overlay"``) a press at the page's viewport point reaches."""
        return self._hit(self.main, x, y, press=True)[1]

    # -- the CDP ---------------------------------------------------------------

    def _session_root(self) -> str | None:
        return None if self.session is None else str(self.session).removeprefix("S-")

    def _owner_node(self, frame_id: str) -> int:
        return 1000 + self.nodes.index(self.node(frame_id))

    def _reply(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        root = self._session_root()
        if method == "Page.getFrameTree":
            if root is None:
                return {
                    "frameTree": self._local_tree(self.main, "https://site.test/", None)
                }
            parent = self.node(root).parent
            return {"frameTree": self._local_tree(root, self.node(root).url, parent)}
        if method == "Target.getTargets":
            infos = [
                {
                    "targetId": self.main,
                    "type": "page",
                    "title": "site",
                    "url": "https://site.test/",
                    "attached": True,
                    "canAccessOpener": False,
                    "browserContextId": "C",
                }
            ]
            infos.extend(
                {
                    "targetId": n.frame_id,
                    "type": "iframe",
                    "title": n.url,
                    "url": n.url,
                    "attached": False,
                    "canAccessOpener": False,
                    "browserContextId": "C",
                    "parentFrameId": n.parent,
                }
                for n in self.nodes
                if n.target
            )
            return {"targetInfos": infos}
        if method == "Target.attachToTarget":
            assert params["flatten"] is True
            if not self.node(params["targetId"]).target:
                raise ProtocolException({"code": -32602, "message": "No target"})
            return {"sessionId": f"S-{params['targetId']}"}
        if method == "Page.getLayoutMetrics":
            scroll = self._scroll_of(self.main if root is None else root)
            reply = super()._reply(method, params)
            for key in ("cssVisualViewport", "cssLayoutViewport"):
                reply[key] = {**reply[key], "pageX": scroll[0], "pageY": scroll[1]}
            return reply
        if method == "DOM.getFrameOwner":
            target = self.node(params["frameId"])
            if self.root_of(target.parent) != root:
                raise ProtocolException({"code": -32000, "message": NOT_OURS})
            return {"backendNodeId": self._owner_node(target.frame_id)}
        if method == "DOM.getBoxModel":
            target = self.nodes[params["backendNodeId"] - 1000]
            if self.root_of(target.parent) != root:
                raise ProtocolException({"code": -32000, "message": NOT_OURS})
            if target.box_error:
                raise ProtocolException({"code": -32000, "message": target.box_error})
            ox, oy, scale = self._content_map(target.parent, root)
            sx, sy = self._scroll_of(target.parent)
            left = ox + scale * (target.x - sx)
            top = oy + scale * (target.y - sy)
            full = scale * target.scale
            cl = left + full * target.inset
            ct = top + full * target.inset
            cw = full * (target.width - 2 * target.inset)
            ch = full * (target.height - 2 * target.inset)

            def quad(x: float, y: float, w: float, h: float) -> list[float]:
                return [x, y, x + w, y, x + w, y + h, x, y + h]

            border = quad(left, top, full * target.width, full * target.height)
            return {
                "model": {
                    "content": quad(cl, ct, cw, ch),
                    "padding": border,
                    "border": border,
                    "margin": border,
                    "width": target.width,
                    "height": target.height,
                }
            }
        if method == "DOM.getNodeForLocation":
            doc = self.main if root is None else root
            sx, sy = self._scroll_of(doc)
            vx, vy = params["x"] - sx, params["y"] - sy
            width, height = self._extent(doc)
            if not (0 <= vx <= width and 0 <= vy <= height):
                raise ProtocolException({"code": -32000, "message": NO_NODE})
            node, frame = self._hit(doc, vx, vy, press=False)
            return {"backendNodeId": node, "frameId": frame}
        if method == "DOM.resolveNode":
            target = self.nodes[params["backendNodeId"] - 1000]
            if self.root_of(target.parent) != root:
                raise ProtocolException({"code": -32000, "message": NOT_OURS})
            return {
                "object": {
                    "type": "object",
                    "subtype": "node",
                    "className": "HTMLIFrameElement",
                    "description": "iframe",
                    "objectId": f"obj-{int(params['backendNodeId'])}",
                }
            }
        if method == "Runtime.callFunctionOn":
            target = self.nodes[int(params["objectId"].removeprefix("obj-")) - 1000]
            return {"result": {"type": "boolean", "value": target.solved}}
        if method == "Page.createIsolatedWorld":
            if params["frameId"] not in {n.frame_id for n in self.nodes}:
                return {"executionContextId": PAGE_WORLD}  # the page's main frame
            target = self.node(params["frameId"])
            if self.root_of(target.frame_id) != root:
                raise ProtocolException(
                    {"code": -32000, "message": "No frame for given id found"}
                )
            return {"executionContextId": 700 + self.nodes.index(target)}
        if method == "Runtime.evaluate" and params["contextId"] != PAGE_WORLD:
            if "stealth-captcha" in str(params["expression"]):
                return super()._reply(method, params)
            target = self.nodes[params["contextId"] - 700]
            if target.checkbox is None:
                return {
                    "result": {"type": "object", "subtype": "error"},
                    "exceptionDetails": {
                        "exceptionId": 1,
                        "text": "Uncaught",
                        "lineNumber": 0,
                        "columnNumber": 0,
                    },
                }
            return {"result": {"type": "string", "value": target.checkbox}}
        if method == "Input.dispatchMouseEvent" and params["type"] == "mousePressed":
            self.landed.append(self.landing(params["x"], params["y"]))
        return super()._reply(method, params)
