"""T-26615: the captcha watcher costs next to nothing while a tab has no provider
frame, and still finds a widget that shows up late.

Before, every sweep (0.25 s) sent ``Page.getFrameTree`` and ``Target.getTargets``
to every tab, for as long as the browser lived: measured on headless Chrome 158,
**462 sends per idle tab per minute** (``Target.getTargets`` lists every target of
the browser, so N tabs made N identical calls per sweep). Now a tab nobody has seen
a provider frame on is left alone until

* Chrome says one arrived: ``Page.frameNavigated`` on the tab (an in-process frame,
  which is most of them under this product's launch flags) or ``Target.targetCreated``
  / ``targetInfoChanged`` on the browser connection (an out-of-process one);
* a tab it has not met appears (a local list, no CDP);
* or the safety poll comes round (``IDLE_POLL``), so a missed event costs seconds.

A tab that shows an unsolved widget is scanned every sweep, as before: the click
timers and the dropped-click check run on it.
"""

from __future__ import annotations

import asyncio
import collections

import pytest
from nodriver import cdp

from captcha_events import frame_navigated, target_event
from fakes import FakeBrowser, FakeBrowserManager, fake_instance
from stealth_chrome_devtools_mcp.embedded import (
    captcha_clicker,
    captcha_watch,
    tab_open,
)
from stealth_chrome_devtools_mcp.embedded.captcha_clicker import (
    FIRST_CLICK_AGE,
    RETRY_AFTER,
    CaptchaMonitor,
)
from test_captcha_clicker import (
    HCAPTCHA_SRC,
    MAIN,
    RECAPTCHA_SRC,
    TURNSTILE_SRC,
    CaptchaTab,
    frame,
    manager_with,
    mouse_events,
    presses,
    until,
)


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    """No waiting on the clock unless a test asks for it."""
    for kind in FIRST_CLICK_AGE:
        monkeypatch.setitem(FIRST_CLICK_AGE, kind, 0.0)
        monkeypatch.setitem(RETRY_AFTER, kind, 60.0)


@pytest.fixture()
def monitor():
    fresh = CaptchaMonitor(interval=0.01)
    yield fresh
    for instance_id in list(fresh._monitors):
        fresh.cleanup(instance_id)


#: What an idle, watched tab may be sent. Nothing here wakes a page or changes its
#: throttling: no ``Page.bringToFront``, no ``Emulation.*``, no lifecycle state.
#: ``Page.createIsolatedWorld`` + ``Runtime.evaluate`` are the look for a checkbox
#: IN the page (``captcha_checkbox``): two sends per scan of the tab, no more.
IDLE_METHODS = {
    "Page.enable",
    "Page.getFrameTree",
    "Target.getTargets",
    "Page.createIsolatedWorld",
    "Runtime.evaluate",
}


@pytest.fixture
def slow_poll(monkeypatch):
    """A safety poll that never comes inside a test, so only the events can wake
    a quiet tab."""
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 600.0, raising=False)
    monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01, raising=False)


@pytest.fixture
def quick_poll(monkeypatch):
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 0.2, raising=False)
    monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01, raising=False)


