"""Which tabs the captcha monitor scans now, and what tells it to (T-26615).

The monitor used to scan EVERY tab EVERY sweep (0.25 s): ``Page.getFrameTree`` and
``Target.getTargets`` per tab, measured on headless Chrome 158 at **462 CDP sends per
idle tab per minute**, for as long as the browser lived, now that every browser is
watched without anyone asking. A tab with no provider frame needs none of that. This
module holds what lets the monitor leave such a tab alone and still be told the moment
that changes:

* **hot**: the last scan saw an unsolved widget (or a puzzle, or a frame it could not
  measure yet). Scanned every sweep, as ever: its click timers and the dropped-click
  check run on it.
* **parked**: for ``PARK_AFTER`` the last scans saw a widget that cannot be clicked
  YET (off screen; a frame with no box: ``display: none``, zero size; covered by a
  banner; or one the page keeps moving from under the cursor) and none that can
  (until then the tab is hot: a widget just appeared is still being laid out; the
  grace is counted from the NEWEST such widget). Looked at again every ``PARK_POLL``
  and on an event, not every sweep: scrolling raises no CDP event, so a poll is all
  there is. The look is a ``Known`` one (``Page.getLayoutMetrics`` and a box per
  frame) unless a widget is blocked; the safety poll is the full scan, and the one
  that asks whether a widget is solved.
* **cold**: anything else. Not scanned until Chrome says a provider frame arrived
  (below), a tab it has not met shows up, or the safety poll comes round.

**What Chrome tells it.** ``Page.frameNavigated`` on the tab, for a frame of the
tab's own process (under this product's launch flags most provider iframes are:
``--disable-features=IsolateOrigins,site-per-process``), and
``Target.targetCreated`` / ``targetInfoChanged`` on the browser connection, for an
iframe target of its own (``arm_popups`` already switches Target discovery on, so
nothing new is asked of Chrome there). A widget below a wrapper frame is told the
same way: its target's parent is the wrapper, which is no tab's top frame, so every
tab is hinted (``InstanceWatch.hint``) and the scan that follows finds it at any
depth (``captcha_frames``). ``Page.enable`` is the one command a tab is
sent for it, once. Both are only HINTS: an event wakes a scan, and the scan decides
what is on the page, so an event of a frame that is no widget costs one scan and a
missed one costs at most ``IDLE_POLL`` (the poll scans every tab regardless). A tab
whose events cannot be had (``Page.enable`` refused, a session that changed since)
is never cold: it is scanned every sweep, as before.

No listener is put on a child session: ``captcha_clicker._read_state`` explains that
nodriver hands a child session's events to the tab's own handlers.
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from nodriver import cdp

from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Sequence

    from nodriver import Browser, Tab

    from stealth_chrome_devtools_mcp.embedded.captcha_geometry import ScanResult, Step

#: A tab whose arming failed is tried again after this long, not on every sweep.
REARM_AFTER = 10.0

#: How many times in a row a scan that failed is tried again soon (a tab mid-
#: navigation answers the next one) before the safety poll is left to find it.
RETRIES = 3


def harvest(
    running: dict[str, asyncio.Task[set[str] | None]],
    answered: dict[str, set[str]],
) -> None:
    """Take the scans that have ended off *running* into *answered* (a tab
    whose scan failed or was cancelled has no answer: its older one goes)."""
    for key, task in list(running.items()):
        if task.done():
            del running[key]
            seen = None if task.cancelled() else task.result()
            if seen is None:
                answered.pop(key, None)
            else:
                answered[key] = seen


def forget_gone(
    widgets: dict[tuple[str, str], object],
    tabs: Collection[str],
    answered: dict[str, set[str]],
    running: dict[str, asyncio.Task[set[str] | None]],
) -> None:
    """Drop the records of widgets that are gone. A widget that is gone may come
    back (a reset re-renders it in a NEW frame, so it is a new key anyway): forget
    it once its tab answered without it and has no scan in flight, or its tab is
    gone; a tab that failed forgets nothing. A tab whose every scan outlives the
    interval always has one in flight, so there a gone widget's record stays (with
    its click count) until a scan ends inside the wait or the tab closes."""
    for tab_key, frame_id in list(widgets):
        if tab_key not in tabs or (
            tab_key in answered
            # a scan of this tab still running may have recorded this widget
            # since the one that answered: forget nothing on the older word
            and tab_key not in running
            and frame_id not in answered[tab_key]
        ):
            del widgets[(tab_key, frame_id)]


@dataclass(frozen=True)
class Known:
    """What a look at a parked tab takes from the scan that parked it, instead of
    asking Chrome again: the ``(kind, frame_id, url)`` of the frames still waiting
    (all unsolved, or they would not be) and whether any is out of process."""

    frames: tuple[tuple[str, str, str], ...]
    out_of_process: bool
    #: Each frame's chain from the top document (``(frame_id, steps)``): a frame
    #: with none is a child of the top document.
    paths: tuple[tuple[str, tuple[Step, ...]], ...] = ()


@dataclass(eq=False)
class TabWatch:
    """How one tab is watched."""

    #: The last scan saw something still to click (or a puzzle, or an unmeasured frame).
    hot: bool = False
    #: Chrome said a provider frame arrived since the last scan began.
    hint: bool = False
    #: ...and it was an out-of-process one, which only ``Target.getTargets`` lists.
    listing: bool = False
    #: The last scan found an out-of-process provider frame, so the next needs the list.
    out_of_process: bool = False
    #: The tab and session its ``Page.frameNavigated`` listener was put on.
    tab: Tab | None = None
    session_id: object = None
    listener: Callable[..., None] | None = None
    rearm_at: float = 0.0
    #: ``time.monotonic()`` at which a parked (or just failed) tab is looked at
    #: again; 0.0 when it is neither.
    recheck_at: float = 0.0
    failures: int = 0
    #: Per frame id still waiting to become clickable: ``time.monotonic()`` it first
    #: was seen waiting.
    waiting: dict[str, float] = field(default_factory=dict)
    #: Set while the tab is parked with nothing blocked (``look``).
    known: Known | None = None

    def armed(self, tab: Tab) -> bool:
        """Whether *tab*'s events reach this watch: the listener is on THIS tab object,
        in the session it was armed in (a re-attached tab has a new session, in which
        ``Page`` is not enabled)."""
        return (
            self.listener is not None
            and self.tab is tab
            and self.session_id == getattr(tab, "session_id", None)
        )

    def wanted(self) -> bool:
        """Whether the next sweep must scan this tab: it is hot, Chrome hinted at a
        provider frame, its look-again time has come, or it has no events and so is
        scanned every sweep."""
        return (
            self.hot
            or self.hint
            or self.listener is None
            or (self.recheck_at > 0.0 and time.monotonic() >= self.recheck_at)
        )

    def settle(
        self,
        *,
        hot: bool,
        pending: Collection[str],
        park: float,
        grace: float,
        known: Known | None = None,
    ) -> None:
        """What a scan that succeeded leaves: *hot* when something can be clicked
        now; *pending* the frames that cannot yet (off screen, no box, covered). They
        are hot too until the NEWEST has waited *grace* seconds (a widget that has
        just appeared is still being laid out), then the tab is parked: looked at
        again in *park*, by a look at *known* when given. Neither: cold."""
        now = time.monotonic()
        self.failures = 0
        self.waiting = {frame: self.waiting.get(frame, now) for frame in pending}
        newest = max(self.waiting.values(), default=now)
        self.hot = hot or (bool(self.waiting) and now - newest < grace)
        parked = bool(self.waiting) and not self.hot
        self.recheck_at = now + park if parked else 0.0
        self.known = known if parked else None

    def after_scan(
        self,
        result: ScanResult,
        *,
        exhausted: Collection[str],
        blocked: Collection[str],
        park: float,
        grace: float,
    ) -> None:
        """``settle`` for what *result* saw. Hot: a puzzle, or an unsolved widget on
        screen that is not *blocked* (covered, or held after the page kept moving)
        and has attempts left (not in *exhausted*). Pending: any other unsolved
        one with attempts left, or a frame that could not be measured."""
        self.out_of_process = result.out_of_process
        waiting = {
            hit.frame_id: hit
            for hit in result.hits
            if not hit.already_checked and hit.frame_id not in exhausted
        }
        pending = {*waiting, *result.unmeasured}
        self.settle(
            hot=result.challenge_showing
            or any(h.on_screen() and f not in blocked for f, h in waiting.items()),
            pending=pending,
            park=park,
            grace=grace,
            # a blocked widget is looked at by a full scan: it needs the aim
            known=None
            if blocked
            else Known(
                tuple(f for f in result.frames if f[1] in pending),
                result.out_of_process,
                tuple((f, p) for f, p in result.paths.items() if f in pending),
            ),
        )

    def look(self, *, full: bool) -> Known | None:
        """What the next scan may take as known: a look at a parked tab, unless a
        poll or a new tab (*full*) or Chrome's hint asks for the whole scan."""
        if full or self.hint or self.listener is None:
            return None
        return self.known

    def retry_later(self, wait: float) -> None:
        """A scan of this tab failed (mid-navigation, typically): look again in
        *wait*, up to ``RETRIES`` times in a row, then leave it to the safety poll."""
        if self.failures < RETRIES:
            self.failures += 1
            self.recheck_at = time.monotonic() + wait

    def wants_listing(self) -> bool:
        """Whether the next scan must ask for ``Target.getTargets``: it saw an
        out-of-process frame, Chrome hinted at one, or events are not to be had."""
        return self.out_of_process or self.listing or self.listener is None


