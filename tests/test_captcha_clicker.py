"""The captcha auto-click engine and its three tools, with no browser and no network.

``scan`` finds widgets through CDP (``Target.getTargets`` / ``Page.getFrameTree``,
then ``DOM.getFrameOwner`` + ``DOM.getBoxModel``), so the double here,
:class:`CaptchaTab`, answers those commands with the JSON Chrome sends and lets
nodriver's OWN command generators parse it: a reply shape nodriver cannot read
fails here exactly as it would against Chrome. The real widgets, in a real
browser, are ``tests/test_captcha_integration.py``'s.
"""

from __future__ import annotations

import asyncio
import math
import time
from types import GeneratorType
from typing import Any

import pytest
from nodriver.core.connection import ProtocolException

from captcha_timeline import assert_one_quick_retry
from fakes import FakeBrowser, FakeBrowserManager, FakeTab, fake_instance
from stealth_chrome_devtools_mcp.embedded import captcha_clicker, page_natives, tab_open
from stealth_chrome_devtools_mcp.embedded.captcha_clicker import (
    CHALLENGE,
    FIRST_CLICK_AGE,
    RETRY_AFTER,
    CaptchaMonitor,
    classify,
    scan,
)
from stealth_chrome_devtools_mcp.embedded.captcha_geometry import CHECKBOX_OFFSETS
from stealth_chrome_devtools_mcp.embedded.tool_errors import (
    InstanceNotFoundError,
    ToolError,
)
from stealth_chrome_devtools_mcp.embedded.tool_registry import SECTION_TOOLS

#: Real frame URLs, as Chrome lists them (measured, Chrome 157).
TURNSTILE_SRC = (
    "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/f/"
    "av0/rch/1cuyo/3x00000000000000000000FF/auto/fbE/new/normal?lang=auto"
)
RECAPTCHA_SRC = (
    "https://www.google.com/recaptcha/api2/anchor?ar=1&k=6LeIxAcTAAAAAJcZVRqyHh71UMIEGNQ"
    "_MXjiZKhI&co=aHR0cDovLzEyNy4wLjAuMTo4MDAw&hl=en&v=x&size=normal&cb=y"
)
RECAPTCHA_BFRAME = "https://www.google.com/recaptcha/api2/bframe?hl=en&v=x&k=KEY"
HCAPTCHA_SRC = (
    "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html"
    "#frame=checkbox&id=0p6j4drviy3d&host=127.0.0.1&sitekey=KEY"
)
HCAPTCHA_CHALLENGE = (
    "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html"
    "#frame=challenge&id=0p6j4drviy3d&host=127.0.0.1&sitekey=KEY"
)
SRC = {
    "turnstile": TURNSTILE_SRC,
    "recaptcha-v2": RECAPTCHA_SRC,
    "hcaptcha": HCAPTCHA_SRC,
}

MAIN = "MAINFRAME000000000000000000000000"
VIEWPORT = (1280, 800)
#: The execution context the double hands out for the page's own main frame (the
#: frames of ``CaptchaTab.frames`` get 700 + their index): where the clicker looks
#: for a checkbox IN the page (``captcha_checkbox``).
PAGE_WORLD = 600


def frame(
    kind="turnstile",
    frame_id=None,
    x=100,
    y=200,
    width=None,
    height=None,
    solved=False,
    url=None,
    in_process=False,
    parent=MAIN,
    box_error=None,
    scale=1.0,
    covered=False,
    checkbox=None,
):
    """One iframe on the page, as the double serves it. ``scale`` is a CSS
    ``transform: scale()`` on it; ``covered``, an element on top of it;
    ``checkbox``, the state its checkbox element reads (None: the frame's
    script throws, as a frame that is not a provider's would)."""
    default_size = (300, 65) if kind == "turnstile" else (304, 78)
    return {
        "id": frame_id or f"F-{kind}",
        "url": SRC.get(kind, "") if url is None else url,
        "x": x,
        "y": y,
        "width": default_size[0] if width is None else width,
        "height": default_size[1] if height is None else height,
        "solved": solved,
        "in_process": in_process,
        "parent": parent,
        "box_error": box_error,
        "scale": scale,
        "covered": covered,
        "checkbox": checkbox,
    }


def _frame_json(frame_id, url, parent=None):
    """A ``Page.Frame`` as Chrome sends it."""
    base, _, fragment = url.partition("#")
    out = {
        "id": frame_id,
        "loaderId": f"L-{frame_id}",
        "url": base,
        "domainAndRegistry": "",
        "securityOrigin": base.split("/", 3)[0] + "//" + base.split("/", 3)[2]
        if "//" in base
        else "null",
        "mimeType": "text/html",
        "secureContextType": "Secure",
        "crossOriginIsolatedContextType": "NotIsolated",
        "gatedAPIFeatures": [],
    }
    if fragment:
        out["urlFragment"] = "#" + fragment
    if parent:
        out["parentId"] = parent
    return out


def _chrome_node(name: str, backend_id: int, children=(), **extra) -> dict[str, Any]:
    """A ``DOM.Node`` as ``DOM.describeNode(pierce=True)`` answers it."""
    return {
        "nodeId": 0,
        "backendNodeId": backend_id,
        "nodeType": 1,
        "nodeName": name,
        "localName": name.lower(),
        "nodeValue": "",
        "children": list(children),
        **extra,
    }