class TestAnIdleTabIsCheap:
    async def test_it_costs_no_cdp_between_polls(self, monitor, slow_poll):
        """Before: ``Page.getFrameTree`` + ``Target.getTargets`` every sweep
        (measured on headless Chrome: 462 sends per idle tab per minute)."""
        tab = CaptchaTab()
        monitor.start("i1", manager_with(tab))
        await until(lambda: "Page.getFrameTree" in tab.methods())
        await asyncio.sleep(0.5)  # ~50 sweeps at the monitor's 0.01 s
        assert collections.Counter(tab.methods()) == {
            "Page.enable": 1,
            "Page.getFrameTree": 1,
            "Target.getTargets": 1,
            "Page.createIsolatedWorld": 1,
            "Runtime.evaluate": 1,
        }

    async def test_a_poll_costs_one_frame_tree_per_tab_and_one_target_list(
        self, monitor, quick_poll
    ):
        tabs = [CaptchaTab(target_id=f"T-{n}") for n in range(3)]
        monitor.start("i1", manager_with(*tabs))
        await asyncio.sleep(1.0)
        trees = sum(t.methods().count("Page.getFrameTree") for t in tabs)
        listings = sum(t.methods().count("Target.getTargets") for t in tabs)
        assert trees >= 6, "the safety poll never ran"
        assert listings * 2 <= trees, (
            f"{listings} target listings for {trees} frame trees: "
            "Target.getTargets is browser-wide, so one per poll, not one per tab"
        )

    async def test_a_hot_tab_alone_keeps_the_fast_sweep(self, monitor, slow_poll):
        """A widget that is not solved is scanned every sweep, as before: its
        click timers and its dropped-click check depend on it."""
        tab = CaptchaTab(frame(covered=True))  # unsolved, never clickable
        monitor.start("i1", manager_with(tab))
        await until(lambda: tab.methods().count("Page.getFrameTree") >= 10)

    async def test_a_solved_widget_goes_quiet(self, monitor, slow_poll):
        tab = CaptchaTab(frame(solved=True))
        monitor.start("i1", manager_with(tab))
        await until(lambda: "Page.getFrameTree" in tab.methods())
        await asyncio.sleep(0.3)
        assert tab.methods().count("Page.getFrameTree") == 1

    async def test_nothing_that_wakes_or_throttles_a_tab_is_sent(
        self, monitor, quick_poll
    ):
        tab = CaptchaTab()
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.8)
        assert set(tab.methods()) <= IDLE_METHODS

    async def test_a_tab_that_cannot_be_armed_is_scanned_every_sweep(
        self, monitor, slow_poll
    ):
        """Events unavailable (``Page.enable`` refused): the old cadence, which
        needs none."""

        class NoEvents(CaptchaTab):
            def _reply(self, method, params):
                if method == "Page.enable":
                    raise RuntimeError("refused")
                return super()._reply(method, params)

        tab = NoEvents()
        monitor.start("i1", manager_with(tab))
        await until(lambda: tab.methods().count("Page.getFrameTree") >= 10)


# ---------------------------------------------------------------------------
# Still found when late
# ---------------------------------------------------------------------------


class TestALateWidgetIsFound:
    async def test_a_frame_event_wakes_a_quiet_tab(self, monitor, slow_poll):
        tab = CaptchaTab()
        monitor.start("i1", manager_with(tab))
        await until(lambda: "Page.getFrameTree" in tab.methods())
        await asyncio.sleep(0.3)  # many quiet sweeps
        assert presses(tab) == []

        tab.frames = [frame("recaptcha-v2", in_process=True)]
        tab._deliver(frame_navigated(RECAPTCHA_SRC))
        await until(lambda: monitor.status("i1")["clicks"])
        assert monitor.status("i1")["clicks"][0]["type"] == "recaptcha-v2"

    async def test_a_frame_that_is_not_a_provider_wakes_nothing(
        self, monitor, slow_poll
    ):
        tab = CaptchaTab()
        monitor.start("i1", manager_with(tab))
        # the first scan, whole: ``Target.getTargets`` is its last command
        await until(lambda: "Target.getTargets" in tab.methods())
        await asyncio.sleep(0.05)
        before = len(tab.methods())
        tab._deliver(frame_navigated("https://ads.test/frame.html"))
        await asyncio.sleep(0.2)
        assert len(tab.methods()) == before

    async def test_an_out_of_process_frame_event_on_the_browser_wakes_its_tab(
        self, monitor, slow_poll
    ):
        tab = CaptchaTab(target_id=MAIN)
        browser = FakeBrowser(tabs=[tab])
        manager = FakeBrowserManager(
            instances=[fake_instance("i1")],
            tabs={"i1": tab},
            browsers={"i1": browser},
        )
        monitor.start("i1", manager)
        await until(lambda: "Page.getFrameTree" in tab.methods())
        await asyncio.sleep(0.2)

        tab.frames = [frame("turnstile")]
        browser._deliver(target_event(cdp.target.TargetCreated, TURNSTILE_SRC))
        await until(lambda: presses(tab))

    async def test_a_missed_event_costs_at_most_one_safety_poll(
        self, monitor, quick_poll
    ):
        """Nothing is delivered: the poll finds it."""
        tab = CaptchaTab()
        monitor.start("i1", manager_with(tab))
        await until(lambda: "Page.getFrameTree" in tab.methods())
        tab.frames = [frame("hcaptcha", in_process=True)]
        loop = asyncio.get_running_loop()
        began = loop.time()
        await until(lambda: presses(tab), seconds=3.0)
        assert loop.time() - began <= captcha_clicker.IDLE_POLL + 0.5

    async def test_a_tab_opened_later_is_found_without_an_event(
        self, monitor, slow_poll
    ):
        first = CaptchaTab(target_id="T-1")
        browser = FakeBrowser(tabs=[first])
        manager = FakeBrowserManager(
            instances=[fake_instance("i1")],
            tabs={"i1": first},
            browsers={"i1": browser},
        )
        monitor.start("i1", manager)
        await until(lambda: "Page.getFrameTree" in first.methods())
        await asyncio.sleep(0.2)

        popup = CaptchaTab(frame("hcaptcha"), target_id="T-popup")
        browser.tabs.append(popup)  # what ``update_targets`` does for a new tab
        await until(lambda: presses(popup))

    async def test_the_vaults_sealed_tab_is_still_never_watched(
        self, monitor, slow_poll
    ):
        sealed = CaptchaTab(frame(), target_id="T-sealed")
        visible = CaptchaTab(target_id="T-2")
        browser = FakeBrowser(tabs=[sealed, visible])
        tab_open.mark_internal(browser, sealed)
        manager = FakeBrowserManager(
            instances=[fake_instance("i1")],
            tabs={"i1": visible},
            browsers={"i1": browser},
        )
        monitor.start("i1", manager)
        await until(lambda: "Page.getFrameTree" in visible.methods())
        sealed._deliver(frame_navigated(TURNSTILE_SRC))
        await asyncio.sleep(0.2)
        assert sealed.cdp_frames == []
        assert not sealed.handlers

    async def test_stopping_removes_the_listeners_it_added(self, monitor, slow_poll):
        tab = CaptchaTab()
        browser = FakeBrowser(tabs=[tab])
        manager = FakeBrowserManager(
            instances=[fake_instance("i1")],
            tabs={"i1": tab},
            browsers={"i1": browser},
        )
        monitor.start("i1", manager)
        await until(lambda: tab.handlers and browser.handlers)
        monitor.stop("i1")
        assert tab.handlers == []
        assert browser.handlers == []


