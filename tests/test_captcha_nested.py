"""A captcha widget is found and clicked wherever it sits in the frame tree (no browser).

Instagram's sign-in puts reCAPTCHA Enterprise's "I'm not a robot" frame INSIDE a
wrapper iframe of the page (``/common/referer_frame.php``), so the widget is never a
direct child of the tab's top document, which is the only place the clicker used to
look. ``tests/captcha_nested.py``'s double answers like Chrome does for a tree of
frames; the real browser is ``tests/test_captcha_nested_integration.py``'s.

Every shape here has the widget's checkbox land at the same place in the page when
nothing is scrolled or scaled, worked out by hand from the numbers below:

* ``same_site``: a wrapper in the page's own process (border 5 + padding 7), the
  widget a frame of its own below it;
* ``other_site``: the wrapper is a frame of its own too (another site), same numbers;
* ``two_deep``: two wrappers, both frames of their own;
* ``all_in_process``: wrapper, wrapper and widget in the page's own process.
"""

from __future__ import annotations

import asyncio
import collections

import pytest
from nodriver import cdp
from nodriver.core.connection import ProtocolException

from captcha_events import frame_navigated, target_event
from captcha_nested import Nested, NestedTab
from fakes import FakeBrowser, FakeBrowserManager, fake_instance
from stealth_chrome_devtools_mcp.embedded import captcha_clicker
from stealth_chrome_devtools_mcp.embedded.captcha_clicker import (
    FIRST_CLICK_AGE,
    RETRY_AFTER,
    CaptchaMonitor,
    scan,
)
from stealth_chrome_devtools_mcp.embedded.captcha_geometry import CHECKBOX_OFFSETS
from test_captcha_clicker import (
    HCAPTCHA_SRC,
    MAIN,
    PAGE_WORLD,
    RECAPTCHA_BFRAME,
    RECAPTCHA_SRC,
    TURNSTILE_SRC,
    manager_with,
    presses,
    scans,
    until,
)

WRAPPER = "https://wrapper.test/frame"
ANCHOR = "F-anchor"


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    """No waiting on the clock unless a test asks for it."""
    for kind in FIRST_CLICK_AGE:
        monkeypatch.setitem(FIRST_CLICK_AGE, kind, 0.0)
        monkeypatch.setitem(RETRY_AFTER, kind, 60.0)
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 0.02)
    monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01)
    monkeypatch.setattr(captcha_clicker, "PARK_POLL", 0.02)


@pytest.fixture()
def monitor():
    fresh = CaptchaMonitor(interval=0.01)
    yield fresh
    for instance_id in list(fresh._monitors):
        fresh.cleanup(instance_id)


def widget(parent, *, url=RECAPTCHA_SRC, target=True, x=20, y=28, **extra):
    return Nested(
        ANCHOR, parent, url, x=x, y=y, width=304, height=78, target=target, **extra
    )


def shape(name: str, *, url=RECAPTCHA_SRC, wrapper=None, mid=None, **widget_extra):
    """The nodes of one shape. *wrapper* / *mid* are overrides for those frames."""
    wrap = {
        "x": 40,
        "y": 80,
        "width": 444,
        "height": 224,
        "border": 5,
        "padding": 7,
        **(wrapper or {}),
    }
    if name in ("same_site", "other_site"):
        outer = Nested("F-wrap", MAIN, WRAPPER, target=name == "other_site", **wrap)
        return [outer, widget("F-wrap", url=url, **widget_extra)]
    if name == "two_deep":
        first = {
            "x": 30,
            "y": 60,
            "width": 488,
            "height": 308,
            "border": 4,
            **(mid or {}),
        }
        second = {
            "x": 15,
            "y": 43,
            "width": 426,
            "height": 206,
            "border": 3,
            **(wrapper or {}),
        }
        return [
            Nested("F-mid", MAIN, "https://mid.test/", target=True, **first),
            Nested("F-wrap", "F-mid", WRAPPER, target=True, **second),
            widget("F-wrap", url=url, **widget_extra),
        ]
    assert name == "all_in_process"
    inner = {
        "x": 10,
        "y": 20,
        "width": 360,
        "height": 160,
        "border": 2,
        **(wrapper or {}),
    }
    return [
        Nested("F-mid", MAIN, "https://mid.test/", **{**wrap, **(mid or {})}),
        Nested("F-wrap", "F-mid", WRAPPER, **inner),
        widget("F-wrap", url=url, target=False, **widget_extra),
    ]