class CaptchaTab(FakeTab):
    """A page holding provider iframes, answering the CDP a scan sends.

    Every reply is the JSON Chrome sends, fed into nodriver's own command
    generator, so what the product reads is what nodriver parsed.
    """

    def __init__(
        self, *frames, target_id="T-1", main=MAIN, session_gone=False, scroll=(0, 0)
    ):
        super().__init__(target_id=target_id)
        self.frames = list(frames)
        self.main = main
        self.session_gone = session_gone
        self.scroll = scroll
        #: Seconds each method takes to answer; ``sent_at``: when each arrived.
        self.delays: dict[str, float] = {}
        self.sent_at: list[tuple[str, float]] = []
        #: What the page-side finder answers (``captcha_checkbox``): the boxes of
        #: its page as the script returns them, those of a rules-file entry, the
        #: selectors the page refused, the host, and whether a press lands.
        self.page_boxes: list[dict[str, Any]] = []
        self.page_rules: list[dict[str, Any]] = []
        self.page_errors: list[dict[str, Any]] = []
        self.page_host = "site.test"
        self.page_origin = "https://site.test"
        #: Whether a press lands, or, for the look right AFTER the press, what the page
        #: script says of the frame it could not enter: ``{"frame": url, "origin": ...}``.
        self.lands: bool | dict[str, str] = True
        #: The frame of the node Chrome finds under the press (None: the main frame),
        #: and what ``DOM.describeNode`` says of that node when it is not the box's.
        self.hit_frame: str | None = None
        self.hit_node: dict[str, Any] | None = None
        #: What Chrome (not the page) says of a box in the page: the node under the
        #: press, and the candidate's whole subtree as ``DOM.describeNode`` pierces it
        #: (``None``: the box and one inert child, the node under the press the child).
        self.page_hit: int | None = 78
        self.page_tree: dict[str, Any] | None = None
        #: The tabs of this browser: ``Target.getTargets`` lists the targets of
        #: the WHOLE browser, so each answers with every tab's out-of-process
        #: frames, each under its own tab's main frame. ``manager_with`` fills it.
        self.peers: list[CaptchaTab] = [self]

    def methods(self):
        return [f["method"] for f in self.cdp_frames]

    def _by_id(self, frame_id):
        return next(f for f in self.frames if f["id"] == frame_id)

    def _reply(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.session_gone:
            raise ProtocolException(
                {"code": -32001, "message": "Session with given id not found."}
            )
        if method == "Page.getFrameTree":
            children = []
            for f in self.frames:
                if not f["in_process"]:
                    continue
                node = {"frame": _frame_json(f["id"], f["url"], f["parent"])}
                if f["parent"] != self.main:  # inside a frame of its own
                    node = {
                        "frame": _frame_json(
                            f["parent"], "https://other.test/", self.main
                        ),
                        "childFrames": [node],
                    }
                children.append(node)
            tree: dict[str, Any] = {
                "frame": _frame_json(self.main, "https://site.test/")
            }
            if children:
                tree["childFrames"] = children
            return {"frameTree": tree}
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
                    "targetId": f["id"],
                    "type": "iframe",
                    "title": f["url"],  # measured: an OOPIF's title is its URL
                    "url": f["url"],
                    "attached": False,
                    "canAccessOpener": False,
                    "browserContextId": "C",
                    "parentFrameId": f["parent"],
                }
                for peer in self.peers
                for f in peer.frames
                if not f["in_process"]
            )
            return {"targetInfos": infos}
        if method == "Page.getLayoutMetrics":
            width, height = VIEWPORT
            scroll_x, scroll_y = self.scroll
            layout = {
                "pageX": scroll_x,
                "pageY": scroll_y,
                "clientWidth": width,
                "clientHeight": height,
            }
            visual = {
                "offsetX": 0,
                "offsetY": 0,
                "pageX": scroll_x,
                "pageY": scroll_y,
                "clientWidth": width,
                "clientHeight": height,
                "scale": 1,
                "zoom": 1,
            }
            size = {"x": 0, "y": 0, "width": width, "height": 3000}
            return {
                "layoutViewport": layout,
                "visualViewport": visual,
                "contentSize": size,
                "cssLayoutViewport": layout,
                "cssVisualViewport": visual,
                "cssContentSize": size,
            }
        if method == "DOM.getFrameOwner":
            index = self.frames.index(self._by_id(params["frameId"]))
            return {"backendNodeId": 1000 + index}
        if method == "DOM.getBoxModel":
            f = self.frames[params["backendNodeId"] - 1000]
            if f["box_error"]:
                raise ProtocolException({"code": -32000, "message": f["box_error"]})
            x, y, w, h = f["x"], f["y"], f["width"], f["height"]
            sw, sh = w * f["scale"], h * f["scale"]
            quad = [x, y, x + sw, y, x + sw, y + sh, x, y + sh]
            return {
                "model": {
                    "content": quad,
                    "padding": quad,
                    "border": quad,
                    "margin": quad,
                    "width": w,
                    "height": h,
                }
            }
        if method == "DOM.resolveNode":
            return {
                "object": {
                    "type": "object",
                    "subtype": "node",
                    "className": "HTMLIFrameElement",
                    "description": "iframe",
                    "objectId": f"obj-{int(params['backendNodeId'])}",
                }
            }
        if method == "DOM.describeNode" and "objectId" not in params:
            return {
                "node": self.hit_node
                or _chrome_node("DIV", int(params["backendNodeId"]))
            }
        if method == "DOM.describeNode":
            assert params["pierce"] is True and params["depth"] == -1
            return {
                "node": self.page_tree
                or _chrome_node("DIV", 77, [_chrome_node("SPAN", 78)])
            }
        if method == "DOM.getNodeForLocation" and self.page_boxes and self.page_hit:
            return {
                "backendNodeId": self.page_hit,
                "frameId": self.hit_frame or self.main,
            }
        if method == "DOM.getNodeForLocation":
            # DOCUMENT coordinates, as Chrome takes them (measured).
            x, y = params["x"] - self.scroll[0], params["y"] - self.scroll[1]
            for index, f in reversed(list(enumerate(self.frames))):
                w, h = f["width"] * f["scale"], f["height"] * f["scale"]
                if f["x"] <= x <= f["x"] + w and f["y"] <= y <= f["y"] + h:
                    if f["covered"]:
                        return {"backendNodeId": 9999, "frameId": self.main}
                    if f["in_process"]:
                        return {"backendNodeId": 5000 + index, "frameId": f["id"]}
                    return {"backendNodeId": 1000 + index, "frameId": self.main}
            raise ProtocolException(
                {"code": -32000, "message": "No node found at given location"}
            )
        if method == "Page.createIsolatedWorld":
            if params["frameId"] not in {f["id"] for f in self.frames}:
                return {"executionContextId": PAGE_WORLD}  # the page's main frame
            f = self._by_id(params["frameId"])
            if self.session is None and not f["in_process"]:
                # measured: an out-of-process frame is not a frame of the page
                raise ProtocolException(
                    {"code": -32000, "message": "No frame for given id found"}
                )
            return {"executionContextId": 700 + self.frames.index(f)}
        if method == "Target.attachToTarget":
            assert params["flatten"] is True
            self._by_id(params["targetId"])
            return {"sessionId": f"S-{params['targetId']}"}
        if method == "Runtime.evaluate" and "stealth-captcha:candidate" in str(
            params["expression"]
        ):
            return {"result": {"type": "object", "subtype": "node", "objectId": "cand"}}
        if method == "Runtime.evaluate" and params["contextId"] == PAGE_WORLD:
            return {"result": {"type": "object", "value": self._page_answer(params)}}
        if method == "Runtime.evaluate":
            f = self.frames[params["contextId"] - 700]
            if f["checkbox"] is None:
                return {
                    "result": {"type": "object", "subtype": "error"},
                    "exceptionDetails": {
                        "exceptionId": 1,
                        "text": "Uncaught",
                        "lineNumber": 0,
                        "columnNumber": 0,
                    },
                }
            return {"result": {"type": "string", "value": f["checkbox"]}}
        if method == "Runtime.callFunctionOn":
            f = self.frames[int(params["objectId"].removeprefix("obj-")) - 1000]
            return {"result": {"type": "boolean", "value": f["solved"]}}
        return {}

    def _page_answer(self, params: dict[str, Any]) -> Any:
        """What ``captcha_checkbox``' scripts answer: ``lands`` for the hit test,
        else the finder's record (the rules phase asks with a rule list)."""
        source = params["expression"]
        if "stealth-captcha:lands" in source:
            return self.lands
        rules_phase = '"rules": []' not in source
        return {
            "token": "tk1",
            "host": self.page_host,
            "origin": self.page_origin,
            "vw": VIEWPORT[0],
            "vh": VIEWPORT[1],
            "boxes": [] if rules_phase else self.page_boxes,
            "rules": self.page_rules if rules_phase else [],
            "errors": self.page_errors if rules_phase else [],
        }

    async def send(self, cdp_obj: Any, *args: Any, **kwargs: Any) -> Any:
        if not isinstance(cdp_obj, GeneratorType):
            return await super().send(cdp_obj, *args, **kwargs)
        request = next(cdp_obj)
        if "sessionId" in kwargs:
            request = {**request, "sessionId": kwargs["sessionId"]}
        self.cdp_frames.append(request)
        self.send_calls.append(request["method"])
        self.sent_at.append((request["method"], asyncio.get_running_loop().time()))
        if request["method"] in self.delays:
            await asyncio.sleep(self.delays[request["method"]])
        #: The flattened session the command went to (None: the page's own).
        self.session = kwargs.get("sessionId")
        reply = self._reply(request["method"], request.get("params", {}))
        try:
            cdp_obj.send(reply)
        except StopIteration as done:
            return done.value
        raise AssertionError(f"{request['method']} did not finish on its reply")


def frame_reads(tab):
    """The state reads of a provider's frame (``Runtime.evaluate`` of its checkbox),
    not the look at the page itself (``captcha_checkbox``'s, in ``PAGE_WORLD``)."""
    return [
        f
        for f in tab.cdp_frames
        if f["method"] == "Runtime.evaluate" and f["params"]["contextId"] != PAGE_WORLD
    ]


def mouse_events(tab):
    return [
        f["params"] for f in tab.cdp_frames if f["method"] == "Input.dispatchMouseEvent"
    ]


def presses(tab):
    return [e for e in mouse_events(tab) if e["type"] == "mousePressed"]


def released(tab):
    return [e for e in mouse_events(tab) if e["type"] == "mouseReleased"]


async def until(predicate, seconds=3.0):
    deadline = asyncio.get_running_loop().time() + seconds
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


async def scans(tab, count):
    """Wait until ``tab`` has been scanned ``count`` more times."""
    start = tab.methods().count("Page.getFrameTree")
    await until(lambda: tab.methods().count("Page.getFrameTree") >= start + count)


@pytest.fixture()
def monitor():
    fresh = CaptchaMonitor(interval=0.01)
    yield fresh
    for instance_id in list(fresh._monitors):
        fresh.cleanup(instance_id)


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    """No waiting on the clock unless a test asks for it."""
    for kind in FIRST_CLICK_AGE:
        monkeypatch.setitem(FIRST_CLICK_AGE, kind, 0.0)
        monkeypatch.setitem(RETRY_AFTER, kind, 60.0)
    # The safety poll that scans a tab nothing has happened on (T-26615) comes at
    # the test's own pace: these nodes count scans of tabs that hold no widget
    # (``scans(tab, 5)``). The cost of the quiet is
    # ``tests/test_captcha_idle_watch.py``'s, at the real constants.
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 0.02)
    monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01)
    monkeypatch.setattr(captcha_clicker, "PARK_POLL", 0.02, raising=False)


def manager_with(*tabs, instance_id="i1"):
    for tab in tabs:
        tab.peers = list(tabs)
    return FakeBrowserManager(
        instances=[fake_instance(instance_id)],
        tabs={instance_id: tabs[0]},
        browsers={instance_id: FakeBrowser(tabs=list(tabs))},
    )