@pytest.fixture
def parked(monkeypatch):
    """The safety poll never comes; a PARKED tab (one with a widget that cannot be
    clicked yet) is looked at again every quarter second."""
    monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 600.0, raising=False)
    monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01, raising=False)
    monkeypatch.setattr(captcha_clicker, "PARK_POLL", 0.25, raising=False)
    monkeypatch.setattr(captcha_clicker, "PARK_AFTER", 0.05, raising=False)


def trees(tab):
    return tab.methods().count("Page.getFrameTree")


async def parked_looks(tab, seconds):
    """Wait out the grace, then count for *seconds* the FULL scans (``Page.getFrameTree``:
    a parked tab sends none) and the looks (``Page.getLayoutMetrics``) of *tab*.

    Counted after the grace, not from the start: inside it the tab is hot and the
    monitor's 0.01 s interval is shorter than a Windows py3.11 clock tick (15.6 ms,
    which asyncio takes as ``clock_resolution``: a sleep shorter than it returns at
    once), so hundreds of scans in the grace are the test's interval, not the
    product's (``MIN_INTERVAL`` is 0.1 s)."""
    await asyncio.sleep(captcha_clicker.PARK_AFTER + 0.3)
    full, looks = trees(tab), tab.methods().count("Page.getLayoutMetrics")
    await asyncio.sleep(seconds)
    return (
        trees(tab) - full,
        tab.methods().count("Page.getLayoutMetrics") - looks,
    )


