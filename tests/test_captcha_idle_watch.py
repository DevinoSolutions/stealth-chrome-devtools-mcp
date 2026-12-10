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
from stealth_chrome_devtools_mcp.embedded import captcha_clicker, tab_open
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
IDLE_METHODS = {"Page.enable", "Page.getFrameTree", "Target.getTargets"}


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
        await until(lambda: "Page.getFrameTree" in tab.methods())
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