class TestClassify:
    @pytest.mark.parametrize(
        ("url", "kind"),
        [
            (TURNSTILE_SRC, "turnstile"),
            (
                "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/g/"
                "turnstile/if/ov2/av0/rcv/abc/0x4AAAA/dark/fbE/new/normal",
                "turnstile",
            ),
            (RECAPTCHA_SRC, "recaptcha-v2"),
            ("https://www.recaptcha.net/recaptcha/api2/anchor?k=K", "recaptcha-v2"),
            ("https://www.google.com/recaptcha/enterprise/anchor?k=K", "recaptcha-v2"),
            (HCAPTCHA_SRC, "hcaptcha"),
            ("https://assets.hcaptcha.com/x/hcaptcha.html#frame=checkbox", "hcaptcha"),
            (RECAPTCHA_BFRAME, CHALLENGE),
            ("https://www.google.com/recaptcha/enterprise/bframe?k=K", CHALLENGE),
            (HCAPTCHA_CHALLENGE, CHALLENGE),
        ],
    )
    def test_names_each_provider_frame(self, url, kind):
        assert classify(url) == kind

    @pytest.mark.parametrize(
        "url",
        [
            "",
            "about:blank",
            "https://site.test/",
            # a provider's host, but no widget
            "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/orchestrate",
            "https://www.google.com/search?q=recaptcha/api2/anchor",
            "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html",
            # the badge of an INVISIBLE reCAPTCHA has no checkbox
            "https://www.google.com/recaptcha/api2/anchor?k=K&size=invisible",
            # look-alikes: the host decides, not a substring
            "https://challenges.cloudflare.com.evil.test/turnstile/",
            "https://evil.test/challenges.cloudflare.com/turnstile/",
            "https://hcaptcha.com.evil.test/x.html#frame=checkbox",
            "https://evilhcaptcha.com/x.html#frame=checkbox",
            "https://evil.test/recaptcha/api2/anchor?k=K",
            # not https
            "http://challenges.cloudflare.com/cdn-cgi/challenge-platform/turnstile/x",
        ],
    )
    def test_anything_else_is_none(self, url):
        assert classify(url) is None

    def test_every_type_has_its_numbers(self):
        """Every type has its timers; a PROVIDER's also has where its checkbox sits
        in its iframe, which a box found in the page (``captcha_checkbox``) lacks:
        its box is measured where it is."""
        in_page = set(captcha_clicker.captcha_checkbox.TYPES)
        for table in (FIRST_CLICK_AGE, RETRY_AFTER):
            assert set(table) == set(captcha_clicker.SUPPORTED_TYPES)
        assert set(CHECKBOX_OFFSETS) == set(captcha_clicker.SUPPORTED_TYPES) - in_page


class TestScan:
    @pytest.mark.parametrize("kind", ["turnstile", "recaptcha-v2", "hcaptcha"])
    async def test_finds_an_out_of_process_widget_where_its_iframe_is(self, kind):
        tab = CaptchaTab(frame(kind, x=10, y=20))
        (hit,) = (await scan(tab)).hits
        assert (hit.type, hit.iframe_x, hit.iframe_y) == (kind, 10, 20)
        assert (hit.src, hit.frame_id) == (SRC[kind], f"F-{kind}")
        assert (hit.viewport_width, hit.viewport_height) == VIEWPORT
        assert hit.already_checked is False

    async def test_finds_an_in_process_widget_with_its_fragment(self):
        tab = CaptchaTab(frame("hcaptcha", in_process=True))
        (hit,) = (await scan(tab)).hits
        assert (hit.type, hit.src) == ("hcaptcha", HCAPTCHA_SRC)

    async def test_a_widget_inside_another_frame_is_left_alone(self):
        """Its box model would be in that frame's coordinates, not the page's."""
        tab = CaptchaTab(
            frame("turnstile", parent="SOMEOTHERFRAME"),
            frame("recaptcha-v2", in_process=True, parent=MAIN),
        )
        hits = (await scan(tab)).hits
        assert [hit.type for hit in hits] == ["recaptcha-v2"]

    async def test_an_in_process_widget_inside_another_frame_is_left_alone(self):
        tab = CaptchaTab(
            frame("hcaptcha", in_process=True, parent="SOMEOTHERFRAME"),
            frame("recaptcha-v2", frame_id="F-r"),
        )
        hits = (await scan(tab)).hits
        assert [hit.type for hit in hits] == ["recaptcha-v2"]

    async def test_a_page_without_a_captcha_has_no_hits_and_costs_four_calls(self):
        """Two to list the frames, two to look at the page for a box IN it."""
        tab = CaptchaTab(frame(url="https://ads.test/frame.html"))
        result = await scan(tab)
        assert result.hits == [] and result.challenge_showing is False
        assert tab.methods() == [
            "Page.getFrameTree",
            "Target.getTargets",
            "Page.createIsolatedWorld",
            "Runtime.evaluate",
        ]

    async def test_a_fake_widget_is_never_located(self):
        """An attacker's iframe in a ``cf-turnstile`` div is still not on a provider."""
        tab = CaptchaTab(frame(url="https://evil.test/turnstile/fake"))
        assert (await scan(tab)).hits == []
        assert "DOM.getFrameOwner" not in tab.methods()

    async def test_never_resets_the_sessions_node_ids(self):
        """F-884: ``DOM.getDocument`` would, under every other DOM tool's feet."""
        tab = CaptchaTab(frame("turnstile"), frame("hcaptcha", frame_id="F-h"))
        await scan(tab)
        assert "DOM.getDocument" not in tab.methods()
        assert "DOM.performSearch" not in tab.methods()

    async def test_a_solved_widget_is_not_clickable(self):
        tab = CaptchaTab(frame(solved=True))
        result = await scan(tab)
        (hit,) = result.hits
        assert hit.already_checked is True
        assert result.clickable() == []

    @pytest.mark.parametrize(
        ("x", "y", "width", "height"),
        [
            (100, 5000, 300, 65),
            (100, -10119, 300, 65),
            (5000, 10, 300, 65),
            (100, 10, 0, 0),
        ],
    )
    async def test_a_widget_off_screen_or_unsized_is_not_clickable(
        self, x, y, width, height
    ):
        tab = CaptchaTab(frame(x=x, y=y, width=width, height=height))
        result = await scan(tab)
        assert len(result.hits) == 1
        assert result.clickable() == []
        # Solved or not is asked whatever the position: a solved widget scrolled
        # out of view that read as unsolved would keep its tab hot (review M1).
        assert "Runtime.callFunctionOn" in tab.methods()

    @pytest.mark.parametrize(
        ("url", "y", "showing"),
        [
            (RECAPTCHA_BFRAME, 150, True),
            (HCAPTCHA_CHALLENGE, 150, True),
            (RECAPTCHA_BFRAME, -10119, False),  # parked, as both providers keep it
            (HCAPTCHA_CHALLENGE, -10119, False),
        ],
    )
    async def test_a_puzzle_on_screen_is_reported(self, url, y, showing):
        tab = CaptchaTab(
            frame("recaptcha-v2"),
            frame(url=url, frame_id="F-puzzle", y=y, width=400, height=580),
        )
        result = await scan(tab)
        assert result.challenge_showing is showing
        assert [hit.type for hit in result.hits] == ["recaptcha-v2"]

    async def test_a_frame_that_cannot_be_measured_is_skipped_alone(self):
        tab = CaptchaTab(
            frame("turnstile", box_error="Could not compute box model."),
            frame("hcaptcha", frame_id="F-h"),
        )
        hits = (await scan(tab)).hits
        assert [hit.type for hit in hits] == ["hcaptcha"]

    async def test_releases_what_it_resolved(self):
        tab = CaptchaTab(frame("turnstile"), frame("hcaptcha", frame_id="F-h"))
        await scan(tab)
        groups = {
            f["params"].get("objectGroup")
            for f in tab.cdp_frames
            if f["method"] == "DOM.resolveNode"
        }
        released = [
            f["params"]["objectGroup"]
            for f in tab.cdp_frames
            if f["method"] == "Runtime.releaseObjectGroup"
        ]
        assert groups == {captcha_clicker._OBJECT_GROUP}
        assert released == [captcha_clicker._OBJECT_GROUP]
        # the release ends the provider scan; the look at the page follows it
        assert tab.methods()[-3:] == [
            "Runtime.releaseObjectGroup",
            "Page.createIsolatedWorld",
            "Runtime.evaluate",
        ]

    async def test_releases_even_when_the_scan_fails_midway(self, monkeypatch):
        class Breaks(CaptchaTab):
            def _reply(self, method, params):
                if method == "Runtime.callFunctionOn":
                    raise RuntimeError("tab went away")
                return super()._reply(method, params)

        tab = Breaks(frame())
        with pytest.raises(RuntimeError):
            await scan(tab)
        assert tab.methods()[-1] == "Runtime.releaseObjectGroup"

    async def test_a_hung_tab_is_cut_off(self, monkeypatch):
        monkeypatch.setattr(captcha_clicker, "SEND_TIMEOUT", 0.05)

        class Hung(CaptchaTab):
            async def send(self, *args, **kwargs):
                await asyncio.Event().wait()

        with pytest.raises(TimeoutError):
            await scan(Hung(frame()))


async def click_captcha(tab, hit):
    """What the monitor does for one ready hit: aim, press, record. The monitor
    interleaves its attempt counters between the two steps, so the sequence is
    spelled here, over the real ``aim``/``press``/``_entry``, for the click tests."""
    point = await captcha_clicker.aim(tab, hit)
    if point is None:
        return None
    await captcha_clicker.press(tab, *point, hit)
    return captcha_clicker._entry(hit, *point)


async def hit_on(tab):
    """The one widget ``tab`` shows, as a scan places it."""
    (hit,) = (await scan(tab)).hits
    return hit