class TestAWidgetThatCannotBeClickedYetDoesNotKeepTheTabHot:
    """Review M1. A tab was hot (scanned every sweep, 5-6 sends each) while any
    widget on it was unsolved with attempts left, or any frame unmeasured: for a
    widget that is never clicked that is for the page's life, in every browser.
    Three shapes never got clicked and never cooled. Now only a widget that is
    clickable keeps the sweep; the others are parked and looked at again every
    ``PARK_POLL`` (scrolling raises no CDP event, so a poll is all there is)."""

    SECONDS = 1.0  # ~4 parked looks at PARK_POLL 0.25

    async def test_off_screen_unsolved(self, monitor, parked):
        tab = CaptchaTab(frame(y=5000))
        monitor.start("i1", manager_with(tab))
        full, looks = await parked_looks(tab, self.SECONDS)
        assert full == 0, f"{full} full scans of a parked tab in {self.SECONDS} s"
        assert 2 <= looks <= 5, f"{looks} looks in {self.SECONDS} s (PARK_POLL 0.25)"
        assert presses(tab) == []

    async def test_solved_and_scrolled_out_of_view(self, monitor, parked):
        """``_solved`` was asked only of a widget on screen, so a solved one
        scrolled away read as unsolved and stayed hot."""
        tab = CaptchaTab(frame(y=5000, solved=True))
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(self.SECONDS)
        assert trees(tab) == 1, f"{trees(tab)} scans of a solved widget"

    async def test_a_frame_with_no_box(self, monitor, parked):
        """``display: none`` or zero size (an invisible or interaction-only
        Turnstile): Chrome cannot compute its box model."""
        tab = CaptchaTab(
            frame(width=0, height=0, box_error="Could not compute box model")
        )
        monitor.start("i1", manager_with(tab))
        full, looks = await parked_looks(tab, self.SECONDS)
        assert full == 0, f"{full} full scans of a parked tab in {self.SECONDS} s"
        assert 2 <= looks <= 5, f"{looks} looks in {self.SECONDS} s (PARK_POLL 0.25)"

    async def test_a_widget_that_has_just_appeared_is_not_parked_yet(
        self, monitor, parked, monkeypatch
    ):
        """Measured on real Turnstile: its iframe is seen before its checkbox is on
        screen, and the click is due about a second later. A poll would add to that
        (the 1 s load-time budget failed at 1047 ms)."""
        monkeypatch.setattr(captcha_clicker, "PARK_AFTER", 5.0, raising=False)
        monkeypatch.setattr(captcha_clicker, "PARK_POLL", 5.0, raising=False)
        tab = CaptchaTab(frame(y=5000))
        monitor.start("i1", manager_with(tab))
        await until(lambda: trees(tab) >= 2)
        tab.frames[0]["y"] = 200  # laid out into place
        await until(lambda: presses(tab), seconds=0.5)

    async def test_one_that_scrolls_into_view_is_still_clicked(self, monitor, parked):
        tab = CaptchaTab(frame(y=5000))
        monitor.start("i1", manager_with(tab))
        await until(lambda: trees(tab) >= 2)
        tab.frames[0]["y"] = 200  # the page scrolled: Chrome says nothing
        await until(lambda: presses(tab), seconds=2.0)

    async def test_one_that_gets_a_box_is_still_clicked(self, monitor, parked):
        tab = CaptchaTab(frame(box_error="Could not compute box model"))
        monitor.start("i1", manager_with(tab))
        await until(lambda: trees(tab) >= 2)
        tab.frames[0]["box_error"] = None
        await until(lambda: presses(tab), seconds=2.0)

    async def test_a_clickable_widget_next_to_a_parked_one_keeps_the_sweep(
        self, monitor, parked
    ):
        """Hot is per tab: a widget that waits on its click timer is not parked."""
        waiting = frame("hcaptcha", frame_id="F-waits", y=200)
        far = frame("turnstile", frame_id="F-far", y=5000)
        tab = CaptchaTab(waiting, far)
        monitor.start("i1", manager_with(tab))
        await until(lambda: presses(tab))
        assert all(190 <= e["y"] < 300 for e in presses(tab))


class TestACoarseClockDoesNotSpinTheLoop:
    """CI: Windows py3.11, whose ``time.monotonic`` ticks every 15.6 ms. A parked or
    quiet tab must still be waited for, not polled in a tight loop: with the clock
    stepping 16 ms at a time the pause until the next sweep stays the interval (the
    real minimum is ``MIN_INTERVAL``, 0.1 s), never zero."""

    def test_the_pause_of_a_parked_tab_is_its_interval_on_a_coarse_clock(
        self, monkeypatch
    ):
        now = [1000.0]
        monkeypatch.setattr(captcha_clicker.time, "monotonic", lambda: now[0])
        monitor = CaptchaMonitor(interval=captcha_clicker.MIN_INTERVAL)
        monitor._intervals["i1"] = captcha_clicker.MIN_INTERVAL
        watch = monitor._watch("i1")
        watch.tab("t").recheck_at = now[0] + captcha_clicker.PARK_POLL
        watch.next_poll = now[0] + captcha_clicker.IDLE_POLL
        for began in (1000.0, 1000.016, 1000.032, 1000.047):
            now[0] = began  # a sweep that took no measurable time
            pause = monitor._pause("i1", began)
            assert captcha_clicker.MIN_INTERVAL * 0.9 <= pause <= 0.5, pause
        now[0] = 1000.047 + 0.016  # one tick later: what is left of the interval
        assert 0 < monitor._pause("i1", 1000.047) < captcha_clicker.MIN_INTERVAL


