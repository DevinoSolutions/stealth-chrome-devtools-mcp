"""The frame walk and the coordinate chain of ``captcha_frames``, in numbers (no browser).

A widget inside wrappers is measured one frame at a time, each in the session of the
local root holding its parent's document, and composed into the top viewport. The
page here is ``tests/captcha_nested.py``'s double; the shapes are the ones
``tests/test_captcha_nested.py`` clicks through.
"""

from __future__ import annotations

import pytest
from nodriver import cdp

from captcha_nested import Nested, NestedTab
from stealth_chrome_devtools_mcp.embedded import captcha_clicker, captcha_frames
from stealth_chrome_devtools_mcp.embedded.captcha_frames import (
    MAX_DEPTH,
    Measurer,
    Unmeasured,
    lands_through,
    provider_frames,
    sessions_of,
)
from stealth_chrome_devtools_mcp.embedded.captcha_geometry import Level, Step
from test_captcha_clicker import MAIN, RECAPTCHA_SRC, TURNSTILE_SRC

WRAPPER = "https://wrapper.test/frame"


def wrapper(frame_id="F-wrap", parent=MAIN, **extra):
    fields = {
        "x": 40,
        "y": 80,
        "width": 444,
        "height": 224,
        "border": 5,
        "padding": 7,
        **extra,
    }
    return Nested(frame_id, parent, WRAPPER, **fields)


def widget(parent="F-wrap", frame_id="F-anchor", url=RECAPTCHA_SRC, **extra):
    fields = {"x": 20, "y": 28, "width": 304, "height": 78, "target": True, **extra}
    return Nested(frame_id, parent, url, **fields)


async def walk(tab):
    return await provider_frames(
        tab,
        lambda t: captcha_clicker._own_targets(t),
        captcha_clicker._send,
        captcha_clicker.classify,
    )


async def place(tab, frame_id="F-anchor"):
    _, paths, _ = await walk(tab)
    return await Measurer(tab, captcha_clicker._send).place(paths[frame_id])


class TestTheFrameWalk:
    async def test_a_widget_in_a_wrapper_of_the_pages_own_process(self):
        tab = NestedTab(wrapper(), widget())
        frames, paths, out_of_process = await walk(tab)
        assert frames == [("recaptcha-v2", "F-anchor", RECAPTCHA_SRC)]
        assert paths["F-anchor"] == (
            Step("F-wrap", None, False),
            Step("F-anchor", None, True),
        )
        assert out_of_process is True

    async def test_a_widget_in_a_wrapper_of_a_process_of_its_own(self):
        tab = NestedTab(wrapper(target=True), widget())
        _, paths, _ = await walk(tab)
        assert paths["F-anchor"] == (
            Step("F-wrap", None, True),
            Step("F-anchor", "F-wrap", True),
        )

    async def test_a_widget_two_wrappers_deep(self):
        tab = NestedTab(
            wrapper("F-mid", target=True),
            wrapper("F-wrap", parent="F-mid", target=True),
            widget(),
        )
        _, paths, _ = await walk(tab)
        assert paths["F-anchor"] == (
            Step("F-mid", None, True),
            Step("F-wrap", "F-mid", True),
            Step("F-anchor", "F-wrap", True),
        )

    async def test_a_page_all_in_one_process_needs_no_target_to_be_found(self):
        tab = NestedTab(wrapper(), widget(target=False))
        frames, paths, out_of_process = await walk(tab)
        assert [f[1] for f in frames] == ["F-anchor"]
        assert paths["F-anchor"] == (
            Step("F-wrap", None, False),
            Step("F-anchor", None, False),
        )
        assert out_of_process is False

    async def test_a_direct_child_is_a_chain_of_one(self):
        tab = NestedTab(widget(parent=MAIN, url=TURNSTILE_SRC))
        _, paths, _ = await walk(tab)
        assert paths["F-anchor"] == (Step("F-anchor", None, True),)
        assert captcha_frames.direct("F-x") == (Step("F-x", None, False),)

    async def test_the_two_frames_of_one_widget_share_their_wrapper(self):
        from test_captcha_clicker import RECAPTCHA_BFRAME

        tab = NestedTab(
            wrapper(target=True),
            widget(),
            widget(frame_id="F-puzzle", url=RECAPTCHA_BFRAME),
        )
        frames, paths, _ = await walk(tab)
        assert [(k, f) for k, f, _ in frames] == [
            ("recaptcha-v2", "F-anchor"),
            ("challenge", "F-puzzle"),
        ]
        assert paths["F-anchor"][0] == paths["F-puzzle"][0]

    async def test_a_frame_of_another_page_is_not_in_this_ones_walk(self):
        tab = NestedTab(wrapper(target=True), widget())
        tab.nodes.append(widget(parent="SOMEBODY-ELSES", frame_id="F-foreign"))
        tab.nodes.append(widget(parent="F-foreign", frame_id="F-below-foreign"))
        frames, _, _ = await walk(tab)
        assert [f[1] for f in frames] == ["F-anchor"]

    async def test_a_listing_that_loops_is_not_followed_forever(self):
        tab = NestedTab(
            widget(parent="F-b", frame_id="F-a"), widget(parent="F-a", frame_id="F-b")
        )
        frames, _, _ = await walk(tab)
        assert frames == []

    async def test_a_chain_deeper_than_any_page_is_dropped(self):
        nodes = [wrapper("F-0", target=True)]
        nodes.extend(
            wrapper(f"F-{depth}", parent=f"F-{depth - 1}", target=True)
            for depth in range(1, MAX_DEPTH + 1)
        )
        nodes.append(widget(parent=f"F-{MAX_DEPTH}"))
        frames, _, _ = await walk(NestedTab(*nodes))
        assert frames == []

    async def test_a_frame_in_the_tabs_own_tree_is_not_listed_twice(self):
        """A frame both lists name is the tab's own frame, not a target."""
        tab = NestedTab(widget(parent=MAIN, target=False))
        original = tab._reply

        def with_a_target_for_it(method, params):
            reply = original(method, params)
            if method == "Target.getTargets":
                reply["targetInfos"].append(
                    {
                        "targetId": "F-anchor",
                        "type": "iframe",
                        "title": RECAPTCHA_SRC,
                        "url": RECAPTCHA_SRC,
                        "attached": False,
                        "canAccessOpener": False,
                        "browserContextId": "C",
                        "parentFrameId": MAIN,
                    }
                )
            return reply

        tab._reply = with_a_target_for_it
        frames, paths, out_of_process = await walk(tab)
        assert len(frames) == 1
        assert paths["F-anchor"] == (Step("F-anchor", None, False),)
        assert out_of_process is False

    async def test_a_page_with_no_provider_asks_for_the_two_lists_only(self):
        tab = NestedTab(Nested("F-ad", MAIN, "https://ads.test/", target=True))
        assert (await walk(tab))[0] == []
        assert tab.methods() == ["Page.getFrameTree", "Target.getTargets"]