class MovesUnderTheCursor(CaptchaTab):
    """A page that scrolls (``scroll_by``) or whose widget shifts (``shift_by``) at
    the moment the mouse moves: what the 50 ms between a move and its press allow."""

    def __init__(self, *frames, scroll_by=(0, 0), shift_by=0, **kwargs):
        super().__init__(*frames, **kwargs)
        self.scroll_by, self.shift_by = scroll_by, shift_by

    def _reply(self, method, params):
        if method == "Input.dispatchMouseEvent" and params["type"] == "mouseMoved":
            self.scroll = (
                self.scroll[0] + self.scroll_by[0],
                self.scroll[1] + self.scroll_by[1],
            )
            for f in self.frames:  # a scroll moves the widget up in the viewport
                f["x"] -= self.scroll_by[0]
                f["y"] += self.shift_by - self.scroll_by[1]
            self.scroll_by, self.shift_by = (0, 0), 0  # once
        return super()._reply(method, params)


class TestAClickChecksTheTargetAgainBeforePressing:
    """Review L9. ``aim`` checks that the widget is on top at the point; 50 ms later
    the button goes down. A scroll or a layout shift in between lands the click on
    whatever is there now."""

    async def test_a_page_that_scrolled_is_not_clicked(self):
        tab = MovesUnderTheCursor(frame(), scroll_by=(0, 300))
        hit = await hit_on(tab)
        point = await captcha_clicker.aim(tab, hit)
        with pytest.raises(captcha_clicker.PageMoved):
            await captcha_clicker.press(tab, *point, hit)
        assert presses(tab) == []

    async def test_a_widget_that_shifted_is_not_clicked(self):
        tab = MovesUnderTheCursor(frame(), shift_by=400)
        hit = await hit_on(tab)
        point = await captcha_clicker.aim(tab, hit)
        with pytest.raises(captcha_clicker.PageMoved):
            await captcha_clicker.press(tab, *point, hit)
        assert presses(tab) == []

    async def test_a_page_that_stayed_still_is_clicked(self):
        tab = MovesUnderTheCursor(frame())
        hit = await hit_on(tab)
        point = await captcha_clicker.aim(tab, hit)
        await captcha_clicker.press(tab, *point, hit)
        assert len(presses(tab)) == len(released(tab)) == 1

    async def test_the_monitor_does_not_count_a_press_that_never_happened(
        self, monitor
    ):
        tab = MovesUnderTheCursor(frame(), shift_by=400)
        monitor.start("i1", manager_with(tab))
        await until(lambda: tab.methods().count("Page.getLayoutMetrics") >= 3)
        assert monitor.status("i1")["clicks"] == []
        tab.frames[0]["y"] = 200  # back where it was: the next sweep clicks it
        await until(lambda: monitor.status("i1")["clicks"])
        assert monitor.status("i1")["clicks"][0]["attempt"] == 1


class TestClick:
    @pytest.mark.parametrize("kind", ["turnstile", "recaptcha-v2", "hcaptcha"])
    async def test_clicks_the_checkbox_for_its_kind(self, kind):
        tab = CaptchaTab(frame(kind))
        hit = await hit_on(tab)
        result = await click_captcha(tab, hit)

        offset_x, offset_y = CHECKBOX_OFFSETS[kind]
        events = mouse_events(tab)
        assert [event["type"] for event in events] == [
            "mouseMoved",
            "mousePressed",
            "mouseReleased",
        ]
        assert {(event["x"], event["y"]) for event in events} == {
            (result["clicked_at"]["x"], result["clicked_at"]["y"])
        }
        assert abs(events[0]["x"] - (100 + offset_x)) <= captcha_clicker.JITTER_PX
        assert abs(events[0]["y"] - (200 + offset_y)) <= captcha_clicker.JITTER_PX
        assert (result["type"], result["src"]) == (kind, hit.src)

    async def test_presses_the_left_button_once(self):
        tab = CaptchaTab(frame())
        await click_captcha(tab, await hit_on(tab))
        moved, pressed, released = mouse_events(tab)
        assert (moved["button"], moved["buttons"]) == ("none", 0)
        assert (pressed["button"], pressed["buttons"], pressed["clickCount"]) == (
            "left",
            1,
            1,
        )
        assert (released["button"], released["buttons"], released["clickCount"]) == (
            "left",
            0,
            1,
        )

    async def test_jitter_never_leaves_the_band(self):
        tab = CaptchaTab(frame(x=0, y=0))
        hit = await hit_on(tab)
        for _ in range(50):
            await click_captcha(tab, hit)
        offset_x, offset_y = CHECKBOX_OFFSETS["turnstile"]
        for event in mouse_events(tab):
            assert abs(event["x"] - offset_x) <= captcha_clicker.JITTER_PX
            assert abs(event["y"] - offset_y) <= captcha_clicker.JITTER_PX

    async def test_a_covered_widget_is_not_clicked(self):
        """A sticky header or a banner over it would take the click instead."""
        tab = CaptchaTab(frame(covered=True))
        assert await click_captcha(tab, await hit_on(tab)) is None
        assert mouse_events(tab) == []
        assert "DOM.getNodeForLocation" in tab.methods()

    async def test_the_hit_test_is_in_document_coordinates(self):
        """Measured: Chrome's hit test takes the viewport point PLUS the scroll."""
        tab = CaptchaTab(frame(x=100, y=200), scroll=(0, 250))
        hit = await hit_on(tab)
        assert (hit.iframe_y, hit.scroll_y) == (200, 250)
        result = await click_captcha(tab, hit)
        assert result is not None
        probes = [
            f["params"]
            for f in tab.cdp_frames
            if f["method"] == "DOM.getNodeForLocation"
        ]
        assert len(probes) == 2  # the aim, and again once the mouse has moved (L9)
        for probe in probes:
            assert abs(probe["y"] - (200 + 28 + 250)) <= captcha_clicker.JITTER_PX + 1
        # the mouse events themselves are in viewport coordinates
        assert abs(mouse_events(tab)[0]["y"] - (200 + 28)) <= captcha_clicker.JITTER_PX

    async def test_an_in_process_widget_is_hit_through_its_own_frame(self):
        tab = CaptchaTab(frame("hcaptcha", in_process=True))
        assert await click_captcha(tab, await hit_on(tab)) is not None

    async def test_a_scaled_widget_is_clicked_on_its_scaled_checkbox(self):
        """``.g-recaptcha { transform: scale(.6) }``: the offsets scale with it."""
        tab = CaptchaTab(frame("recaptcha-v2", x=100, y=200, scale=0.6))
        hit = await hit_on(tab)
        assert hit.scale == pytest.approx(0.6)
        assert hit.iframe_width == pytest.approx(304 * 0.6)
        await click_captcha(tab, hit)
        offset_x, offset_y = CHECKBOX_OFFSETS["recaptcha-v2"]
        event = mouse_events(tab)[0]
        assert abs(event["x"] - (100 + offset_x * 0.6)) <= captcha_clicker.JITTER_PX
        assert abs(event["y"] - (200 + offset_y * 0.6)) <= captcha_clicker.JITTER_PX

    async def test_a_failed_press_is_still_released(self, monkeypatch):
        class PressFails(CaptchaTab):
            def _reply(self, method, params):
                if params.get("type") == "mousePressed":
                    raise RuntimeError("renderer went away")
                return super()._reply(method, params)

        tab = PressFails(frame())
        with pytest.raises(RuntimeError):
            await click_captcha(tab, await hit_on(tab))
        assert [e["type"] for e in mouse_events(tab)] == [
            "mouseMoved",
            "mousePressed",
            "mouseReleased",
        ]

    async def test_a_hung_send_is_cut_off(self, monkeypatch):
        monkeypatch.setattr(captcha_clicker, "SEND_TIMEOUT", 0.05)
        hit = await hit_on(CaptchaTab(frame()))

        class Hung(FakeTab):
            async def send(self, *args, **kwargs):
                await asyncio.Event().wait()

        with pytest.raises(TimeoutError):
            await click_captcha(Hung(), hit)