class TestAScanThatFailedIsTriedAgainSoon:
    """Review L6. The hint that woke a scan is cleared when the scan starts; a scan
    that failed (a tab mid-navigation: the typical case) never reached the code
    that decides hot or cold, so the tab sat cold until the 3 s poll."""

    async def test_a_failed_scan_after_a_frame_event_is_retried(self, monitor, parked):
        failures = []

        class Navigating(CaptchaTab):
            def _reply(self, method, params):
                if method == "Page.getFrameTree" and not failures and self.frames:
                    failures.append(method)
                    raise RuntimeError("Execution context was destroyed")
                return super()._reply(method, params)

        tab = Navigating()
        monitor.start("i1", manager_with(tab))
        await until(lambda: "Page.getFrameTree" in tab.methods())
        tab.frames = [frame("recaptcha-v2", in_process=True)]
        tab._deliver(frame_navigated(RECAPTCHA_SRC))
        await until(lambda: monitor.status("i1")["clicks"], seconds=2.0)
        assert failures, "the first scan was meant to fail"

    async def test_a_tab_that_keeps_failing_is_not_retried_forever(
        self, monitor, parked
    ):
        class Broken(CaptchaTab):
            def _reply(self, method, params):
                if method == "Page.getFrameTree":
                    raise RuntimeError("no such frame")
                return super()._reply(method, params)

        tab = Broken()
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(1.5)
        assert trees(tab) <= 6, f"{trees(tab)} scans of a tab that cannot be read"


class Restless(CaptchaTab):
    """A page that scrolls under the cursor: every mouse move finds the widget gone
    (``moves``: how many times it does, None for ever)."""

    def __init__(self, *frames, moves=None, **kwargs):
        super().__init__(*frames, **kwargs)
        self.moves = moves

    def _reply(self, method, params):
        if (
            method == "Input.dispatchMouseEvent"
            and params["type"] == "mouseMoved"
            and self.moves != 0
        ):
            for f in self.frames:
                f["y"] = 200 if f["y"] == 600 else 600
            self.moves = None if self.moves is None else self.moves - 1
        return super()._reply(method, params)


def moved(tab):
    return [e for e in mouse_events(tab) if e["type"] == "mouseMoved"]


class TestAWidgetThatCannotBeClickedIsLookedAtNotHammered:
    """Round 2, N1 and N3. A widget the page keeps moving (``PageMoved``) or that a
    banner covers is on screen, so it stayed hot: every 0.25 s sweep sent the aim, a
    synthetic mouse move and two more reads, for the life of the page (~2000 sends
    and 240 page-visible mouse moves a minute). Now it is parked like an off-screen
    one: looked at every ``PARK_POLL``."""

    async def test_a_page_that_never_stops_scrolling_is_not_clicked_at_every_sweep(
        self, monitor, parked, monkeypatch
    ):
        monkeypatch.setattr(captcha_clicker, "PARK_POLL", 0.5, raising=False)
        tab = Restless(frame())
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(1.5)
        assert presses(tab) == []
        assert monitor.status("i1")["clicks"] == []
        # 3 in a row, then one a PARK_POLL (~3 here); before: one a sweep (~20)
        assert len(moved(tab)) <= 8, f"{len(moved(tab))} mouse moves in 1.5 s"

    async def test_one_that_settles_is_clicked_with_its_first_attempt(
        self, monitor, parked, monkeypatch
    ):
        monkeypatch.setattr(captcha_clicker, "PARK_POLL", 0.2, raising=False)
        tab = Restless(frame(), moves=5)
        monitor.start("i1", manager_with(tab))
        await until(lambda: monitor.status("i1")["clicks"], seconds=3.0)
        assert monitor.status("i1")["clicks"][0]["attempt"] == 1

    async def test_a_covered_widget_is_parked(self, monitor, parked):
        tab = CaptchaTab(frame(covered=True))
        monitor.start("i1", manager_with(tab))
        # A covered widget needs the aim, so its look IS a full scan (``Known`` is
        # for a widget that is only waiting to be in view): one a PARK_POLL.
        full, _ = await parked_looks(tab, 1.0)
        assert 2 <= full <= 5, f"{full} scans in 1 s (PARK_POLL 0.25)"
        assert presses(tab) == []

    async def test_one_that_is_uncovered_is_clicked_at_the_next_look(
        self, monitor, parked
    ):
        tab = CaptchaTab(frame(covered=True))
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.5)
        tab.frames[0]["covered"] = False
        await until(lambda: monitor.status("i1")["clicks"], seconds=2.0)
        assert monitor.status("i1")["clicks"][0]["attempt"] == 1