#: Where the widget's iframe is on the page for each shape, worked out by hand:
#: same_site / other_site: wrapper content box (40+5+7, 80+5+7) + (20, 28);
#: two_deep: (30+4, 60+4) + (15+3, 43+3) + (20, 28); all_in_process: the first
#: wrapper's content box + (10+2, 20+2) + (20, 28).
WHERE = {
    "same_site": (72, 120),
    "other_site": (72, 120),
    "two_deep": (72, 138),
    "all_in_process": (84, 142),
}
SHAPES = list(WHERE)


def the_tab(name: str, **kwargs) -> NestedTab:
    extra = {k: kwargs.pop(k) for k in ("url", "wrapper", "mid") if k in kwargs}
    return NestedTab(*shape(name, **extra, **kwargs.pop("widget", {})), **kwargs)


async def hit_of(tab):
    (hit,) = (await scan(tab)).hits
    return hit


class TestAWidgetInsideAFrameIsFound:
    @pytest.mark.parametrize("name", SHAPES)
    async def test_where_its_iframe_really_is(self, name):
        tab = the_tab(name)
        result = await scan(tab)
        (hit,) = result.hits
        assert (hit.type, hit.frame_id, hit.src) == (
            "recaptcha-v2",
            ANCHOR,
            RECAPTCHA_SRC,
        )
        assert (hit.iframe_x, hit.iframe_y) == WHERE[name]
        assert (hit.iframe_width, hit.iframe_height, hit.scale) == (304, 78, 1.0)
        assert hit.on_screen() and result.clickable() == [hit]

    @pytest.mark.parametrize("name", ["same_site", "other_site"])
    async def test_a_css_scale_on_the_wrapper_scales_the_checkbox_offset(self, name):
        tab = the_tab(name, wrapper={"scale": 0.5})
        hit = await hit_of(tab)
        # content box (40+0.5*12, 80+0.5*12) + 0.5 * (20, 28)
        assert (hit.iframe_x, hit.iframe_y) == (56, 100)
        assert (hit.iframe_width, hit.iframe_height, hit.scale) == (152, 39, 0.5)
        offset_x, offset_y = CHECKBOX_OFFSETS["recaptcha-v2"]
        assert hit.checkbox_point() == (56 + offset_x / 2, 100 + offset_y / 2)

    @pytest.mark.parametrize("name", SHAPES)
    async def test_the_page_scrolled_moves_it_in_the_viewport(self, name):
        tab = the_tab(name, scroll=(0, 50))
        x, y = WHERE[name]
        # the wrappers are in the page's flow: the whole tree is 50 px higher
        hit = await hit_of(tab)
        assert (hit.iframe_x, hit.iframe_y) == (x, y - 50)

    @pytest.mark.parametrize("name", ["same_site", "other_site", "two_deep"])
    async def test_a_wrapper_scrolled_inside_moves_it_too(self, name):
        tab = the_tab(name, wrapper={"scroll": (0, 12)})
        x, y = WHERE[name]
        hit = await hit_of(tab)
        assert (hit.iframe_x, hit.iframe_y) == (x, y - 12)

    @pytest.mark.parametrize("name", ["same_site", "other_site"])
    async def test_a_wrapper_that_shows_none_of_it_is_not_clickable(self, name):
        """The widget is 300 px down a wrapper that shows 100: its box is inside the
        page's viewport, and nothing a mouse event can reach."""
        tab = the_tab(
            name,
            wrapper={"height": 124},
            widget={"y": 300},
        )
        result = await scan(tab)
        (hit,) = result.hits
        assert hit.iframe_y == 92 + 300
        assert not hit.on_screen() and result.clickable() == []

    async def test_a_wrapper_scrolled_past_it_is_not_clickable(self):
        tab = the_tab("other_site", wrapper={"scroll": (0, 200)})
        result = await scan(tab)
        assert result.clickable() == []

    @pytest.mark.parametrize("name", SHAPES)
    async def test_a_widget_that_cannot_be_measured_is_skipped_alone(self, name):
        tab = the_tab(name)
        tab.node(ANCHOR).box_error = "Could not compute box model."
        result = await scan(tab)
        assert result.hits == [] and result.unmeasured == [ANCHOR]

    async def test_a_wrapper_that_cannot_be_measured_loses_only_its_widgets(self):
        tab = the_tab("other_site")
        tab.node("F-wrap").box_error = "Could not compute box model."
        tab.nodes.append(
            Nested(
                "F-direct",
                MAIN,
                TURNSTILE_SRC,
                x=10,
                y=20,
                width=300,
                height=65,
                target=True,
            )
        )
        result = await scan(tab)
        assert [hit.frame_id for hit in result.hits] == ["F-direct"]
        assert result.unmeasured == [ANCHOR]

    async def test_a_target_of_another_page_is_not_this_pages(self):
        """``Target.getTargets`` lists every tab's frames: one whose parent is not
        in this page's tree is not a widget of it."""
        tab = the_tab("other_site")
        tab.nodes.append(
            Nested("F-elsewhere", "SOME-OTHER-PAGES-FRAME", HCAPTCHA_SRC, target=True)
        )
        assert [hit.frame_id for hit in (await scan(tab)).hits] == [ANCHOR]

    @pytest.mark.parametrize("name", ["same_site", "other_site", "two_deep"])
    async def test_it_is_out_of_process_where_a_frame_is_a_target(self, name):
        assert (await scan(the_tab(name))).out_of_process is True

    async def test_a_page_in_one_process_needs_no_target_list(self):
        assert (await scan(the_tab("all_in_process"))).out_of_process is False

    @pytest.mark.parametrize("kind", ["turnstile", "recaptcha-v2", "hcaptcha"])
    async def test_every_provider_is_found_inside_a_wrapper(self, kind):
        src = {
            "turnstile": TURNSTILE_SRC,
            "recaptcha-v2": RECAPTCHA_SRC,
            "hcaptcha": HCAPTCHA_SRC,
        }[kind]
        hit = await hit_of(the_tab("two_deep", url=src))
        assert hit.type == kind

    async def test_a_page_with_a_wrapper_and_no_widget_costs_four_calls(self):
        """Nested frames that are not a provider's add nothing to what a scan sends."""
        tab = NestedTab(
            Nested(
                "F-ad", MAIN, "https://ads.test/", target=True, width=300, height=250
            ),
            Nested("F-ad2", "F-ad", "https://ads.test/inner", target=True),
        )
        result = await scan(tab)
        assert result.hits == []
        assert tab.methods() == [
            "Page.getFrameTree",
            "Target.getTargets",
            "Page.createIsolatedWorld",
            "Runtime.evaluate",
        ]

    async def test_each_frame_is_asked_in_the_session_of_the_document_that_holds_it(
        self,
    ):
        tab = the_tab("two_deep")
        await scan(tab)
        asked = [
            (f["method"], f.get("sessionId"), f["params"].get("frameId"))
            for f in tab.cdp_frames
            if f["method"] == "DOM.getFrameOwner"
        ]
        assert asked == [
            ("DOM.getFrameOwner", None, "F-mid"),
            ("DOM.getFrameOwner", "S-F-mid", "F-wrap"),
            ("DOM.getFrameOwner", "S-F-wrap", ANCHOR),
        ]
        assert tab.methods().count("Target.attachToTarget") == 2

    async def test_a_wrapper_is_attached_once_however_often_it_is_scanned(self):
        tab = the_tab("other_site")
        for _ in range(4):
            await scan(tab)
        assert tab.methods().count("Target.attachToTarget") == 1

    async def test_the_solved_check_runs_where_the_widgets_iframe_is(self):
        tab = the_tab("other_site")
        tab.node(ANCHOR).solved = True
        (hit,) = (await scan(tab)).hits
        assert hit.already_checked is True
        resolved = [f for f in tab.cdp_frames if f["method"] == "DOM.resolveNode"]
        assert [f.get("sessionId") for f in resolved] == ["S-F-wrap"]
        # every session a scan resolved in is released
        released = [
            f.get("sessionId")
            for f in tab.cdp_frames
            if f["method"] == "Runtime.releaseObjectGroup"
        ]
        assert set(released) == {None, "S-F-wrap"}