class TestMonitor:
    async def test_clicks_a_captcha_it_finds(self, monitor):
        tab = CaptchaTab(frame())
        monitor.start("i1", manager_with(tab))
        await until(lambda: monitor.status("i1")["clicks"])

        (click,) = monitor.status("i1")["clicks"]
        assert click["type"] == "turnstile"
        assert click["src"] == TURNSTILE_SRC
        assert click["attempt"] == 1
        assert set(click["clicked_at"]) == {"x", "y"}
        assert click["timestamp"].endswith("+00:00")

    async def test_an_unsolved_widget_is_not_clicked_again_before_its_retry(
        self, monitor
    ):
        tab = CaptchaTab(frame())
        monitor.start("i1", manager_with(tab))
        await until(lambda: monitor.status("i1")["clicks"])
        await scans(tab, 5)
        assert len(monitor.status("i1")["clicks"]) == 1
        assert len(presses(tab)) == 1

    async def test_an_unsolved_widget_is_retried_up_to_the_cap(
        self, monitor, monkeypatch
    ):
        monkeypatch.setitem(RETRY_AFTER, "turnstile", 0.0)
        tab = CaptchaTab(frame())
        monitor.start("i1", manager_with(tab))
        cap = captcha_clicker.MAX_ATTEMPTS
        await until(lambda: len(monitor.status("i1")["clicks"]) == cap)
        await scans(tab, 5)
        clicks = monitor.status("i1")["clicks"]
        assert [click["attempt"] for click in clicks] == list(range(1, cap + 1))
        assert len(presses(tab)) == cap

    async def test_a_retry_waits_for_its_kinds_delay(self, monitor, monkeypatch):
        """Stamped where the monitor decides to click (entry to ``press``),
        which is where its retry timer starts. Stamped at the press itself, each
        stamp also carries that press's own 50 ms move-to-press sleep, and on a
        Windows runner two clicks 0.15 s apart read as under 0.14 s (PR 427,
        run 44897131916). A retry ignoring the delay comes one 0.01 s sweep
        plus one click (~0.08 s) later."""
        monkeypatch.setitem(RETRY_AFTER, "turnstile", 0.15)
        decided: list[float] = []
        real_press = captcha_clicker.press

        async def press(*args):
            decided.append(time.monotonic())
            await real_press(*args)

        monkeypatch.setattr(captcha_clicker, "press", press)
        tab = CaptchaTab(frame())
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2)
        first, second = decided[:2]
        assert second - first >= 0.15 - 0.01

    async def test_a_solved_widget_is_not_clicked(self, monitor):
        tab = CaptchaTab(frame(solved=True))
        monitor.start("i1", manager_with(tab))
        await scans(tab, 5)
        assert monitor.status("i1")["clicks"] == []

    async def test_a_widget_solved_after_its_click_is_not_retried(
        self, monitor, monkeypatch
    ):
        # A retry due 0.2 s after the click: with 0.0 the next scan, which now
        # starts the moment the click's sweep ends (``interval`` counts from a
        # sweep's start), raced the line below that sets ``solved``.
        monkeypatch.setitem(RETRY_AFTER, "turnstile", 0.2)
        tab = CaptchaTab(frame())
        monitor.start("i1", manager_with(tab))
        await until(lambda: monitor.status("i1")["clicks"])
        tab.frames[0]["solved"] = True
        clicked = len(presses(tab))
        await asyncio.sleep(0.45)  # past the retry's due time, many scans
        assert len(presses(tab)) == clicked == 1

    async def test_the_first_click_waits_for_its_kinds_age(self, monitor, monkeypatch):
        monkeypatch.setitem(FIRST_CLICK_AGE, "recaptcha-v2", 0.2)
        tab = CaptchaTab(frame("recaptcha-v2"))
        loop = asyncio.get_running_loop()
        monitor.start("i1", manager_with(tab))
        await until(lambda: "Page.getFrameTree" in tab.methods())
        seen = loop.time()
        await until(lambda: monitor.status("i1")["clicks"])
        assert loop.time() - seen >= 0.19

    async def test_a_widget_due_soon_does_not_wait_a_whole_interval(self, monkeypatch):
        """The loop wakes for the due time, not the next interval."""
        monkeypatch.setitem(FIRST_CLICK_AGE, "recaptcha-v2", 0.1)
        slow = CaptchaMonitor(interval=5.0)
        tab = CaptchaTab(frame("recaptcha-v2"))
        loop = asyncio.get_running_loop()
        try:
            slow.start("i1", manager_with(tab))
            await until(lambda: "Page.getFrameTree" in tab.methods())
            seen = loop.time()
            await until(lambda: slow.status("i1")["clicks"], seconds=2.0)
            assert loop.time() - seen < 1.0
        finally:
            slow.cleanup("i1")

    async def test_nothing_is_clicked_while_a_puzzle_shows(self, monitor):
        tab = CaptchaTab(
            frame("recaptcha-v2"),
            frame(
                url=RECAPTCHA_BFRAME, frame_id="F-puzzle", y=100, width=400, height=580
            ),
        )
        monitor.start("i1", manager_with(tab))
        await scans(tab, 5)
        assert mouse_events(tab) == []

    async def test_a_re_rendered_widget_is_a_new_widget(self, monitor):
        """A reset puts the widget in a NEW frame, which gets its own first click."""
        tab = CaptchaTab(frame(frame_id="F-1"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(monitor.status("i1")["clicks"]) == 1)
        tab.frames = [frame(frame_id="F-2")]
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2)
        assert [c["attempt"] for c in monitor.status("i1")["clicks"]] == [1, 1]

    async def test_a_widget_that_is_gone_is_forgotten(self, monitor):
        tab = CaptchaTab(frame(frame_id="F-1"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: monitor.status("i1")["clicks"])
        tab.frames = []
        await scans(tab, 3)
        assert monitor._widgets["i1"] == {}

    async def test_a_closed_tab_nodriver_still_lists_does_not_block_forgetting(
        self, monitor
    ):
        """Measured: such a tab answers -32001 to everything, every sweep."""
        tab = CaptchaTab(frame(frame_id="F-1"), target_id="T-1")
        gone = CaptchaTab(target_id="T-gone", session_gone=True)
        monitor.start("i1", manager_with(tab, gone))
        await until(lambda: monitor.status("i1")["clicks"])
        tab.frames = []
        await scans(tab, 3)
        assert monitor._widgets["i1"] == {}

    async def test_two_tabs_with_the_same_widget_are_both_clicked(self, monitor):
        first = CaptchaTab(frame(), target_id="T-1")
        second = CaptchaTab(frame(), target_id="T-2")
        monitor.start("i1", manager_with(first, second))
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2)
        assert mouse_events(first) and mouse_events(second)

    async def test_every_tab_is_scanned(self, monitor):
        quiet = CaptchaTab(target_id="T-1")
        busy = CaptchaTab(frame("hcaptcha"), target_id="T-2")
        monitor.start("i1", manager_with(quiet, busy))
        await until(lambda: monitor.status("i1")["clicks"])
        assert monitor.status("i1")["clicks"][0]["type"] == "hcaptcha"
        assert not mouse_events(quiet)

    async def test_the_backends_own_tab_is_never_scanned_or_clicked(self, monitor):
        """The vault's sealed login tab is marked internal: the monitor, which the
        agent can switch on before a login, sees the tools' view of the tabs."""
        sealed = CaptchaTab(frame(), target_id="T-sealed")
        visible = CaptchaTab(frame("hcaptcha"), target_id="T-2")
        browser = FakeBrowser(tabs=[sealed, visible])
        tab_open.mark_internal(browser, sealed)
        manager = FakeBrowserManager(
            instances=[fake_instance("i1")],
            tabs={"i1": visible},
            browsers={"i1": browser},
        )
        monitor.start("i1", manager)
        await until(lambda: monitor.status("i1")["clicks"])
        await scans(visible, 2)
        assert not sealed.cdp_frames
        assert not mouse_events(sealed)
        assert mouse_events(visible)

    async def test_a_tab_that_fails_does_not_stop_the_others(self, monitor):
        class Broken(CaptchaTab):
            def _reply(self, method, params):
                raise RuntimeError("tab went away")

        busy = CaptchaTab(frame(), target_id="T-2")
        monitor.start("i1", manager_with(Broken(target_id="T-1"), busy))
        await until(lambda: monitor.status("i1")["clicks"])
        assert monitor.status("i1")["active"]

    async def test_a_raw_connection_is_skipped(self, monitor):
        class RawConnection:
            """A rediscovered target: no ``send``."""

        busy = CaptchaTab(frame())
        manager = FakeBrowserManager(
            instances=[fake_instance("i1")],
            browsers={"i1": FakeBrowser(tabs=[RawConnection(), busy])},
        )
        monitor.start("i1", manager)
        await until(lambda: monitor.status("i1")["clicks"])

    async def test_a_covered_widget_waits_and_keeps_its_attempts(self, monitor):
        """It no longer keeps its tab hot for good (round 2, N3: it is parked after
        ``PARK_AFTER`` and looked at again every ``PARK_POLL``, both quick here);
        what it still pins is that being covered costs no attempt and that the
        click comes as soon as the widget is clear."""
        tab = CaptchaTab(frame(covered=True))
        monitor.start("i1", manager_with(tab))
        await scans(tab, 5)
        assert mouse_events(tab) == []
        tab.frames[0]["covered"] = False
        await until(lambda: monitor.status("i1")["clicks"])
        assert monitor.status("i1")["clicks"][0]["attempt"] == 1

    async def test_a_press_that_fails_still_uses_an_attempt(self, monitor, monkeypatch):
        monkeypatch.setitem(RETRY_AFTER, "turnstile", 0.0)

        class PressFails(CaptchaTab):
            def _reply(self, method, params):
                if params.get("type") == "mousePressed":
                    raise RuntimeError("renderer went away")
                return super()._reply(method, params)

        tab = PressFails(frame())
        monitor.start("i1", manager_with(tab))
        cap = captcha_clicker.MAX_ATTEMPTS
        await until(lambda: len(presses(tab)) == cap)
        await scans(tab, 5)
        assert len(presses(tab)) == cap
        assert len(released(tab)) == cap

    async def test_a_frame_that_cannot_be_measured_keeps_its_attempts(
        self, monitor, monkeypatch
    ):
        """A modal closed and reopened must not hand its widget fresh clicks."""
        monkeypatch.setitem(RETRY_AFTER, "turnstile", 60.0)
        tab = CaptchaTab(frame(frame_id="F-1"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: monitor.status("i1")["clicks"])
        tab.frames[0]["box_error"] = "Could not compute box model."
        await scans(tab, 3)
        tab.frames[0]["box_error"] = None
        await scans(tab, 3)
        assert len(presses(tab)) == 1

    async def test_a_stuck_tab_holds_up_no_other_tab(self, monitor, monkeypatch):
        monkeypatch.setattr(captcha_clicker, "SWEEP_WAIT", 0.05)

        class Stuck(CaptchaTab):
            async def send(self, *args, **kwargs):
                await asyncio.Event().wait()

        busy = CaptchaTab(frame(frame_id="F-1"), target_id="T-2")
        monitor.start("i1", manager_with(Stuck(target_id="T-1"), busy))
        await until(lambda: monitor.status("i1")["clicks"], seconds=1.0)
        stuck_scan = monitor._scans["i1"]["T-1"]
        # a widget appearing later on the healthy tab is not held up either
        busy.frames.append(frame("hcaptcha", frame_id="F-2", x=600))
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2, seconds=1.0)
        # ...and the stuck tab still has its ONE scan, not one per sweep
        assert monitor._scans["i1"]["T-1"] is stuck_scan
        assert not stuck_scan.done()

    async def test_a_stuck_scan_delays_no_other_tab_by_more_than_a_sweep(
        self, monkeypatch
    ):
        """T-24024, at the real ``SWEEP_WAIT`` and a 0.5 s interval (the test
        above shrinks ``SWEEP_WAIT`` to 50 ms, which hides this). A tab whose scan
        never answers (the Linux CI runner's, twice: a scan cancelled 1.25 s after
        it began, and a widget clicked 1032-1083 ms after its checkbox was ready)
        held its whole sweep for ``SWEEP_WAIT`` (1 s), then the loop slept an
        interval, so a widget that appeared on a healthy tab right after that
        sweep began was first seen 1.25 s later. A sweep now waits at most one
        interval (and the loop counts that wait as its sleep), so the widget is
        seen by the very next sweep: its worst case is the stuck-free one. 1.25 s
        was the real interval's figure; here it is 1.5 s."""

        class Stuck(CaptchaTab):
            async def send(self, *args, **kwargs):
                await asyncio.Event().wait()

        interval = 0.5
        busy = CaptchaTab(target_id="T-2")
        fresh = CaptchaMonitor(interval=interval)
        try:
            fresh.start("i1", manager_with(Stuck(target_id="T-1"), busy))
            await until(lambda: "Target.getTargets" in busy.methods())
            await asyncio.sleep(0.02)  # the healthy tab's first scan has ended
            appeared = asyncio.get_running_loop().time()
            busy.frames.append(frame("hcaptcha", frame_id="F-1"))
            await until(lambda: presses(busy), seconds=4.0)
            delay = busy.press_times[0] - appeared
            # The next sweep begins one interval after the first (its wait is its
            # sleep): ~0.52 s. A half fix that shortens the wait but still sleeps an
            # interval after it measures ~1.0 s, the 2.1.71 code 1.5 s. The
            # bound (0.75 s) sits 0.22 s above the one and 0.28 s below the others: the fake answers in microseconds, so
            # only a stall of the event loop of that size could move the fixed side.
            assert delay < 1.5 * interval, delay
            assert not fresh._scans["i1"]["T-1"].done()
        finally:
            fresh.cleanup("i1")

    async def test_a_slow_healthy_scan_is_rescanned_no_later_than_it_was(self):
        """T-24024 review: a scan that runs longer than one interval but does answer.
        The sweep that stops waiting for it must not make its tab wait a whole extra
        sweep: the next sweep after the scan ends starts the next scan. The gap
        between two scans is ``ceil(d / interval) * interval`` (0.8 s here); it was
        ``d + interval`` (1.0 s) before T-24024 and 1.2 s when only the wait was
        shortened. 0.3 s of room on the fixed side, 0.1 s on the 1.2 s side."""
        d, interval = 0.6, 0.4
        tab = CaptchaTab()
        tab.delays["Page.getFrameTree"] = d
        fresh = CaptchaMonitor(interval=interval)
        try:
            fresh.start("i1", manager_with(tab))
            await until(
                lambda: tab.methods().count("Page.getFrameTree") >= 2, seconds=4.0
            )
            first, second = [t for m, t in tab.sent_at if m == "Page.getFrameTree"][:2]
            assert second - first < d + interval + 0.1, (first, second)
        finally:
            fresh.cleanup("i1")

    async def test_a_widget_a_newer_scan_recorded_is_not_forgotten_on_an_older_answer(
        self, monkeypatch
    ):
        """A scan that outlives its sweep answers late, and by then a newer scan of
        the same tab has recorded a widget the older one never saw. Forgetting that
        widget on the older answer reset its attempts and ``first_seen``, so a
        Turnstile was pressed again within ``RETRY_AFTER`` (60 s here). Two
        Turnstiles on one tab, mouse events of 0.1 s each so a clicking scan runs
        ~0.4 s, longer than the 0.25 s interval; B appears while A's press is in
        progress, so the scan that is clicking A never lists it."""
        monkeypatch.setitem(RETRY_AFTER, "turnstile", 60.0)
        tab = CaptchaTab(frame(frame_id="F-A", x=100))
        tab.delays["Input.dispatchMouseEvent"] = 0.1
        fresh = CaptchaMonitor(interval=0.25)
        try:
            fresh.start("i1", manager_with(tab))
            await until(lambda: presses(tab), seconds=3.0)
            tab.frames.append(frame(frame_id="F-B", x=600))
            await until(lambda: any(e["x"] > 500 for e in presses(tab)), seconds=3.0)
            await asyncio.sleep(1.5)  # six sweeps, any of which could press B again
            on_b = [e for e in presses(tab) if e["x"] > 500]
            assert len(on_b) == 1, len(on_b)
            (record,) = (
                w
                for (_, frame_id), w in fresh._widgets["i1"].items()
                if frame_id == "F-B"
            )
            assert record.clicks == 1
        finally:
            fresh.cleanup("i1")

    def test_a_monitor_stopped_under_one_event_loop_runs_under_the_next(self):
        """``stop()`` kept the loop's wake ``Event``, which belongs to the first loop
        that waited on it: ``start()`` under a new loop died after one sweep."""
        monitor = CaptchaMonitor(interval=0.01)
        tab = CaptchaTab()

        async def run_once():
            monitor.start("i1", manager_with(tab))
            await scans(tab, 3)
            assert monitor.status("i1")["active"]
            monitor.stop("i1")

        asyncio.run(run_once())
        asyncio.run(run_once())

    async def test_the_dropped_click_retry_is_not_later_on_a_slow_page(self):
        """The dropped-click check at ``DROPPED_AFTER`` (0.5 s) after a first click,
        on a page whose mouse events take 0.15 s each, so the scan that clicks runs
        ~0.5 s, twice the interval. Press to press (four runs each): 0.55-0.56 s
        here and before T-24024 (6de3695f), 1.03 s with only the wait shortened
        (d869a688), which cost that scan's tab a whole extra sweep. One long delay
        instead of many short ones, so a slow runner's sleep overshoot adds only a
        few ms to a gap of ~0.55 s; the bound, ``DROPPED_AFTER`` + 0.3 s, sits
        0.25 s above the fixed gap and 0.23 s below d869a688's."""
        tab = CaptchaTab(frame("hcaptcha", checkbox="idle"))
        tab.delays["Input.dispatchMouseEvent"] = 0.15
        fresh = CaptchaMonitor()
        try:
            fresh.start("i1", manager_with(tab))
            await until(
                lambda: len(tab.__dict__.get("press_times", [])) >= 2, seconds=5.0
            )
            gap = tab.press_times[1] - tab.press_times[0]
            assert gap < captcha_clicker.DROPPED_AFTER + 0.3, gap
        finally:
            fresh.cleanup("i1")

    async def test_a_scan_that_ends_after_its_sweep_still_wakes_the_loop(
        self, monkeypatch
    ):
        """The dropped-click check is set by the scan that clicked, which can end
        after its sweep stopped waiting for it and the loop chose its sleep: at a
        long interval the loop must still wake for it, not after the interval."""
        monkeypatch.setattr(captcha_clicker, "SWEEP_WAIT", 0.05)
        monkeypatch.setattr(captcha_clicker, "DROPPED_AFTER", 0.1)
        slow = CaptchaMonitor(interval=30.0)
        tab = CaptchaTab(frame("hcaptcha", checkbox="idle"))
        tab.delays["Input.dispatchMouseEvent"] = 0.15
        try:
            slow.start("i1", manager_with(tab))
            await until(lambda: len(presses(tab)) == 2, seconds=3.0)
        finally:
            slow.cleanup("i1")

    async def test_a_failing_tab_does_not_stop_another_tab_forgetting(self, monitor):
        class Broken(CaptchaTab):
            def _reply(self, method, params):
                raise RuntimeError("tab went away")

        busy = CaptchaTab(frame(frame_id="F-1"), target_id="T-2")
        monitor.start("i1", manager_with(Broken(target_id="T-1"), busy))
        await until(lambda: monitor.status("i1")["clicks"])
        busy.frames = []
        await scans(busy, 3)
        assert monitor._widgets["i1"] == {}

    async def test_stop_cancels_the_scans_still_running(self, monitor, monkeypatch):
        monkeypatch.setattr(captcha_clicker, "SWEEP_WAIT", 0.01)

        class Stuck(CaptchaTab):
            async def send(self, *args, **kwargs):
                await asyncio.Event().wait()

        monitor.start("i1", manager_with(Stuck()))
        await until(lambda: monitor._scans.get("i1"))
        (running,) = monitor._scans["i1"].values()
        monitor.stop("i1")
        await asyncio.sleep(0)
        assert running.cancelled() or running.cancelling()
        assert "i1" not in monitor._scans

    async def test_status_before_and_after_start_and_stop(self, monitor):
        assert monitor.status("i1") == {"active": False, "clicks": [], "interval": None}

        tab = CaptchaTab(frame())
        monitor.start("i1", manager_with(tab), interval=0.02)
        assert monitor.status("i1")["active"] is True
        assert monitor.status("i1")["interval"] == 0.02

        await until(lambda: monitor.status("i1")["clicks"])
        assert monitor.stop("i1") is True
        stopped = monitor.status("i1")
        assert stopped["active"] is False
        assert stopped["interval"] is None
        assert len(stopped["clicks"]) == 1
        assert monitor.stop("i1") is False

    async def test_a_stopped_monitor_scans_no_more(self, monitor):
        tab = CaptchaTab()
        monitor.start("i1", manager_with(tab))
        await until(lambda: tab.cdp_frames)
        monitor.stop("i1")
        await asyncio.sleep(0.05)
        sent = len(tab.cdp_frames)
        await asyncio.sleep(0.1)
        assert len(tab.cdp_frames) == sent

    async def test_starting_again_replaces_the_loop(self, monitor):
        tab = CaptchaTab()
        manager = manager_with(tab)
        monitor.start("i1", manager, interval=0.01)
        first = monitor._monitors["i1"]
        monitor.start("i1", manager, interval=0.05)
        await asyncio.sleep(0)
        assert first.cancelled() or first.cancelling()
        assert monitor._monitors["i1"] is not first
        assert monitor.status("i1")["interval"] == 0.05

    async def test_instances_are_kept_apart(self, monitor):
        mine = CaptchaTab(frame(), target_id="T-1")
        theirs = CaptchaTab(target_id="T-2")
        manager = FakeBrowserManager(
            instances=[fake_instance("i1"), fake_instance("i2")],
            browsers={"i1": FakeBrowser(tabs=[mine]), "i2": FakeBrowser(tabs=[theirs])},
        )
        monitor.start("i1", manager)
        monitor.start("i2", manager)
        await until(lambda: monitor.status("i1")["clicks"])
        assert monitor.status("i2")["clicks"] == []

    async def test_an_instance_that_is_gone_ends_its_loop_and_is_forgotten(
        self, monitor
    ):
        tab = CaptchaTab(frame())
        manager = manager_with(tab)
        monitor.start("i1", manager)
        await until(lambda: monitor.status("i1")["clicks"])

        manager._instances.clear()
        await until(lambda: not monitor.status("i1")["active"])
        assert monitor.status("i1")["clicks"] == []
        assert "i1" not in monitor._widgets

    async def test_cleanup_stops_and_forgets(self, monitor):
        tab = CaptchaTab(frame())
        monitor.start("i1", manager_with(tab))
        await until(lambda: monitor.status("i1")["clicks"])

        monitor.cleanup("i1")
        assert monitor.status("i1") == {"active": False, "clicks": [], "interval": None}
        assert "i1" not in monitor._widgets
        assert "i1" not in monitor._next_due
        assert "i1" not in monitor._scans

    async def test_the_module_singleton_is_a_monitor(self):
        assert isinstance(captcha_clicker.monitor, CaptchaMonitor)


