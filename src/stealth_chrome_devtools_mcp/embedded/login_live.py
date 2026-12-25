"""Is the page awake enough to be typed into: the wait before the first key.

amazon.ca, 2026-12-23: its password page took 1918 ms to make its first frame, where
jobbank's took 69 ms, and the first key typed after it was never heard at the field
("a typed key raised no input at the password field ... after 1 typed"). The audit trace
shows exactly that and no more: the login did what :func:`login_form.wait_for_frame`
asks (it returned once the page had made a frame), so a page that is SLOW to wake is
not covered by "a frame was made". Whether the key was dropped by a tab that had only
just woken, or swallowed by the page, the trace cannot say; what it supports is that the
first key followed a long stall, and the product's own measurement is that a tab not yet
live drops its first key (see ``wait_for_frame``).

So a first frame that took longer than :data:`STALL_S` is not believed to be the page
coming alive: the tab is told again to report itself focused and visible
(:func:`window_sizing.enable_focus_emulation`) and the login waits for another frame,
up to :data:`ROUNDS` times and :data:`PATIENCE_S` in all, until one comes quickly.
What it saw goes into the trace (``frame_ms`` and ``woke``), so a login that still
fails after a slow page says so. Best effort like the wait it wraps: it never raises,
and it can only delay the first key, never send one, so a page that never settles
still reaches the same checks (:func:`login_frames.type_checked`,
:func:`login_frames.holds`) and fails toward "did not take the text", never toward a
wrong submit.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import (
    login_form,
    login_trace,
    window_sizing,
)

if TYPE_CHECKING:
    from nodriver import Tab

#: A first frame slower than this is a page still waking up, not a page that is ready.
#: jobbank made one in 69 ms; amazon, in the run that lost its first key, in 1918 ms.
STALL_S = 0.25

#: How many more frames are waited for after a slow one.
ROUNDS = 3

#: The most the extra waiting takes in all.
PATIENCE_S = 4.0


async def wait(tab: Tab, frame_id: str) -> None:
    """Wait for ``frame_id``'s first frame and, if it was slow, for the page to settle:
    frames that come quickly again. Never raises."""
    started = time.monotonic()
    await login_form.wait_for_frame(tab, frame_id)
    first = time.monotonic() - started
    if first < STALL_S:
        return
    woke = 0
    while woke < ROUNDS and time.monotonic() - started < PATIENCE_S:
        woke += 1
        await window_sizing.enable_focus_emulation(tab)
        began = time.monotonic()
        await login_form.wait_for_frame(tab, frame_id)
        if time.monotonic() - began < STALL_S:
            break
    login_trace.note(frame_ms=round(first * 1000), woke=woke)