# ---------------------------------------------------------------------------
# The puzzle
# ---------------------------------------------------------------------------


class TestANestedPuzzle:
    @pytest.mark.parametrize("name", ["same_site", "other_site", "two_deep"])
    async def test_one_on_screen_is_reported_and_one_parked_is_not(self, name):
        for y, showing in ((150, True), (-10119, False)):
            tab = the_tab(name)
            tab.nodes.append(
                Nested(
                    "F-puzzle",
                    "F-wrap",
                    RECAPTCHA_BFRAME,
                    x=10,
                    y=y,
                    width=400,
                    height=580,
                    target=True,
                )
            )
            result = await scan(tab)
            assert result.challenge_showing is showing
            assert [hit.frame_id for hit in result.hits] == [ANCHOR]

    async def test_nothing_is_clicked_while_it_shows(self, monitor):
        tab = the_tab("other_site")
        tab.nodes.append(
            Nested(
                "F-puzzle",
                "F-wrap",
                RECAPTCHA_BFRAME,
                x=10,
                y=150,
                width=400,
                height=580,
                target=True,
            )
        )
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.4)
        assert presses(tab) == []
        tab.node("F-puzzle").y = -10119  # dismissed
        await until(lambda: presses(tab))


# ---------------------------------------------------------------------------
# The click
# ---------------------------------------------------------------------------