class TestTheGraceBelongsToTheNewestWidget:
    """Round 2, N2. ``waiting_since`` was the tab's: it reset only when nothing was
    pending, so a tab that had parked an off-screen widget parked the next widget
    that appeared (a Turnstile frame is seen before it is laid out) at once."""

    async def test_a_widget_that_appears_on_a_parked_tab_gets_its_own_grace(
        self, monitor, parked, monkeypatch
    ):
        monkeypatch.setattr(captcha_clicker, "PARK_AFTER", 0.4, raising=False)
        monkeypatch.setattr(captcha_clicker, "PARK_POLL", 5.0, raising=False)
        old = frame(frame_id="F-old", y=5000, in_process=True)
        tab = CaptchaTab(old)
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(1.0)  # past its grace: parked
        mark = trees(tab)
        await asyncio.sleep(0.3)
        assert trees(tab) == mark, "the tab was meant to be parked"
        new = frame(frame_id="F-new", y=5000, in_process=True)
        tab.frames.append(new)
        tab._deliver(frame_navigated(TURNSTILE_SRC))
        await until(lambda: trees(tab) >= mark + 2)
        new["y"] = 200  # laid out into place inside its grace
        await until(lambda: presses(tab), seconds=1.0)

    def test_the_shipped_grace_is_kept(self, monkeypatch):
        """A fake clock and the shipped ``PARK_AFTER``: a pending widget keeps its tab
        hot for that long, then parks it (``PARK_AFTER = 0`` would pass none of the
        other nodes, which patch it)."""
        now = [1000.0]
        monkeypatch.setattr(captcha_watch.time, "monotonic", lambda: now[0])
        grace = captcha_clicker.PARK_AFTER
        assert 2.0 <= grace <= 10.0
        watch = captcha_watch.TabWatch()
        watch.settle(hot=False, pending={"f"}, park=1.0, grace=grace)
        assert watch.hot is True
        now[0] += grace - 0.1
        watch.settle(hot=False, pending={"f"}, park=1.0, grace=grace)
        assert watch.hot is True
        now[0] += 0.2
        watch.settle(hot=False, pending={"f"}, park=1.0, grace=grace)
        assert (watch.hot, watch.recheck_at) == (False, now[0] + 1.0)
        now[0] += 5.0  # a frame that is new starts its own
        watch.settle(hot=False, pending={"f", "g"}, park=1.0, grace=grace)
        assert watch.hot is True

    async def test_the_monitor_hands_the_shipped_grace_to_the_watch(
        self, monitor, monkeypatch
    ):
        monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 600.0, raising=False)
        monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01, raising=False)
        monkeypatch.setattr(captcha_clicker, "PARK_POLL", 5.0, raising=False)
        tab = CaptchaTab(frame(y=5000))
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.6)  # shipped PARK_AFTER (3 s): still hot, every sweep
        assert trees(tab) >= 20, f"{trees(tab)} scans in 0.6 s inside the grace"


PARK_SHAPES = [
    pytest.param({"y": 5000}, id="off-screen"),
    pytest.param({"box_error": "Could not compute box model"}, id="no-box"),
    pytest.param({"width": 0, "height": 0}, id="zero-size"),
]


