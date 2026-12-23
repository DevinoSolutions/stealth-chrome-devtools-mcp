"""The login does not type the moment a slow page makes its first frame.

amazon.ca, 2026-12-23: the password page's first frame took 1918 ms (jobbank's, 69 ms)
and the first key typed after it was never heard at the field. The audit trace shows the
stall and the lost key and nothing about WHY the key was lost, so the real mechanism is
not proven by these tests. What they pin is the behaviour the trace calls for: a first
frame that came late is not taken for a page that is awake (:mod:`login_live`).

No browser: ``login_form.wait_for_frame`` is a script (a real Chrome cannot be made to
stall its frames on demand, and the dropped key itself depends on the window), so these
tests say what the login WAITS FOR, not what Chrome then does with a key.
"""

from __future__ import annotations

import asyncio

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
    login_flow,
    login_form,
    login_frames,
    login_live,
    login_trace,
    window_sizing,
)

SLOW_S = 0.05
STALL_S = 0.02


@pytest.fixture(autouse=True)
def _short(monkeypatch):
    monkeypatch.setattr(login_live, "STALL_S", STALL_S)
    monkeypatch.setattr(login_live, "PATIENCE_S", SLOW_S * 8)


def _frames(monkeypatch, *, slow):
    """``wait_for_frame`` whose first ``slow`` calls take SLOW_S (a stalled page) and the
    rest return at once. Returns ``(calls, how many times the tab was told to wake)``."""
    calls, woke = [], []

    async def wait_for_frame(_tab, _frame_id):
        calls.append(1)
        if len(calls) <= slow:
            await asyncio.sleep(SLOW_S)

    async def focus(_tab):
        woke.append(1)

    monkeypatch.setattr(login_form, "wait_for_frame", wait_for_frame)
    monkeypatch.setattr(window_sizing, "enable_focus_emulation", focus)
    return calls, woke


async def test_a_page_that_makes_its_frame_at_once_is_waited_for_once(monkeypatch):
    calls, woke = _frames(monkeypatch, slow=0)
    await login_live.wait(None, "frame")
    assert (len(calls), len(woke)) == (1, 0)


async def test_a_slow_first_frame_is_followed_by_waiting_until_frames_come_quickly(
    monkeypatch,
):
    calls, woke = _frames(monkeypatch, slow=2)
    await login_live.wait(None, "frame")
    assert len(calls) == 3  # the slow first, one more slow, then one that was quick
    assert len(woke) == 2  # the tab was told to report itself focused before each


async def test_a_page_that_never_settles_is_waited_for_a_bounded_time(monkeypatch):
    calls, _woke = _frames(monkeypatch, slow=10**6)
    await login_live.wait(None, "frame")  # it never raises: the typing checks decide
    assert len(calls) == 1 + login_live.ROUNDS


async def test_the_stall_is_in_the_trace_and_a_quick_page_leaves_it_clean(monkeypatch):
    noted = []
    monkeypatch.setattr(login_trace, "note", lambda **saw: noted.append(saw))
    _frames(monkeypatch, slow=1)
    await login_live.wait(None, "frame")
    assert len(noted) == 1
    assert noted[0]["woke"] == 1 and noted[0]["frame_ms"] >= SLOW_S * 900
    noted.clear()
    _frames(monkeypatch, slow=0)
    await login_live.wait(None, "frame")
    assert noted == []


async def test_the_login_does_not_type_before_a_slow_page_has_settled(monkeypatch):
    """The wiring: ``_type_into`` waits through :func:`login_live.wait`, so the first key
    is sent after the second frame (the quick one), not after the slow first."""
    calls, _woke = _frames(monkeypatch, slow=1)
    typed = []

    async def nothing(*_args, **_kwargs):
        return None

    async def found(_tab, _kind):
        return object(), "frame-1"

    async def allowed(*_args):
        return ""

    async def type_checked(*_args):
        typed.append(len(calls))

    async def holds(*_args):
        return True

    class Tab:
        browser = None

    monkeypatch.setattr(debug_port_guard, "verify_clean", nothing)
    monkeypatch.setattr(login_form, "find_field", found)
    monkeypatch.setattr(login_frames, "type_gate", allowed)
    monkeypatch.setattr(login_frames, "type_checked", type_checked)
    monkeypatch.setattr(login_frames, "holds", holds)
    field = await login_flow._type_into(Tab(), "password", "x", ["example.test"])
    assert field is not None
    assert typed == [2]  # the first key came after both waits, never after the first