def expected_point(name: str) -> tuple[float, float]:
    x, y = WHERE[name]
    offset_x, offset_y = CHECKBOX_OFFSETS["recaptcha-v2"]
    return x + offset_x, y + offset_y


class TestTheClick:
    @pytest.mark.parametrize("name", SHAPES)
    async def test_the_press_reaches_the_widget(self, monitor, name):
        tab = the_tab(name)
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        await asyncio.sleep(0.1)
        assert tab.landed == [ANCHOR]
        (click,) = monitor.status("i1")["clicks"]
        ex, ey = expected_point(name)
        assert abs(click["clicked_at"]["x"] - ex) <= captcha_clicker.JITTER_PX
        assert abs(click["clicked_at"]["y"] - ey) <= captcha_clicker.JITTER_PX
        assert (click["type"], click["src"], click["attempt"]) == (
            "recaptcha-v2",
            RECAPTCHA_SRC,
            1,
        )

    @pytest.mark.parametrize("name", ["same_site", "other_site"])
    async def test_a_scaled_wrapper_is_pressed_where_the_checkbox_is(
        self, monitor, name
    ):
        tab = the_tab(name, wrapper={"scale": 0.5})
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        assert tab.landed == [ANCHOR]

    @pytest.mark.parametrize("name", ["same_site", "other_site", "two_deep"])
    async def test_a_scrolled_page_and_wrapper_are_pressed_where_it_is_now(
        self, monitor, name
    ):
        tab = the_tab(name, scroll=(0, 30))
        tab.node("F-wrap").scroll = (0, 12)
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        assert tab.landed == [ANCHOR]

    @pytest.mark.parametrize("name", SHAPES)
    async def test_a_top_page_element_over_the_wrapper_is_never_pressed(
        self, monitor, name
    ):
        tab = the_tab(name)
        x, y = expected_point(name)
        tab.overlays = [(MAIN, x - 40, y - 40, 80, 80)]
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.4)
        assert presses(tab) == []
        tab.overlays = []
        await until(lambda: presses(tab))
        assert tab.landed == [ANCHOR]

    @pytest.mark.parametrize("name", ["same_site", "other_site", "two_deep"])
    async def test_an_element_of_the_wrapper_over_the_widget_is_never_pressed(
        self, monitor, name
    ):
        tab = the_tab(name)
        # in the wrapper's own document: its viewport point of the checkbox
        tab.overlays = [("F-wrap", 20 + 10, 28 + 10, 60, 60)]
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.4)
        assert presses(tab) == []
        tab.overlays = []
        await until(lambda: presses(tab))
        assert tab.landed == [ANCHOR]

    async def test_a_page_that_scrolled_under_the_cursor_is_not_pressed(self, monitor):
        """The press re-checks that the widget is still under the point, through
        every wrapper: the wrapper scrolls as the mouse moves."""

        class Scrolls(NestedTab):
            def _reply(self, method, params):
                if (
                    method == "Input.dispatchMouseEvent"
                    and params["type"] == "mouseMoved"
                ):
                    self.node("F-wrap").scroll = (0, 100)
                return super()._reply(method, params)

        tab = Scrolls(*shape("other_site"))
        await_hit = await hit_of(tab)
        point = await captcha_clicker.aim(tab, await_hit)
        assert point is not None
        with pytest.raises(captcha_clicker.PageMoved):
            await captcha_clicker.press(tab, *point, await_hit)
        assert presses(tab) == []

    @pytest.mark.parametrize(
        ("name", "frame", "move"),
        [
            ("other_site", "F-wrap", {"y": 100}),
            ("other_site", "F-wrap", {"x": 10}),
            ("other_site", "F-wrap", {"scale": 0.5}),
            ("two_deep", "F-mid", {"y": 40}),
            ("two_deep", "F-wrap", {"y": 40}),
            ("two_deep", "F-mid", {"scale": 0.5}),
        ],
        ids=[
            "other-wrapper-down",
            "other-wrapper-right",
            "other-wrapper-scaled",
            "two-outer-down",
            "two-inner-down",
            "two-outer-scaled",
        ],
    )
    async def test_a_wrapper_that_moved_after_the_scan_is_never_pressed_through(
        self, name, frame, move
    ):
        """The point is still inside the wrapper after it moves, so the top page's
        own hit test still answers its ``<iframe>``: it is the whole chain, measured
        again, that says the widget is no longer there (the press would land on the
        wrapper's own document)."""

        class Moves(NestedTab):
            def _reply(self, method, params):
                if (
                    method == "Input.dispatchMouseEvent"
                    and params["type"] == "mouseMoved"
                ):
                    moved = self.node(frame)
                    for key, by in move.items():
                        setattr(
                            moved,
                            key,
                            by if key == "scale" else getattr(moved, key) + by,
                        )
                return super()._reply(method, params)

        # big enough that the point is still inside the wrapper once it has moved
        tab = Moves(
            *shape(
                name,
                wrapper={"width": 600, "height": 500},
                mid={"width": 700, "height": 600},
                y=200,
            )
        )
        hit = await hit_of(tab)
        point = await captcha_clicker.aim(tab, hit)
        assert point is not None
        with pytest.raises(captcha_clicker.PageMoved):
            await captcha_clicker.press(tab, *point, hit)
        assert presses(tab) == []
        assert tab.landed == []

    async def test_a_wrapper_that_did_not_move_is_pressed_through(self):
        tab = NestedTab(
            *shape(
                "two_deep",
                wrapper={"width": 600, "height": 500},
                mid={"width": 700, "height": 600},
                y=200,
            )
        )
        hit = await hit_of(tab)
        point = await captcha_clicker.aim(tab, hit)
        assert point is not None
        await captcha_clicker.press(tab, *point, hit)
        assert tab.landed == [ANCHOR]

    async def test_a_widget_with_no_wrapper_target_is_not_measured_again(self):
        """The same calls a widget with no wrapper that is a target of its own has
        always sent: the press re-check costs nothing there."""
        tab = the_tab("same_site")
        hit = await hit_of(tab)
        point = await captcha_clicker.aim(tab, hit)
        before = len(tab.cdp_frames)
        await captcha_clicker.press(tab, *point, hit)
        sent = [f["method"] for f in tab.cdp_frames[before:]]
        assert "DOM.getFrameOwner" not in sent
        assert "DOM.getBoxModel" not in sent

    async def test_the_checkbox_is_read_in_the_widgets_own_session(self, monitor):
        tab = the_tab("two_deep", widget={"checkbox": "idle"})
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        await asyncio.sleep(0.2)
        reads = [
            f
            for f in tab.cdp_frames
            if f["method"] == "Runtime.evaluate"
            and f["params"]["contextId"] != PAGE_WORLD
        ]
        assert reads and all(f["sessionId"] == f"S-{ANCHOR}" for f in reads)
        assert "#recaptcha-anchor" in reads[0]["params"]["expression"]
        # one session per frame that holds a document of the chain, each attached once
        assert tab.methods().count("Target.attachToTarget") == 3

    async def test_the_click_record_is_the_one_a_direct_widget_has(self, monitor):
        tab = the_tab("other_site")
        monitor.start("i1", manager_with(tab))
        await until(lambda: monitor.status("i1")["clicks"])
        (click,) = monitor.status("i1")["clicks"]
        assert set(click) >= {"type", "clicked_at", "src", "attempt", "timestamp"}


