"""The per-test Python-level hang dump prints the stack of a stuck test (T-26082)."""

import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import hang_stack_watchdog


def _the_sleeping_function(seconds):
    time.sleep(seconds)


def test_a_test_that_runs_past_the_threshold_prints_its_node_id_and_the_stack():
    sink = io.StringIO()
    with hang_stack_watchdog.watching("tests/x.py::test_stuck[a]", 0.3, sink):
        _the_sleeping_function(1.0)
    text = sink.getvalue()
    assert "tests/x.py::test_stuck[a]" in text
    assert "0.3 s" in text
    assert "_the_sleeping_function" in text  # the stuck thread's own frame
    assert "MainThread" in text


def test_a_fast_test_prints_nothing_and_leaves_no_timer_thread():
    # The plugin's own timer for THIS test is alive too, so compare before/after.
    def timers():
        return {
            t
            for t in threading.enumerate()
            if t.name == hang_stack_watchdog.THREAD_NAME
        }

    before = timers()
    sink = io.StringIO()
    with hang_stack_watchdog.watching("tests/x.py::test_fast", 5.0, sink):
        _the_sleeping_function(0.01)
        assert len(timers() - before) == 1  # armed while the body runs
    assert sink.getvalue() == ""
    assert timers() == before


def test_the_default_threshold_stays_below_the_c_level_fallback():
    assert hang_stack_watchdog.SECONDS == 240  # workflow faulthandler_timeout is 300


_SLOW_TEST = """\
import time


def slow_body():
    time.sleep(1.5)


def test_slow():
    slow_body()
"""

_RUN_CHILD = """\
import sys
import hang_stack_watchdog as h
import pytest

h.SECONDS = 0.3
sys.exit(pytest.main(["-p", "hang_stack_watchdog", "-p", "no:cacheprovider", "-q", "test_slow.py"]))
"""


def test_the_dump_reaches_the_real_stderr_under_pytests_default_fd_capture(tmp_path):
    """A child pytest with the default capture and the threshold at 0.3 s: the dump
    is on the child's real stderr while its test is still running, not swallowed
    into the test's captured output (the test passes, so nothing would show it)."""
    (tmp_path / "test_slow.py").write_text(_SLOW_TEST, encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-c", _RUN_CHILD],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent)},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "test_slow.py::test_slow still running after 0.3 s" in done.stderr
    assert "slow_body" in done.stderr