class TestAParkedLookIsABoxNotAScan:
    """Round 2, N4. A look at a parked tab asks only where its widgets are now
    (``Page.getLayoutMetrics`` and a box each), not for the frame tree, the target
    list and ``SOLVED_JS`` run in the page's main world; the safety poll still
    runs those, so a widget solved off screen is found within ``IDLE_POLL``."""

    @pytest.mark.parametrize("shape", PARK_SHAPES)
    async def test_it_sends_no_scan(self, monitor, parked, shape):
        tab = CaptchaTab(frame(**shape))
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.5)  # past the grace
        before = collections.Counter(tab.methods())
        await asyncio.sleep(1.0)
        gained = collections.Counter(tab.methods()) - before
        assert gained["Page.getLayoutMetrics"] >= 2, dict(gained)
        for scan_only in (
            "Page.getFrameTree",
            "Target.getTargets",
            "DOM.resolveNode",
            "Runtime.callFunctionOn",
            "Runtime.releaseObjectGroup",
        ):
            assert gained[scan_only] == 0, dict(gained)

    async def test_the_poll_still_asks_whether_it_is_solved(
        self, monitor, parked, monkeypatch
    ):
        monkeypatch.setattr(captcha_clicker, "IDLE_POLL", 0.3, raising=False)
        tab = CaptchaTab(frame(y=5000))
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.5)
        tab.frames[0]["solved"] = True
        await asyncio.sleep(0.8)  # a poll has read it: solved, so cold
        mark = len(tab.methods())
        await asyncio.sleep(0.15)
        assert tab.methods()[mark:].count("Page.getLayoutMetrics") == 0

    async def test_a_widget_solved_off_screen_and_then_scrolled_in_is_not_clicked(
        self, monitor, parked
    ):
        tab = CaptchaTab(frame(y=5000))
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.5)
        tab.frames[0].update(y=200, solved=True)  # the look sees a box on screen...
        await asyncio.sleep(0.8)
        assert presses(tab) == []  # ...and a full scan, which reads the token

    async def test_one_that_comes_into_view_is_clicked_by_that_look(
        self, monitor, parked
    ):
        tab = CaptchaTab(frame(y=5000))
        monitor.start("i1", manager_with(tab))
        await asyncio.sleep(0.5)
        tab.frames[0]["y"] = 200
        await until(lambda: presses(tab), seconds=1.0)


class TestArmingATabLeaksNoListener:
    """Review L5. The ``Page.frameNavigated`` listener went on BEFORE ``Page.enable``
    was awaited, and only an ``Exception`` took it off again: a scan cancelled
    while arming (a closed instance, a stopped watcher) left it on the tab."""

    async def test_a_cancel_while_page_enable_is_awaited(self):
        tab = CaptchaTab()
        tab.delays["Page.enable"] = 30.0
        watch = captcha_watch.InstanceWatch(is_provider=lambda url: True, wake=bool)
        arming = asyncio.create_task(watch.arm_tab("T-1", tab, captcha_clicker._send))
        await until(lambda: "Page.enable" in tab.methods())
        arming.cancel()
        with pytest.raises(asyncio.CancelledError):
            await arming
        assert tab.handlers == []

    async def test_a_refused_page_enable_leaves_none_either(self):
        class Refuses(CaptchaTab):
            def _reply(self, method, params):
                if method == "Page.enable":
                    raise RuntimeError("refused")
                return super()._reply(method, params)

        tab = Refuses()
        watch = captcha_watch.InstanceWatch(is_provider=lambda url: True, wake=bool)
        await watch.arm_tab("T-1", tab, captcha_clicker._send)
        assert tab.handlers == []

    async def test_an_armed_tab_hears_a_provider_frame(self):
        tab = CaptchaTab()
        heard = []
        watch = captcha_watch.InstanceWatch(
            is_provider=lambda url: url == TURNSTILE_SRC, wake=lambda: heard.append(1)
        )
        await watch.arm_tab("T-1", tab, captcha_clicker._send)
        tab._deliver(frame_navigated(TURNSTILE_SRC))
        assert heard == [1]


class TestTheSharedTargetListHoldsNobodyUp:
    async def test_a_tab_whose_listing_stalls_does_not_hold_the_others(self, monitor):
        """One ``Target.getTargets`` serves every tab of a sweep, asked through the
        first tab to need it. If that tab's answer never comes, the others ask
        through their own tabs instead of waiting out its ``SEND_TIMEOUT``."""
        stalled = CaptchaTab(target_id="T-1")
        stalled.delays["Target.getTargets"] = 30.0
        healthy = CaptchaTab(frame("hcaptcha"), target_id="T-2")
        monitor.start("i1", manager_with(stalled, healthy))
        await until(lambda: presses(healthy), seconds=2.0)


def test_every_url_here_is_a_provider_frame():
    """The late-widget nodes hand the monitor URLs it must classify as providers."""
    for url in (TURNSTILE_SRC, RECAPTCHA_SRC, HCAPTCHA_SRC):
        assert captcha_clicker.classify(url) in captcha_clicker.SUPPORTED_TYPES
