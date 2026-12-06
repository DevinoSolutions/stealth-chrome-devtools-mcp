"""What the captcha monitor did during a speed test, and how long the PAGE held it.

``tests/test_captcha_integration.py`` holds the monitor to a budget measured
from the moment the checkbox became clickable to the click. That number is the
monitor's own delay plus whatever the page costs the monitor: every scan, state
read and press is a chain of CDP round trips (about 15 in series between the
widget becoming due and the press), and each one is answered by the page's main
thread. A call a healthy page answers in 1-30 ms (``captcha_clicker``'s
docstring) took ~90 ms on a macOS publish runner whose page was busy running
the provider's script, which alone put the click at 1590 ms (v2.1.67's gate).

This module records every CDP call the monitor makes (``captcha_clicker._send``
and ``page_natives.frame_world``, which the state read uses) with its start and
end, so the test can say how long the page held the monitor and charge the
monitor only for the rest. Only CDP time is excused: a monitor that is slow
anywhere else (a longer interval, a longer first-click age, a sleep, a scan that
does more work) is charged in full.
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field

#: A CDP call the monitor makes takes longer than this only when the page held
#: it. Healthy calls took 1-30 ms for a whole scan of ~8 calls (the module
#: docstring of ``captcha_clicker``), so 25 ms per call is generous.
HEALTHY_CALL_MS = 25.0

#: A hold of at least this many ms is reported as a warning (and recorded).
STALL_WARN_MS = 100.0


def now_ms() -> float:
    return time.time() * 1000


@dataclass
class Timeline:
    """``events``: ``(epoch_ms, what)`` per scan, read and press. ``calls``:
    ``(start_ms, end_ms)`` of every CDP call."""

    events: list[tuple[float, str]] = field(default_factory=list)
    calls: list[tuple[float, float]] = field(default_factory=list)

    def note(self, what: str) -> None:
        self.events.append((now_ms(), what))

    def call(self, start_ms: float, end_ms: float) -> None:
        self.calls.append((start_ms, end_ms))

    def held_ms(self, ready_ms: float, until_ms: float) -> float:
        """Milliseconds the page held the monitor's CDP calls, beyond what a
        healthy page takes, between the checkbox being ready and ``until_ms``.

        The window opens at ready, not at the scan that found the widget: a scan
        already in flight when the checkbox became clickable must finish before
        the monitor can see it, so a page that held THAT scan delayed the click as
        much as one that held a later call (a macOS canary's click came 1289 ms
        after ready, 492 ms of it that scan and 500 ms a read, with 0 ms excused
        because the scan began before the widget was found). A call that
        straddles ready counts only the part after it, and never more than its
        excess over a healthy call."""
        total = 0.0
        for start, end in self.calls:
            if end <= ready_ms or end > until_ms:
                continue
            excess = max(0.0, end - start - HEALTHY_CALL_MS)
            total += min(excess, end - max(start, ready_ms))
        return total

    def since(self, ready_ms: float) -> str:
        return "; ".join(
            f"{at - ready_ms:+.0f} {what}" for at, what in self.events[:60]
        )


def charged_ms(click_ms: float, held_ms: float) -> float:
    """What the budget holds: the click's delay without the page's hold."""
    return max(0.0, click_ms - held_ms)


def assert_one_quick_retry(
    pressed: list[float],
    *,
    quick_s: float,
    retry_after_s: float,
    max_clicks: int,
    slack_s: float = 0.1,
) -> None:
    """What a dropped first click may be followed by (T-24920).

    ``pressed`` is when the monitor decided each click (``time.monotonic()``),
    the first of which the test dropped. The second must come within ``quick_s``
    (the dropped-click check), and it is the ONLY quick one: every later click is
    the retry timer's, which waits ``retry_after_s`` from the click before it.
    Counting clicks instead (``len(pressed) == 2``) held the monitor to a
    verdict from Google inside ``RETRY_AFTER`` as well: a macOS publish runner's
    came 6.6 s after the retry, the unsolved widget was clicked again at 6.63 s as
    designed, and the node failed on a third click that was not a quick one.
    ``max_clicks`` is the monitor's ``MAX_ATTEMPTS``: no widget is clicked more."""
    assert len(pressed) >= 2, f"the dropped click was never retried: {pressed}"
    assert len(pressed) <= max_clicks, f"more than {max_clicks} clicks: {pressed}"
    gaps = [later - earlier for earlier, later in itertools.pairwise(pressed)]
    assert gaps[0] < quick_s, f"the retry came {gaps[0]:.3f} s after the drop"
    quick = [gap for gap in gaps[1:] if gap < retry_after_s - slack_s]
    assert not quick, (
        f"clicked again {quick} s after a click; after the one quick retry only the "
        f"retry timer ({retry_after_s} s) may click: {pressed}"
    )


def assert_lost_first_click_retried_on_schedule(
    first_ms: float,
    counted_ms: float,
    held_ms: float,
    *,
    retry_after_s: float,
    interval_s: float,
    first_xy: tuple[float, float],
    counted_xy: tuple[float, float],
    max_apart_px: float = 10.0,
) -> None:
    """What a widget whose first click the PROVIDER did not take may be followed by.

    Only for a widget the monitor cannot read (Turnstile: its checkbox is in a
    closed shadow root), whose retry timer is ``retry_after_s`` (the 2.1.75 gate,
    macOS: the first click 220 ms after the page's ``before-interactive-callback``
    did nothing, the retry at 1813 ms passed, 14 ms of it page hold). The monitor
    cannot tell a lost click from a slow verdict, so the budget does not hold the
    retry's delay from ``ready``; it holds what the monitor is responsible for:

    * the retry came ``retry_after_s`` plus at most two sweeps after the first click
      (``first_ms`` and ``counted_ms`` are the click log's, ms after ready), less
      what the page held the monitor's CDP calls in between (``held_ms``): not the
      timer's ``RETRY_AFTER`` doubled, not a click that waited for the next widget;
    * the retry landed on the same checkbox as the first (within ``max_apart_px``),
      so the first was lost to the widget, not aimed wrong."""
    gap = counted_ms - first_ms
    bound = (retry_after_s + 2 * interval_s) * 1000
    assert charged_ms(gap, held_ms) <= bound, (
        f"the retry came {gap:.0f} ms after the lost first click (the page held "
        f"{held_ms:.0f} ms of it), over {bound:.0f} ms = RETRY_AFTER "
        f"{retry_after_s:g} s + two {interval_s:g} s sweeps"
    )
    apart = max(abs(a - b) for a, b in zip(first_xy, counted_xy, strict=True))
    assert apart <= max_apart_px, (
        f"the first click {first_xy} and the one that counted {counted_xy} are "
        f"{apart:.1f} px apart: the first was aimed elsewhere, not lost"
    )