class TestTheCoordinateChain:
    async def test_a_wrapper_of_the_same_process_is_already_in_top_coordinates(self):
        placed = await place(NestedTab(wrapper(), widget()))
        assert (placed.x, placed.y, placed.width, placed.height) == (72, 120, 304, 78)
        assert placed.scale == 1.0
        assert placed.levels == ()  # one hit test answers it
        assert placed.owner == placed.iframe == 1001  # the widget's own iframe
        assert placed.session is None
        # the wrapper's content box (40+5+7, 80+5+7) 420x200
        assert placed.clip == (52, 92, 472, 292)

    async def test_a_wrapper_of_another_process_adds_its_content_origin(self):
        tab = NestedTab(wrapper(target=True), widget())
        placed = await place(tab)
        assert (placed.x, placed.y, placed.width, placed.height) == (72, 120, 304, 78)
        assert placed.owner == 1000  # the top document answers the WRAPPER's iframe
        assert placed.iframe == 1001
        assert placed.session == "S-F-wrap"
        assert placed.levels == (Level("S-F-wrap", 52, 92, 1.0, 1001),)

    async def test_a_scale_on_the_wrapper_scales_everything_inside_it(self):
        tab = NestedTab(wrapper(target=True, scale=0.5), widget())
        placed = await place(tab)
        # content origin (40 + 0.5 * 12, 80 + 0.5 * 12) + 0.5 * (20, 28)
        assert (placed.x, placed.y, placed.width, placed.height) == (56, 100, 152, 39)
        assert placed.scale == 0.5
        assert placed.levels == (Level("S-F-wrap", 46, 86, 0.5, 1001),)
        assert placed.clip == (46, 86, 256, 186)

    async def test_two_scaled_wrappers_multiply(self):
        tab = NestedTab(
            wrapper("F-mid", target=True, scale=0.5, width=500, height=400),
            wrapper("F-wrap", parent="F-mid", target=True, scale=0.5, x=0, y=0),
            widget(x=0, y=0),
        )
        placed = await place(tab)
        assert placed.scale == 0.25
        assert (placed.width, placed.height) == (76, 19.5)

    async def test_a_wrapper_scrolled_inside_moves_what_is_in_it(self):
        tab = NestedTab(wrapper(target=True, scroll=(0, 12)), widget())
        placed = await place(tab)
        assert (placed.x, placed.y) == (72, 108)

    async def test_the_page_scrolled_moves_everything(self):
        tab = NestedTab(wrapper(target=True), widget(), scroll=(0, 50))
        placed = await place(tab)
        assert (placed.x, placed.y) == (72, 70)
        assert placed.levels == (Level("S-F-wrap", 52, 42, 1.0, 1001),)

    async def test_three_frames_make_two_levels_and_an_intersection_of_boxes(self):
        tab = NestedTab(
            wrapper(
                "F-mid",
                target=True,
                x=30,
                y=60,
                width=488,
                height=308,
                border=4,
                padding=0,
            ),
            wrapper(
                "F-wrap",
                parent="F-mid",
                target=True,
                x=15,
                y=43,
                width=426,
                height=206,
                border=3,
                padding=0,
            ),
            widget(),
        )
        placed = await place(tab)
        assert (placed.x, placed.y) == (72, 138)
        assert placed.levels == (
            Level("S-F-mid", 34, 64, 1.0, 1001),
            Level("S-F-wrap", 52, 110, 1.0, 1002),
        )
        assert placed.owner == 1000
        # inside both wrappers' content boxes: (34,64)-(510,360) and (52,110)-(472,310)
        assert placed.clip == (52, 110, 472, 310)

    async def test_a_widget_the_wrapper_clips_is_reported_where_it_is(self):
        tab = NestedTab(wrapper(target=True, height=124), widget(y=300))
        placed = await place(tab)
        assert placed.y == 92 + 300
        assert placed.clip == (52, 92, 472, 192)

    async def test_a_frame_without_a_box_is_unmeasured_and_the_rest_are_not(self):
        tab = NestedTab(wrapper(target=True), widget(), widget(frame_id="F-two"))
        tab.node("F-two").box_error = "Could not compute box model."
        _, paths, _ = await walk(tab)
        measurer = Measurer(tab, captcha_clicker._send)
        assert (await measurer.place(paths["F-anchor"])).x == 72
        with pytest.raises(Unmeasured):
            await measurer.place(paths["F-two"])
        with pytest.raises(Unmeasured):  # remembered: not asked again this scan
            await measurer.place(paths["F-two"])
        assert tab.methods().count("DOM.getBoxModel") == 3  # wrapper, anchor, F-two

    async def test_a_wrapper_without_a_box_loses_every_frame_below_it(self):
        tab = NestedTab(wrapper(target=True), widget(), widget(frame_id="F-two"))
        tab.node("F-wrap").box_error = "Could not compute box model."
        _, paths, _ = await walk(tab)
        measurer = Measurer(tab, captcha_clicker._send)
        for frame_id in ("F-anchor", "F-two"):
            with pytest.raises(Unmeasured):
                await measurer.place(paths[frame_id])
        assert tab.methods().count("DOM.getBoxModel") == 1

    async def test_a_wrapper_that_cannot_be_attached_to_is_unmeasured(self):
        tab = NestedTab(wrapper(target=True), widget())
        _, paths, _ = await walk(tab)
        tab.node("F-wrap").target = False  # Chrome: "No target with given id"
        with pytest.raises(Unmeasured):
            await Measurer(tab, captcha_clicker._send).place(paths["F-anchor"])

    async def test_each_wrapper_is_attached_once_per_tab(self):
        tab = NestedTab(wrapper(target=True), widget(), widget(frame_id="F-two"))
        _, paths, _ = await walk(tab)
        for _ in range(3):
            measurer = Measurer(tab, captcha_clicker._send)
            for frame_id in ("F-anchor", "F-two"):
                await measurer.place(paths[frame_id])
        assert tab.methods().count("Target.attachToTarget") == 1
        assert sessions_of(tab).ids == {"F-wrap": "S-F-wrap"}

    async def test_a_session_chrome_lost_is_attached_anew(self):
        tab = NestedTab(wrapper(target=True), widget())
        _, paths, _ = await walk(tab)
        await Measurer(tab, captcha_clicker._send).place(paths["F-anchor"])
        sessions_of(tab).forget("S-F-wrap")
        await Measurer(tab, captcha_clicker._send).place(paths["F-anchor"])
        assert tab.methods().count("Target.attachToTarget") == 2