class TestAWrapperThatGoesAwayMidScan:
    """A wrapper's session ending costs the widgets inside it that scan, never the
    tab's records: ``-32001`` from a CHILD session is not "the tab is closed"."""

    @pytest.mark.parametrize("method", ["DOM.resolveNode", "Runtime.callFunctionOn"])
    async def test_the_tabs_records_and_the_cap_survive(
        self, monitor, monkeypatch, method
    ):
        class Replaced(NestedTab):
            gone = False

            def _reply(self, reply_method, params):
                if self.gone and self.session is not None and reply_method == method:
                    raise ProtocolException(
                        {"code": -32001, "message": "Session with given id not found."}
                    )
                return super()._reply(reply_method, params)

        for kind in RETRY_AFTER:
            monkeypatch.setitem(RETRY_AFTER, kind, 600.0)
        tab = Replaced(
            *shape("other_site"),
            Nested("F-direct", MAIN, RECAPTCHA_SRC, x=700, y=10, width=304, height=78),
        )
        monitor.start("i1", manager_with(tab))
        await until(lambda: len(presses(tab)) == 2)
        cap = captcha_clicker.MAX_ATTEMPTS
        records = monitor._widgets["i1"]
        assert len(records) == 2
        for record in records.values():
            record.clicks = cap
        before = dict(records)
        tab.gone = True
        await scans(tab, 4)
        assert records == before
        assert all(record.clicks == cap for record in records.values())
        tab.gone = False
        await scans(tab, 4)
        assert records == before
        assert len(presses(tab)) == 2  # the cap held: nothing was handed a fresh record

    async def test_the_widget_outside_the_wrapper_is_still_seen(self, monitor):
        class Replaced(NestedTab):
            def _reply(self, method, params):
                if self.session is not None and method == "DOM.resolveNode":
                    raise ProtocolException(
                        {"code": -32001, "message": "Session with given id not found."}
                    )
                return super()._reply(method, params)

        tab = Replaced(
            *shape("other_site"),
            Nested("F-direct", MAIN, RECAPTCHA_SRC, x=700, y=10, width=304, height=78),
        )
        seen = await monitor._scan_tab("i1", tab)
        assert seen == {"F-direct", ANCHOR}  # not set(): the tab is alive
        # the one it could not look at has no record to keep yet; the other has
        assert {frame for (_, frame) in monitor._widgets["i1"]} == {"F-direct"}