class TakesTheClick(CaptchaTab):
    """A widget whose checkbox goes ``after`` the moment a press reaches it."""

    def __init__(self, *frames, after="busy", **kwargs):
        super().__init__(*frames, **kwargs)
        self.after = after

    def _reply(self, method, params):
        if method == "Input.dispatchMouseEvent" and params["type"] == "mousePressed":
            self.frames[0]["checkbox"] = self.after
        return super()._reply(method, params)


class TestCheckboxState:
    """The checkbox read inside the widget's frame decides a retry (T-18116)."""

    async def test_a_click_its_checkbox_never_showed_is_retried_soon(
        self, monitor, monkeypatch
    ):
        monkeypatch.setattr(captcha_clicker, "DROPPED_AFTER", 0.15)
        tab = CaptchaTab(frame("hcaptcha", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2)
        first, second = monitor_click_times(tab)[:2]
        assert 0.14 <= second - first < 1.0  # RETRY_AFTER is 60 s here

    async def test_a_click_that_made_its_checkbox_busy_waits_out_the_retry(
        self, monitor, monkeypatch
    ):
        """The retry timer runs from the moment the monitor decides to click,
        which is the line before it calls ``press``, so that is where this
        stamps. ``press`` sleeps 50 ms between its move and its press, and that
        sleep ran 51 to 65 ms in 8 local runs: stamped at the press itself, two
        clicks 0.40 s apart read as 0.376 and 0.370 s on the macOS runner
        (2.1.68 gate, runs 44860724100 and 44864412477)."""
        monkeypatch.setattr(captcha_clicker, "DROPPED_AFTER", 0.01)
        monkeypatch.setitem(RETRY_AFTER, "recaptcha-v2", 0.4)
        decided: list[float] = []
        real_press = captcha_clicker.press

        async def press(*args):
            decided.append(time.monotonic())
            await real_press(*args)

        monkeypatch.setattr(captcha_clicker, "press", press)
        tab = TakesTheClick(frame("recaptcha-v2", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: monitor.status("i1")["clicks"])
        await scans(tab, 2)  # the busy mark is seen
        tab.frames[0]["checkbox"] = "idle"  # e.g. a puzzle was closed unsolved
        await until(lambda: len(monitor.status("i1")["clicks"]) == 2)
        first, second = decided[:2]
        assert second - first >= 0.39

    async def test_a_dropped_click_and_a_slow_verdict_is_one_quick_retry_then_the_timer(
        self, monitor, monkeypatch
    ):
        """T-24920 (macOS publish gate, 2.1.74): the first click dropped, the
        retry taken, and Google's verdict later than ``RETRY_AFTER`` (the busy
        mark ends well before a slow verdict): the widget is clicked a THIRD time,
        by the retry timer, ``RETRY_AFTER`` after the second and not a moment
        sooner. The integration node counted two clicks and failed on that third
        one, which is the monitor doing what it is for."""
        monkeypatch.setattr(captcha_clicker, "DROPPED_AFTER", 0.05)
        monkeypatch.setitem(RETRY_AFTER, "recaptcha-v2", 0.5)
        decided: list[float] = []
        real_press = captcha_clicker.press

        async def press(*args):
            decided.append(time.monotonic())
            if len(decided) > 1:  # the first is dropped: nothing is sent
                await real_press(*args)

        monkeypatch.setattr(captcha_clicker, "press", press)
        tab = TakesTheClick(frame("recaptcha-v2", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(decided) == 2)
        await scans(tab, 2)  # the busy mark is seen
        tab.frames[0]["checkbox"] = "idle"  # the mark ended, no verdict yet
        await until(lambda: len(decided) == 3)
        assert_one_quick_retry(
            decided,
            quick_s=0.4,
            retry_after_s=0.5,
            max_clicks=captcha_clicker.MAX_ATTEMPTS,
        )

    @pytest.mark.parametrize("state", ["busy", "absent", "checked"])
    async def test_nothing_is_clicked_until_the_checkbox_is_idle(self, monitor, state):
        tab = CaptchaTab(frame("hcaptcha", checkbox=state))
        monitor.start("i1", manager_with(tab))
        await scans(tab, 5)
        assert presses(tab) == []
        tab.frames[0]["checkbox"] = "idle"
        await until(lambda: presses(tab))

    async def test_an_unreadable_checkbox_keeps_the_timers(self, monitor):
        """The frame's script throws: the first click comes at its age, and
        no retry before ``RETRY_AFTER`` (60 s here)."""
        tab = CaptchaTab(frame("hcaptcha", checkbox=None))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        await scans(tab, 10)
        assert len(presses(tab)) == 1

    async def test_turnstile_is_not_read(self, monitor):
        tab = CaptchaTab(frame("turnstile", checkbox="busy"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        assert frame_reads(tab) == []

    async def test_an_out_of_process_frame_is_read_through_its_own_session(
        self, monitor
    ):
        tab = TakesTheClick(frame("hcaptcha", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        await scans(tab, 2)
        reads = frame_reads(tab)
        assert reads and all(f["sessionId"] == "S-F-hcaptcha" for f in reads)
        assert tab.methods().count("Target.attachToTarget") == 1
        assert "#checkbox" in reads[0]["params"]["expression"]

    async def test_an_in_process_frame_is_read_on_the_page(self, monitor):
        tab = TakesTheClick(frame("recaptcha-v2", checkbox="idle", in_process=True))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        await scans(tab, 2)
        reads = frame_reads(tab)
        assert reads and all("sessionId" not in f for f in reads)
        assert "Target.attachToTarget" not in tab.methods()
        assert "#recaptcha-anchor" in reads[0]["params"]["expression"]

    async def test_the_frame_is_attached_once_and_its_world_asked_every_read(
        self, monitor
    ):
        """``page_natives.frame_world``: one world name, asked for each read."""
        tab = TakesTheClick(frame("hcaptcha", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        tab.frames[0]["checkbox"] = None  # a read that fails keeps the session
        await scans(tab, 2)
        tab.frames[0]["checkbox"] = "busy"
        await scans(tab, 3)
        worlds = [
            f
            for f in tab.cdp_frames
            if f["method"] == "Page.createIsolatedWorld" and "sessionId" in f
        ]
        reads = frame_reads(tab)
        assert len(worlds) == len(reads) >= 4
        assert {f["params"]["worldName"] for f in worlds} == {page_natives.WORLD_NAME}
        assert tab.methods().count("Target.attachToTarget") == 1

    async def test_only_one_quick_retry_however_long_the_checkbox_stays_idle(
        self, monitor, monkeypatch
    ):
        """A busy mark later than DROPPED_AFTER, or none at all, is not five
        quick clicks: after the one quick retry, RETRY_AFTER (60 s here)."""
        monkeypatch.setattr(captcha_clicker, "DROPPED_AFTER", 0.05)
        tab = CaptchaTab(frame("hcaptcha", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(presses(tab)) == 2)
        await scans(tab, 20)
        assert len(presses(tab)) == 2

    async def test_a_missing_checkbox_holds_the_click_only_for_a_grace(
        self, monitor, monkeypatch
    ):
        monkeypatch.setattr(captcha_clicker, "ABSENT_GRACE", 0.3)
        tab = CaptchaTab(frame("hcaptcha", checkbox="absent"))
        loop = asyncio.get_running_loop()
        monitor.start("i1", manager_with(tab))
        await until(lambda: "Page.getFrameTree" in tab.methods())
        seen = loop.time()
        await until(lambda: presses(tab))
        assert loop.time() - seen >= 0.29

    async def test_any_failed_read_leaves_the_timers_and_the_tab_scanned(self, monitor):
        """Not only a ProtocolException: nodriver re-raises a reply it cannot
        parse as KeyError, which must not skip the whole tab."""

        class Unparsable(CaptchaTab):
            def _reply(self, method, params):
                if method == "Runtime.evaluate":
                    raise KeyError("result")
                return super()._reply(method, params)

        tab = Unparsable(frame("hcaptcha", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        await scans(tab, 5)
        assert len(presses(tab)) == 1  # RETRY_AFTER (60 s), not DROPPED_AFTER

    async def test_a_slow_read_does_not_hold_the_click(self, monitor, monkeypatch):
        monkeypatch.setattr(captcha_clicker, "STATE_WAIT", 0.05)

        class Slow(CaptchaTab):
            async def send(self, cdp_obj, *args, **kwargs):
                if kwargs.get("sessionId"):
                    await asyncio.sleep(10)
                return await super().send(cdp_obj, *args, **kwargs)

        tab = Slow(frame("hcaptcha", checkbox="idle"))
        loop = asyncio.get_running_loop()
        start = loop.time()
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab), seconds=2.0)
        assert loop.time() - start < 1.0

    async def test_an_attach_that_failed_is_not_tried_on_every_sweep(self, monitor):
        class NoAttach(CaptchaTab):
            def _reply(self, method, params):
                if method == "Target.attachToTarget":
                    raise ProtocolException({"code": -32000, "message": "nope"})
                return super()._reply(method, params)

        tab = NoAttach(frame("hcaptcha", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        await scans(tab, 5)
        assert tab.methods().count("Target.attachToTarget") == 1

    async def test_a_widget_out_of_attempts_is_not_read(self, monitor, monkeypatch):
        monkeypatch.setattr(captcha_clicker, "MAX_ATTEMPTS", 1)
        tab = CaptchaTab(frame("hcaptcha", checkbox="idle"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        before = len(frame_reads(tab))
        await scans(tab, 5)
        assert len(frame_reads(tab)) == before

    async def test_the_loop_wakes_for_the_dropped_click_check(self, monkeypatch):
        """At a 30 s interval the quick retry still comes: the loop is woken
        for it rather than sleeping the whole interval."""
        monkeypatch.setattr(captcha_clicker, "DROPPED_AFTER", 0.1)
        slow = CaptchaMonitor(interval=30.0)
        tab = CaptchaTab(frame("hcaptcha", checkbox="idle"))
        try:
            slow.start("i1", manager_with(tab))
            await until(lambda: len(presses(tab)) == 2, seconds=2.0)
        finally:
            slow.cleanup("i1")


def monitor_click_times(tab):
    """When each press reached the tab, by the fake's own record order."""
    return tab.press_times


@pytest.fixture(autouse=True)
def _press_clock(monkeypatch):
    """Stamp every press a CaptchaTab receives with the loop's clock, taken
    when the press is sent rather than when its reply comes back."""
    original = CaptchaTab.send

    async def send(self, cdp_obj, *args, **kwargs):
        sent = asyncio.get_running_loop().time()
        result = await original(self, cdp_obj, *args, **kwargs)
        if self.cdp_frames and self.cdp_frames[-1].get("params", {}).get("type") == (
            "mousePressed"
        ):
            self.__dict__.setdefault("press_times", []).append(sent)
        return result

    monkeypatch.setattr(CaptchaTab, "send", send)


class TestTools:
    @pytest.fixture()
    def wired(self, patched_server, monkeypatch):
        fresh = CaptchaMonitor(interval=0.01)
        monkeypatch.setattr(captcha_clicker, "monitor", fresh)
        tab = CaptchaTab(frame())
        server = patched_server(browser_manager=manager_with(tab))
        yield server, fresh, tab
        fresh.cleanup("i1")

    def test_the_section_registers_three_tools(self, patched_server):
        patched_server()
        assert SECTION_TOOLS["captcha"] == [
            "enable_captcha_auto_click",
            "disable_captcha_auto_click",
            "get_captcha_status",
        ]

    async def test_enable_then_status_then_disable(self, wired, call_tool):
        server, _, _ = wired
        enabled = await call_tool(
            server, "enable_captcha_auto_click", instance_id="i1", interval_seconds=0.5
        )
        assert enabled == {
            "enabled": True,
            "instance_id": "i1",
            "interval_seconds": 0.5,
        }
        status = await call_tool(server, "get_captcha_status", instance_id="i1")
        assert status["active"] is True
        assert status["interval_seconds"] == 0.5
        assert status["supported_types"] == [
            "turnstile",
            "recaptcha-v2",
            "hcaptcha",
            "checkbox",
            "rule",
        ]

        disabled = await call_tool(
            server, "disable_captcha_auto_click", instance_id="i1"
        )
        assert disabled == {"enabled": False, "instance_id": "i1"}
        status = await call_tool(server, "get_captcha_status", instance_id="i1")
        assert status["active"] is False
        assert status["interval_seconds"] is None

    async def test_the_default_interval_is_a_quarter_second(self, wired, call_tool):
        server, _, _ = wired
        enabled = await call_tool(server, "enable_captcha_auto_click", instance_id="i1")
        assert enabled["interval_seconds"] == 0.25

    async def test_status_reports_the_clicks_made(self, wired, call_tool):
        server, fresh, _ = wired
        await call_tool(
            server, "enable_captcha_auto_click", instance_id="i1", interval_seconds=0.1
        )
        await until(lambda: fresh.status("i1")["clicks"])
        status = await call_tool(server, "get_captcha_status", instance_id="i1")
        (click,) = status["clicks"]
        assert click["type"] == "turnstile"
        assert set(click) == {
            "type",
            "clicked_at",
            "src",
            "attempt",
            "timestamp",
            "state",
        }
        assert click["state"] == "pending"  # until a token (or a retry) says

    @pytest.mark.parametrize("seconds", [0.09, 30.01, 0, -1, math.nan])
    async def test_an_interval_out_of_range_is_refused(self, wired, call_tool, seconds):
        server, fresh, _ = wired
        with pytest.raises(ToolError, match="interval_seconds"):
            await call_tool(
                server,
                "enable_captcha_auto_click",
                instance_id="i1",
                interval_seconds=seconds,
            )
        assert fresh.status("i1")["active"] is False

    @pytest.mark.parametrize(
        "name",
        [
            "enable_captcha_auto_click",
            "disable_captcha_auto_click",
            "get_captcha_status",
        ],
    )
    async def test_an_unknown_instance_is_refused(self, wired, call_tool, name):
        server, fresh, _ = wired
        with pytest.raises(InstanceNotFoundError, match="Instance not found: nope"):
            await call_tool(server, name, instance_id="nope")
        assert fresh.status("nope")["active"] is False