class UnhashableTab(NestedTab):
    """nodriver's ``Tab`` defines ``__eq__`` and so is not hashable: a book keyed by
    the tab object fails on a real browser and passes on a double that is."""

    __hash__ = None  # type: ignore[assignment]

    def __eq__(self, other):
        return self is other


class TestTheSessionBook:
    async def test_a_tab_that_is_not_hashable_has_a_book(self):
        tab = UnhashableTab(wrapper(target=True), widget())
        with pytest.raises(TypeError):
            hash(tab)
        placed = await place(tab)
        assert placed.levels
        assert sessions_of(tab) is sessions_of(tab)
        assert sessions_of(tab).ids == {"F-wrap": "S-F-wrap"}

    async def test_two_tabs_have_two_books_and_a_closed_tab_leaves_none(self):
        import gc

        first, second = UnhashableTab(), UnhashableTab()
        assert sessions_of(first) is not sessions_of(second)
        key = id(first)
        assert key in captcha_frames._BOOKS
        del first
        gc.collect()
        assert key not in captcha_frames._BOOKS
        assert id(second) in captcha_frames._BOOKS


class TestTheHitTest:
    async def hit(self, tab, frame_id="F-anchor"):
        result = await captcha_clicker.scan(tab)
        return next(h for h in result.hits if h.frame_id == frame_id)

    async def test_a_chain_of_targets_is_answered_level_by_level(self):
        tab = NestedTab(
            wrapper(
                "F-mid",
                target=True,
                x=30,
                y=60,
                width=488,
                height=308,
                border=4,
                padding=0,
            ),
            wrapper(
                "F-wrap",
                parent="F-mid",
                target=True,
                x=15,
                y=43,
                width=426,
                height=206,
                border=3,
                padding=0,
            ),
            widget(),
        )
        hit = await self.hit(tab)
        cx, cy = hit.checkbox_point()
        assert await lands_through(tab, captcha_clicker._send, hit, cx, cy)
        asked = [
            f["sessionId"]
            for f in tab.cdp_frames
            if f["method"] == "DOM.getNodeForLocation"
        ]
        assert asked == ["S-F-mid", "S-F-wrap"]

    async def test_a_point_outside_the_widget_does_not_land_through(self):
        tab = NestedTab(wrapper(target=True), widget())
        hit = await self.hit(tab)
        cx, cy = hit.checkbox_point()
        assert not await lands_through(tab, captcha_clicker._send, hit, cx + 400, cy)

    async def test_a_wrapper_session_that_is_gone_answers_no_and_is_dropped(self):
        tab = NestedTab(wrapper(target=True), widget())
        hit = await self.hit(tab)
        original = tab._reply

        def gone(method, params):
            if method == "DOM.getNodeForLocation" and tab.session:
                raise captcha_frames.ProtocolException(
                    {"code": captcha_frames.SESSION_GONE, "message": "gone"}
                )
            return original(method, params)

        tab._reply = gone
        cx, cy = hit.checkbox_point()
        assert not await lands_through(tab, captcha_clicker._send, hit, cx, cy)
        assert sessions_of(tab).ids == {}

    async def test_an_overlay_in_the_wrapper_is_not_the_widget(self):
        tab = NestedTab(wrapper(target=True), widget())
        hit = await self.hit(tab)
        tab.overlays = [("F-wrap", 0, 0, 400, 200)]
        cx, cy = hit.checkbox_point()
        assert not await lands_through(tab, captcha_clicker._send, hit, cx, cy)

    async def test_a_hit_without_levels_lands_through_without_asking(self):
        tab = NestedTab(wrapper(), widget())
        hit = await self.hit(tab)
        before = len(tab.cdp_frames)
        assert await lands_through(tab, captcha_clicker._send, hit, 0, 0)
        assert len(tab.cdp_frames) == before