class SweepTargets:
    """One ``Target.getTargets`` answer for every tab of a sweep.

    The command lists the targets of the WHOLE browser, so N tabs asking it each
    got the same list N times. The first tab to ask sends it (through its own
    session) and the others wait for that answer, for at most ``SHARE_WAIT``: a
    tab whose answer is slow or fails does not hold the others up, they ask
    through their own tabs instead.
    """

    #: A healthy answer takes 1-30 ms (measured); a tab that has not answered after
    #: this long is not worth waiting for.
    SHARE_WAIT = 0.3

    def __init__(
        self, fetch: Callable[[Tab], Awaitable[Sequence[cdp.target.TargetInfo]]]
    ) -> None:
        self._fetch = fetch
        self._asked: asyncio.Task[Sequence[cdp.target.TargetInfo]] | None = None

    async def get(self, tab: Tab) -> Sequence[cdp.target.TargetInfo]:
        if self._asked is None:
            self._asked = asyncio.ensure_future(self._fetch(tab))
            # Nobody may be left to read its failure: that is no warning.
            self._asked.add_done_callback(lambda t: t.cancelled() or t.exception())
        try:
            async with asyncio.timeout(self.SHARE_WAIT):
                return await asyncio.shield(self._asked)
        except Exception as err:  # noqa: BLE001  PERMANENT(the shared answer is an optimisation: whatever kept it, this tab asks for itself)
            debug_logger.log_debug(
                "captcha_watch", "targets", f"asking for itself: {type(err).__name__}"
            )
            return await self._fetch(tab)


