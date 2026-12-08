"""A test that runs past ``SECONDS`` prints every thread's stack, safely (T-26082).

Registered by ``tests/conftest.py`` as a plugin, like ``exit_hang_watchdog``.

The evidence. On 2026-12-07 a Linux CI integration job ended with exit 139 and no
pytest summary. ``test_the_monitor_clicks_the_widget_fast[recaptcha-v2]`` had hung
for 240 s, pytest's C-level ``faulthandler_timeout=240`` fired ("Timeout (0:04:00)!"),
and faulthandler's watchdog thread, which walks the other threads' frames WITHOUT
the GIL while they run, segfaulted mid-dump (the output stops at ``  File ``). The
job result and the place the test hung were both lost.

So the dump that matters is made here, in Python, under the GIL: a daemon
``threading.Timer`` per test writes the test's node id and every thread's stack to
the REAL stderr (``sys.__stderr__``, which a capture plugin does not swap). It
never fails or ends the test, and it is cancelled when the test ends. The C-level
dump (``faulthandler_timeout`` = each cell's ``--timeout`` + 30) stays only as a
fallback for a hang that holds the GIL, where this timer thread cannot run.

Known limit: the dump suspends and resumes pytest's global capture from the timer
thread; if the main thread suspends capture itself at that instant (a phase
boundary), the dump can resume it early. That affects only the captured text of
that moment, and a test past 240 s is already the case being diagnosed.
"""

import contextlib
import os
import sys
import threading
import traceback

import pytest

# The one place the threshold lives. The workflow's faulthandler_timeout must stay
# above it, or the C-level dump can start before this one is complete.
SECONDS = 240

THREAD_NAME = "hang-stack-watchdog"


def dump(nodeid, seconds, stream=None, capman=None):
    """Write the header and every thread's stack to ``stream`` (the real stderr).

    Under pytest's default fd capture, fd 2 is a temp file while a test runs, so
    ``sys.__stderr__`` would be swallowed into the test's captured output (shown
    only if it fails, and this test is the one that never ends). ``capman`` is
    pytest's capture manager: its ``global_and_fixture_disabled`` puts the real
    fd back for the write.
    """
    try:
        out = stream if stream is not None else sys.__stderr__
        with (
            capman.global_and_fixture_disabled() if capman else contextlib.nullcontext()
        ):
            _write(out, nodeid, seconds)
    except BaseException as exc:  # noqa: BLE001  PERMANENT(T-26082: a timer thread must never raise; one line says the dump failed)
        with contextlib.suppress(BaseException):
            os.write(2, f"hang-stack-watchdog: dump failed: {exc!r}\n".encode())


def _write(out, nodeid, seconds):
    names = {t.ident: t.name for t in threading.enumerate()}
    lines = [
        f"\n=== hang-stack-watchdog: {nodeid} still running after {seconds} s ===\n"
    ]
    for ident, frame in sys._current_frames().items():
        lines.append(f"--- thread {names.get(ident, '?')} (ident {ident}) ---\n")
        lines.extend(traceback.format_stack(frame))
    lines.append("=== end of hang-stack-watchdog dump ===\n")
    out.write("".join(lines))
    out.flush()


@contextlib.contextmanager
def watching(nodeid, seconds=None, stream=None, capman=None):
    """Arm a daemon timer for the body of one test; cancel it on the way out."""
    delay = SECONDS if seconds is None else seconds
    timer = threading.Timer(delay, dump, args=(nodeid, delay, stream, capman))
    timer.name = THREAD_NAME
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        timer.join()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item, nextitem):
    capman = item.config.pluginmanager.getplugin("capturemanager")
    with watching(item.nodeid, capman=capman):
        return (yield)