class TestTheGeometryOfAChain:
    async def hit(self, tab):
        (hit,) = (await captcha_clicker.scan(tab)).hits
        return hit

    async def test_the_checkbox_must_be_inside_every_wrapper_that_shows_it(self):
        shown = await self.hit(NestedTab(wrapper(target=True), widget()))
        assert shown.on_screen() and shown.visible()
        # a wrapper that shows 20 px: the widget's box is in the page's viewport
        clipped = await self.hit(
            NestedTab(wrapper(target=True, height=44), widget(y=100))
        )
        assert not clipped.on_screen() and not clipped.visible()

    async def test_a_frame_partly_in_a_wrapper_is_visible_with_its_checkbox_out(self):
        tab = NestedTab(wrapper(target=True, height=44), widget(y=0, height=200))
        hit = await self.hit(tab)
        assert hit.visible()  # its top is inside the wrapper's 20 px
        assert not hit.on_screen()  # its checkbox, 30 px down, is not

    async def test_a_direct_widget_has_no_clip_and_no_levels(self):
        hit = await self.hit(NestedTab(widget(parent=MAIN, x=10, y=20)))
        assert hit.clip is None and hit.levels == ()
        assert (hit.iframe_x, hit.iframe_y) == (10, 20)

    async def test_the_old_record_still_builds(self):
        """``captcha_checkbox`` builds hits of its own with none of the new fields."""
        from stealth_chrome_devtools_mcp.embedded.captcha_geometry import CaptchaHit

        record = CaptchaHit("x", "f", 1, 2, 3, 4, "s", False)
        assert record.clip is None and record.levels == ()


def test_the_nodriver_commands_it_sends_exist():
    """Names the module sends are nodriver's own."""
    for name in (
        "get_frame_owner",
        "get_box_model",
        "resolve_node",
        "get_node_for_location",
    ):
        assert hasattr(cdp.dom, name)
