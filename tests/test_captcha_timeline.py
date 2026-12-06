"""``tests/captcha_timeline.py``: what the captcha speed test excuses, and what it does not.

The speed test in ``test_captcha_integration.py`` charges the monitor for the
delay it adds, not for the time the page held its CDP calls. These pin the
arithmetic without a browser, so a change to it cannot quietly widen the excuse.
"""

from __future__ import annotations

import pytest

from captcha_timeline import (
    HEALTHY_CALL_MS,
    Timeline,
    assert_lost_first_click_retried_on_schedule,
    assert_one_quick_retry,
    charged_ms,
)


def _timeline(*spans: tuple[float, float]) -> Timeline:
    line = Timeline()
    for start, end in spans:
        line.call(start, end)
    return line


def _chain(start: float, count: int, each: float) -> list[tuple[float, float]]:
    """``count`` calls back to back, ``each`` ms long, from ``start``."""
    return [(start + i * each, start + (i + 1) * each) for i in range(count)]


def test_healthy_calls_hold_nothing():
    line = _timeline(*_chain(349, 8, 2.0), *_chain(400, 3, 20.0))
    assert line.held_ms(0, 1000) == 0.0


def test_a_slow_call_holds_only_what_a_healthy_one_would_not_have_taken():
    line = _timeline((100, 100 + HEALTHY_CALL_MS + 300))
    assert line.held_ms(0, 1000) == 300


def test_v2_1_67s_gate_shape_is_charged_what_the_monitor_added():
    """The publish gate's click came 1590 ms after ready: a scan of 8 calls took
    781 ms (~98 ms each), the state read 101 ms, the press's three calls ~92 ms
    each (its 70 ms of sleeps are the monitor's own)."""
    calls = [
        *_chain(349, 8, 781 / 8),  # the scan that waited on the page
        *_chain(1142, 3, 34.0),  # the state read
        *_chain(1243, 3, 92.0),  # the press
    ]
    line = _timeline(*calls)
    held = line.held_ms(0, 1590)
    assert 700 < held < 900
    assert charged_ms(1590, held) <= 1000


def test_time_the_monitor_spends_outside_cdp_is_charged_in_full():
    # a longer interval, a longer age, a sleep, more work per scan: calls stay fast
    line = _timeline(*_chain(1300, 8, 2.0))
    assert line.held_ms(0, 2573) == 0.0
    assert charged_ms(2573, line.held_ms(0, 2573)) == 2573


def test_calls_that_ended_before_ready_do_not_count():
    line = _timeline((0, 900), (600, 700 + HEALTHY_CALL_MS))
    assert line.held_ms(900, 2000) == 0.0


def test_a_scan_in_flight_when_the_widget_became_ready_counts_from_ready():
    """The canary shape (macOS, 1289 ms): the scan that found the widget began
    before it was ready and took 492 ms; the read after it held 500 ms."""
    line = _timeline((0, 492), (700, 1200))
    assert line.held_ms(100, 1289) == (492 - 100) + (500 - HEALTHY_CALL_MS)
    assert charged_ms(1289, line.held_ms(100, 1289)) <= 1000


def test_a_straddling_call_never_counts_more_than_its_excess():
    line = _timeline((0, 100))
    assert line.held_ms(90, 1000) == 10
    assert _timeline((0, 100 + HEALTHY_CALL_MS)).held_ms(0, 1000) == 100


def test_calls_after_the_click_do_not_count():
    line = _timeline((100, 400), (1700, 2000))
    assert line.held_ms(0, 1600) == 300 - HEALTHY_CALL_MS


def test_the_charge_never_goes_below_zero():
    assert charged_ms(100, 800) == 0.0


#: The press times (``time.monotonic()``) of the 2.1.74 macOS publish gate's
#: ``test_a_dropped_click_is_clicked_again_at_once[recaptcha-v2]`` (T-24920).
GATE_PRESSES = [544.952266875, 545.469119541, 552.101151875]


def test_a_dropped_click_retried_once_and_then_by_the_timer_is_accepted():
    """The gate's third click came 6.63 s after the second: the retry timer's,
    not a quick one. ``len(pressed) == 2`` failed it."""
    assert len(GATE_PRESSES) == 3
    assert_one_quick_retry(GATE_PRESSES, quick_s=1.5, retry_after_s=6.0, max_clicks=5)


def test_two_presses_are_accepted():
    assert_one_quick_retry([10.0, 10.52], quick_s=1.5, retry_after_s=6.0, max_clicks=5)


def test_a_second_quick_click_is_still_refused():
    """What the old count guarded: the dropped-click check turning into a burst."""
    with pytest.raises(AssertionError, match="retry timer"):
        assert_one_quick_retry(
            [0.0, 0.5, 1.0], quick_s=1.5, retry_after_s=6.0, max_clicks=5
        )
    with pytest.raises(AssertionError, match="retry timer"):
        assert_one_quick_retry(
            [0.0, 0.0005, 0.007], quick_s=1.5, retry_after_s=6.0, max_clicks=5
        )


def test_a_click_that_is_never_retried_or_retried_late_is_refused():
    with pytest.raises(AssertionError, match="never retried"):
        assert_one_quick_retry([0.0], quick_s=1.5, retry_after_s=6.0, max_clicks=5)
    with pytest.raises(AssertionError, match="after the drop"):
        assert_one_quick_retry([0.0, 6.0], quick_s=1.5, retry_after_s=6.0, max_clicks=5)


def test_no_more_clicks_than_the_cap_are_accepted():
    cap = [0.0, 0.5, 7.0, 13.5, 20.0]
    assert_one_quick_retry(cap, quick_s=1.5, retry_after_s=6.0, max_clicks=5)
    with pytest.raises(AssertionError, match="more than 5 clicks"):
        assert_one_quick_retry(
            [*cap, 26.5], quick_s=1.5, retry_after_s=6.0, max_clicks=5
        )


_LOST = {"retry_after_s": 1.5, "interval_s": 0.25}


def test_the_gates_lost_turnstile_click_is_accepted():
    """2.1.75 macOS gate: clicks 220 and 1813 ms after ready (the log's own gap of
    1594 ms), 14 ms held, 1.1 and 1.8 px apart."""
    assert_lost_first_click_retried_on_schedule(
        220, 1813, 14, first_xy=(36.4, 35.8), counted_xy=(35.3, 37.6), **_LOST
    )


def test_a_retry_slower_than_the_timer_is_refused_unless_the_page_held_it():
    kwargs = {"first_xy": (36.0, 36.0), "counted_xy": (36.0, 36.0), **_LOST}
    with pytest.raises(AssertionError, match="after the lost first click"):
        assert_lost_first_click_retried_on_schedule(220, 3200, 14, **kwargs)
    assert_lost_first_click_retried_on_schedule(220, 3200, 1200, **kwargs)


def test_a_retry_aimed_elsewhere_is_refused():
    with pytest.raises(AssertionError, match="aimed elsewhere"):
        assert_lost_first_click_retried_on_schedule(
            220, 1813, 0, first_xy=(36.0, 36.0), counted_xy=(36.0, 90.0), **_LOST
        )