# ---------------------------------------------------------------------------
# The watcher
# ---------------------------------------------------------------------------

IDLE_METHODS = {
    "Page.enable",
    "Page.getFrameTree",
    "Target.getTargets",
    "Page.createIsolatedWorld",
    "Runtime.evaluate",
}


@pytest.fixture
def slow_poll(monkeypatch):
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 600.0)
    monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01)


class TestTheWatcherSeesANestedWidget:
    async def test_a_tab_with_only_a_nested_widget_is_not_left_idle(
        self, monitor, slow_poll
    ):
        """The widget's iframe appears inside a wrapper: Chrome's target event names
        the WRAPPER as its parent, which is no tab: every tab is told."""
        tab = NestedTab(target_id=MAIN, main=MAIN)
        tab.nodes.append(
            Nested(
                "F-wrap",
                MAIN,
                WRAPPER,
                x=40,
                y=80,
                width=444,
                height=224,
                border=5,
                padding=7,
                target=True,
            )
        )
        browser = FakeBrowser(tabs=[tab])
        manager = FakeBrowserManager(
            instances=[fake_instance("i1")], tabs={"i1": tab}, browsers={"i1": browser}
        )
        monitor.start("i1", manager)
        await until(lambda: "Target.getTargets" in tab.methods())
        await asyncio.sleep(0.3)  # many quiet sweeps
        assert presses(tab) == []
        before = collections.Counter(tab.methods())
        assert set(before) <= IDLE_METHODS

        tab.nodes.append(widget("F-wrap"))
        browser._deliver(
            target_event(
                cdp.target.TargetCreated,
                RECAPTCHA_SRC,
                target_id=ANCHOR,
                parent="F-wrap",
            )
        )
        await until(lambda: presses(tab))
        assert tab.landed == [ANCHOR]

    async def test_a_nested_frame_of_the_pages_own_process_wakes_its_tab(
        self, monitor, slow_poll
    ):
        tab = NestedTab(
            Nested(
                "F-wrap",
                MAIN,
                WRAPPER,
                x=40,
                y=80,
                width=444,
                height=224,
                border=5,
                padding=7,
            ),
        )
        monitor.start("i1", manager_with(tab))
        await until(lambda: "Target.getTargets" in tab.methods())
        await asyncio.sleep(0.3)
        assert presses(tab) == []

        tab.nodes.append(widget("F-wrap", target=False))
        tab._deliver(frame_navigated(RECAPTCHA_SRC, frame_id=ANCHOR, parent="F-wrap"))
        await until(lambda: presses(tab))
        assert tab.landed == [ANCHOR]

    async def test_a_parked_nested_widget_is_looked_at_without_the_frame_tree(
        self, monitor, monkeypatch
    ):
        """Off screen, it is parked: the next looks measure the frames the scan that
        parked it found, wrapper by wrapper, and ask neither Chrome's frame tree nor
        its target list."""
        monkeypatch.setattr(captcha_clicker, "PARK_AFTER", 0.0)
        monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 600.0)
        tab = the_tab("two_deep", wrapper={"scroll": (0, 200)})
        monitor.start("i1", manager_with(tab))
        await until(lambda: tab.methods().count("DOM.getFrameOwner") >= 9)
        trees = tab.methods().count("Page.getFrameTree")
        listings = tab.methods().count("Target.getTargets")
        await asyncio.sleep(0.3)
        assert tab.methods().count("Page.getFrameTree") == trees
        assert tab.methods().count("Target.getTargets") == listings
        assert presses(tab) == []
        tab.node("F-wrap").scroll = (0, 0)  # scrolled into view: the next look sees it
        await until(lambda: presses(tab))
        assert tab.landed == [ANCHOR]

    async def test_a_scan_with_only_non_provider_wrappers_stays_idle(
        self, monitor, slow_poll
    ):
        tab = NestedTab(
            Nested(
                "F-ad", MAIN, "https://ads.test/", target=True, width=300, height=250
            ),
        )
        monitor.start("i1", manager_with(tab))
        await until(lambda: "Target.getTargets" in tab.methods())
        await asyncio.sleep(0.3)
        assert collections.Counter(tab.methods()) == {
            "Page.enable": 1,
            "Page.getFrameTree": 1,
            "Target.getTargets": 1,
            "Page.createIsolatedWorld": 1,
            "Runtime.evaluate": 1,
        }