@dataclass(eq=False)
class InstanceWatch:
    """The tabs of one watched instance, and the listeners that wake its monitor."""

    #: Whether a URL is a provider frame's (``captcha_clicker.classify``).
    is_provider: Callable[[str], bool]
    #: Cut the monitor's sleep short.
    wake: Callable[[], None]
    tabs: dict[str, TabWatch] = field(default_factory=dict)
    #: ``time.monotonic()`` of the next safety poll, which scans every tab.
    next_poll: float = 0.0
    browser: Browser | None = None
    _on_target: Callable[..., None] | None = None

    def tab(self, key: str) -> TabWatch:
        return self.tabs.setdefault(key, TabWatch())

    def busy(self) -> bool:
        """Whether any tab needs the sweep cadence: hot, hinted, or without events."""
        return any(w.wanted() for w in self.tabs.values())

    def next_recheck(self) -> float:
        """``time.monotonic()`` of the soonest look-again of any parked tab."""
        return min(
            (w.recheck_at for w in self.tabs.values() if w.recheck_at > 0.0),
            default=math.inf,
        )

    def hint(self, key: str | None, *, listing: bool = False) -> None:
        """A provider frame arrived under tab *key* (None, or a key it does not know:
        some frame below the top document, so every tab is told)."""
        named = [w for k, w in self.tabs.items() if k == key]
        for watch in named or self.tabs.values():
            watch.hint = True
            watch.listing = watch.listing or listing
        self.wake()

    def forget(self, alive: Collection[str]) -> None:
        """Drop the tabs that are gone, taking their listeners with them."""
        for key in set(self.tabs) - set(alive):
            self._unlisten(self.tabs.pop(key))

    async def arm_tab(
        self,
        key: str,
        tab: Tab,
        send: Callable[..., Awaitable[object]],
    ) -> None:
        """Listen for provider frames on *tab* (once; again if its session changed).
        A failure is logged and leaves the tab without events, which the monitor reads
        as "scan it every sweep"."""
        watch = self.tab(key)
        now = time.monotonic()
        if watch.armed(tab) or now < watch.rearm_at:
            return
        self._unlisten(watch)
        add = getattr(tab, "add_handler", None)
        if add is None:
            watch.rearm_at = now + REARM_AFTER
            return

        def on_navigated(event: cdp.page.FrameNavigated, *_: object) -> None:
            frame = event.frame
            if self.is_provider(frame.url + (frame.url_fragment or "")):
                self.hint(key)

        try:
            await send(tab, cdp.page.enable())
        except Exception as err:  # noqa: BLE001  PERMANENT(events are an optimisation: any failed arming leaves the tab scanned every sweep, and says why)
            watch.rearm_at = now + REARM_AFTER
            debug_logger.log_debug(
                "captcha_watch", "arm_tab", f"not armed: {type(err).__name__}"
            )
            return
        # Only once ``Page.enable`` is answered, with no await before the add: a
        # listener put on first is left behind by a cancel (a ``BaseException``)
        # while that is awaited, and Chrome sends nothing from before the enable.
        add(cdp.page.FrameNavigated, on_navigated)
        watch.tab = tab
        watch.session_id = getattr(tab, "session_id", None)
        watch.listener = on_navigated

    def arm_browser(self, browser: Browser) -> None:
        """Listen on the browser connection for a provider's iframe target (once)."""
        if self.browser is browser:
            return
        self._unlisten_browser()
        add = getattr(browser, "add_handler", None)
        if add is None:
            return

        def on_target(event: cdp.target.TargetCreated, *_: object) -> None:
            info = event.target_info
            if info.type_ == "iframe" and self.is_provider(info.url):
                parent = info.parent_frame_id
                self.hint(None if parent is None else str(parent), listing=True)

        add(cdp.target.TargetCreated, on_target)
        add(cdp.target.TargetInfoChanged, on_target)
        self.browser, self._on_target = browser, on_target

    def close(self) -> None:
        """Take every listener back off."""
        for watch in self.tabs.values():
            self._unlisten(watch)
        self.tabs.clear()
        self._unlisten_browser()

    def _unlisten(self, watch: TabWatch) -> None:
        if watch.tab is not None and watch.listener is not None:
            self._remove(watch.tab, cdp.page.FrameNavigated, watch.listener)
        watch.tab = watch.listener = None
        watch.session_id = None

    def _unlisten_browser(self) -> None:
        if self.browser is not None and self._on_target is not None:
            for kind in (cdp.target.TargetCreated, cdp.target.TargetInfoChanged):
                self._remove(self.browser, kind, self._on_target)
        self.browser = self._on_target = None

    @staticmethod
    def _remove(connection: object, kind: type, listener: Callable[..., None]) -> None:
        remove = getattr(connection, "remove_handler", None)
        if remove is not None:
            remove(kind, listener)
