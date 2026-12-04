"""T-1665 -- a disposable clone is probed, and its FIRST miss is captured.

On 2026-10-24 three disposable clones stayed frozen for 17 h with no probe, no
capture and no heal. ``clone_probe.CloneProbe`` probes them (capture only) and, at the
first miss of an incident, records: a fresh ``Browser.getVersion`` and this backend's
own, whether the connection's listener task is alive, and how many
``Fetch.requestPaused`` handlers are still running.

Hermetic: the probe, both ``Browser.getVersion`` checks and the paused count are
keyword seams; the listener tasks are REAL asyncio tasks, and the one nodriver object
is a real ``Connection`` (so a rename of ``_listener_task`` in a nodriver bump fails
here, not silently in production).
"""

import asyncio
import contextlib
import os
import re
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import nodriver as uc
import psutil
import pytest
from nodriver.core import connection as nodriver_connection
from nodriver.core.connection import Connection

from fakes import FakeBrowser
from stealth_chrome_devtools_mcp.embedded import (
    backend_eviction,
    browser_health,
    clone_probe,
    pid_alive,
)
from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager
from stealth_chrome_devtools_mcp.embedded.dynamic_hook_system import (
    DynamicHookSystem,
)
from stealth_chrome_devtools_mcp.embedded.models import BrowserInstance
from stealth_chrome_devtools_mcp.embedded.process_cleanup import process_cleanup

CLONE = "i-clone"


class _Log:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []
        self.errors: list[BaseException] = []

    def log_info(self, _component, _method, message, *_a, **_k):
        self.lines.append(("info", str(message)))

    def log_warning(self, _component, _method, message, *_a, **_k):
        self.lines.append(("warning", str(message)))

    def log_error(self, _component, _method, error, *_a, **_k):
        self.lines.append(("error", f"{type(error).__name__}: {error}"))
        self.errors.append(error)

    def at(self, level: str) -> list[str]:
        return [message for lvl, message in self.lines if lvl == level]


@pytest.fixture()
def log(monkeypatch):
    recorder = _Log()
    monkeypatch.setattr(clone_probe, "debug_logger", recorder)
    return recorder


async def _idle() -> None:
    await asyncio.Event().wait()


async def _dies() -> None:
    raise KeyError("sameParty")


async def _ends() -> None:
    return None


async def _running_task() -> asyncio.Task[None]:
    task = asyncio.create_task(_idle())
    await asyncio.sleep(0)
    return task


async def _finished(coroutine) -> asyncio.Task[None]:
    task = asyncio.create_task(coroutine)
    await asyncio.wait([task])
    return task


def _browser(listener=None, *, close_code=None, tabs=()):
    return SimpleNamespace(
        websocket_url="ws://127.0.0.1:1/devtools/browser/clone",
        _listener_task=listener,
        socket=SimpleNamespace(close_code=close_code),
        tabs=list(tabs),
    )


class _Rig:
    """One probe round's collaborators; every call is recorded."""

    def __init__(self) -> None:
        self.instances: dict[str, dict[str, object]] = {}
        self.misses: dict[str, list[bool]] = {}  # True = this probe fails
        self.fresh_answers = False
        self.own_answers = True
        self.paused = 0
        self.starved: str | None = None  # what the F-1007 judgement says of a miss
        self.failure = "TimeoutError at evaluate"  # what a failing probe says
        self.closed: list[str] = []  # instance ids handed to close_instance
        self.now = 0.0
        self.canaries = 0  # how many times a round entered the canary
        self.judged_with: list[object] = []
        self.fresh_asked: list[str | None] = []
        self.own_asked: list[object] = []

    def add(self, browser, instance_id: str = CLONE) -> dict[str, object]:
        self.instances[instance_id] = {"browser": browser}
        return self.instances[instance_id]

    async def get_instance(self, instance_id: str):
        return self.instances.get(instance_id)

    async def judge(self, data, steps, canary) -> tuple[str | None, str | None]:
        """``BrowserHealth._judged`` as the probe sees it: (failure, starved)."""
        self.judged_with.append(canary)
        steps.append("evaluate")
        steps.finish()
        iid = next(i for i, d in self.instances.items() if d is data)
        queue = self.misses.get(iid, [])
        if not (queue and queue.pop(0)):
            return None, None
        return self.failure, self.starved

    async def close(self, instance_id: str, session: str | None = None) -> dict:
        """The ``close_instance`` TOOL BrowserHealth hands over: the instance leaves."""
        self.closed.append(instance_id)
        self.instances.pop(instance_id, None)
        return {"closed": True}

    async def fresh(self, url: str | None) -> None:
        self.fresh_asked.append(url)
        if not self.fresh_answers:
            raise ConnectionError("no")

    async def own(self, browser) -> None:
        self.own_asked.append(browser)
        if not self.own_answers:
            raise ConnectionError("no")

    @contextlib.asynccontextmanager
    async def canary(self):
        """The canary seam of ``BrowserHealth``: one entry is one spawned process."""
        self.canaries += 1
        yield self.the_canary

    the_canary = object()

    def probe(self, **overrides) -> clone_probe.CloneProbe:
        kwargs = {
            "close": self.close,
            "paused": lambda _iid: self.paused,
            "clock": lambda: self.now,
        }
        kwargs.update(overrides)
        return clone_probe.CloneProbe(self, self.judge, self.fresh, self.own, **kwargs)


# ---------------------------------------------------------------------------
# 1. the listener fact
# ---------------------------------------------------------------------------


class TestListenerState:
    async def test_a_running_listener_with_an_open_socket(self):
        task = await _running_task()
        try:
            assert (
                clone_probe.listener_state(_browser(task))
                == "browser=running socket=open tabs=0/0"
            )
        finally:
            task.cancel()

    async def test_a_listener_that_ended_is_not_a_listener_that_died(self):
        # nodriver 0.50 ends the task WITHOUT an error when the socket closes
        task = await _finished(_ends())

        shown = clone_probe.listener_state(_browser(task, close_code=1006))

        assert shown == "browser=ended socket=closed tabs=0/0"

    async def test_a_listener_that_died_names_the_error_type_only(self):
        task = await _finished(_dies())

        shown = clone_probe.listener_state(_browser(task))

        assert "browser=died(KeyError)" in shown
        assert "sameParty" not in shown

    async def test_a_cancelled_listener(self):
        task = await _running_task()
        task.cancel()
        await asyncio.wait([task])

        assert "browser=cancelled" in clone_probe.listener_state(_browser(task))

    async def test_the_page_connections_listeners_are_counted(self):
        running = await _running_task()
        ended = await _finished(_ends())
        try:
            tabs = [
                SimpleNamespace(_listener_task=running),
                SimpleNamespace(_listener_task=ended),
                SimpleNamespace(_listener_task=None),
            ]

            shown = clone_probe.listener_state(_browser(running, tabs=tabs))

            assert shown.endswith("tabs=1/3")
        finally:
            running.cancel()

    def test_a_real_nodriver_connection_has_the_attribute_the_fact_reads(self):
        connection = Connection()  # 0.50.6: the first argument is the TARGET
        connection.websocket_url = "ws://127.0.0.1:1/devtools/x"

        assert connection._listener_task is None
        assert (
            clone_probe.listener_state(connection)
            == "browser=none socket=none tabs=0/0"
        )

    async def test_opening_a_real_nodriver_connection_assigns_the_listener_task(
        self, monkeypatch
    ):
        """``Connection.aopen`` (0.50.6) is what creates ``_listener_task``: a fake
        socket stands in for ``websockets.connect`` and nothing else is faked."""

        class Socket:
            close_code = None

            async def recv(self):
                await asyncio.Event().wait()

            async def close(self):
                self.close_code = 1000

            async def wait_closed(self):
                return None

        async def connect(*_args, **_kwargs):
            return Socket()

        monkeypatch.setattr(nodriver_connection.websockets, "connect", connect)
        connection = Connection()
        connection.websocket_url = "ws://127.0.0.1:1/devtools/x"

        await connection.aopen()
        try:
            assert isinstance(connection._listener_task, asyncio.Task)
            await asyncio.sleep(0)
            assert (
                clone_probe.listener_state(connection)
                == "browser=running socket=open tabs=0/0"
            )
        finally:
            await connection.aclose()
        assert clone_probe.listener_state(connection).startswith("browser=none")

    def test_a_missing_attribute_is_unknown_not_none(self):
        # a nodriver rename must not read as "no listener" (a dead connection)
        renamed = _browser()
        del renamed._listener_task

        assert clone_probe.listener_state(renamed) == "unknown(no _listener_task)"


# ---------------------------------------------------------------------------
# 2. the first miss of an incident
# ---------------------------------------------------------------------------


class TestTheFirstMissIsCaptured:
    async def test_one_error_line_carries_the_three_facts(self, log):
        rig = _Rig()
        task = await _running_task()
        browser = _browser(task)
        rig.add(browser)
        rig.misses[CLONE] = [True]
        rig.paused = 3
        probe = rig.probe()

        await probe.check([CLONE], rig.canary)
        task.cancel()

        (error,) = log.at("error")
        assert error.startswith("FrozenCloneError: i-clone: clone probe failed")
        assert "TimeoutError at evaluate" in error
        assert "fresh_cdp(Browser.getVersion): refused (ConnectionError)" in error
        assert "own_cdp(Browser.getVersion): answered in " in error
        assert "listener: browser=running socket=open tabs=0/0" in error
        assert "paused_fetch: 3" in error
        assert "steps(" in error
        assert rig.fresh_asked == [browser.websocket_url]
        assert rig.own_asked == [browser]
        # T-10034: grouped by the failed step and error type, not by the record
        (report,) = log.errors
        assert report.sentry_fingerprint == (
            "frozen-clone",
            "probe TimeoutError at evaluate",
        )
        assert probe.records[CLONE].record in error

    async def test_a_dead_backend_connection_reads_as_fresh_answers_own_does_not(
        self, log
    ):
        rig = _Rig()
        rig.add(_browser(await _finished(_dies())))
        rig.misses[CLONE] = [True]
        rig.fresh_answers, rig.own_answers = True, False

        await rig.probe().check([CLONE], rig.canary)

        (error,) = log.at("error")
        assert "fresh_cdp(Browser.getVersion): answered in " in error
        assert "own_cdp(Browser.getVersion): refused (ConnectionError)" in error
        assert "browser=died(KeyError)" in error

    async def test_it_is_one_shot_per_incident(self, log):
        # T-11617: the THIRD failed round says "still unresponsive" (section 4);
        # the capture itself is still once
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True, True]
        probe = rig.probe()

        for _ in range(2):
            await probe.check([CLONE], rig.canary)

        assert len(log.at("error")) == 1
        assert len(rig.fresh_asked) == 1  # the later misses are not re-captured

    async def test_a_probe_that_passes_ends_the_incident_and_the_next_is_new(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True, False, True]
        probe = rig.probe()

        await probe.check([CLONE], rig.canary)
        await probe.check([CLONE], rig.canary)  # passes
        assert CLONE not in probe.records
        assert log.at("info") == [
            f"{CLONE} answers probes again after 0 min unresponsive (1 round)"
        ]
        await probe.check([CLONE], rig.canary)  # a second incident

        assert len(log.at("error")) == 2

    async def test_a_clone_that_answers_leaves_no_trace(self, log):
        rig = _Rig()
        rig.add(_browser())

        probe = rig.probe()
        await probe.check([CLONE], rig.canary)

        assert log.lines == [] and probe.records == {}
        assert rig.fresh_asked == [] and rig.own_asked == []

    async def test_a_clone_that_is_gone_is_forgotten(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True]
        probe = rig.probe()
        await probe.check([CLONE], rig.canary)
        assert CLONE in probe.records

        await probe.check([], rig.canary)

        assert probe.records == {}

    async def test_a_clone_closed_while_it_was_probed_gets_no_verdict(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True]
        original = rig.judge

        async def closing(data, steps, canary):
            result = await original(data, steps, canary)
            del rig.instances[CLONE]
            return result

        probe = rig.probe()
        probe._judge = closing

        await probe.check([CLONE], rig.canary)

        assert log.at("error") == [] and probe.records == {}

    async def test_a_fact_that_cannot_be_read_is_named_and_the_rest_stay(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True]

        def broken(_iid):
            raise RuntimeError("hooks")

        await rig.probe(paused=broken).check([CLONE], rig.canary)

        (error,) = log.at("error")
        assert "paused_fetch: unavailable (RuntimeError)" in error
        assert "listener: browser=none" in error

    async def test_one_clone_raising_does_not_cost_the_others_their_round(self, log):
        rig = _Rig()
        rig.add(_browser(), "i-a")
        rig.add(_browser(), "i-b")
        rig.misses["i-b"] = [True]
        calls = []
        original = rig.judge

        async def failing(data, steps, canary):
            calls.append(data)
            if len(calls) == 1:
                raise RuntimeError("probe seam broke")
            return await original(data, steps, canary)

        probe = rig.probe()
        probe._judge = failing

        await probe.check(["i-a", "i-b"], rig.canary)

        assert len(calls) == 2
        assert len(log.at("error")) == 1 and "i-b" in log.at("error")[0]
        assert log.at("warning") == ["i-a: RuntimeError"]


class TestAStarvedHostIsNotAFrozenClone:
    async def test_a_starved_miss_is_a_warning_and_captures_nothing(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True]
        rig.starved = "idle canary ran 9.0x slow"
        probe = rig.probe()

        await probe.check([CLONE], rig.canary)

        assert log.at("error") == [] and probe.records == {}
        assert rig.fresh_asked == [] and rig.own_asked == []
        (warning,) = log.at("warning")
        assert "starved, not frozen, not captured" in warning
        assert "idle canary ran 9.0x slow" in warning

    async def test_a_starved_miss_does_not_consume_the_one_shot(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True, True]
        probe = rig.probe()

        rig.starved = "idle canary ran 9.0x slow"
        await probe.check([CLONE], rig.canary)
        rig.starved = None  # the host recovered; the clone still misses
        await probe.check([CLONE], rig.canary)

        (error,) = log.at("error")
        assert error.startswith("FrozenCloneError")
        assert probe.records[CLONE].record in error

    async def test_an_unstarved_miss_is_the_error_capture(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True]

        await rig.probe().check([CLONE], rig.canary)

        assert len(log.at("error")) == 1 and log.at("warning") == []

    async def test_starvation_is_believed_only_to_the_ceiling(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True, True, True]
        rig.starved = "idle canary ran 9.0x slow"
        probe = rig.probe()

        await probe.check([CLONE], rig.canary)  # the run's first excuse
        rig.now = backend_eviction.STARVED_CEILING_SECONDS
        await probe.check([CLONE], rig.canary)  # AT the ceiling: still excused
        assert log.at("error") == []
        rig.now = backend_eviction.STARVED_CEILING_SECONDS + 1
        await probe.check([CLONE], rig.canary)  # past it: a real freeze that coincides

        assert len(log.at("error")) == 1

    async def test_an_answer_ends_the_run_of_excuses(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True, False, True]
        rig.starved = "idle canary ran 9.0x slow"
        probe = rig.probe()

        await probe.check([CLONE], rig.canary)
        rig.now = backend_eviction.STARVED_CEILING_SECONDS * 3
        await probe.check([CLONE], rig.canary)  # answers: the run is over
        await probe.check(
            [CLONE], rig.canary
        )  # a new run, not one long past the ceiling

        assert log.at("error") == []


class TestTheRoundIsBounded:
    async def test_frozen_clones_are_probed_together(self, log):
        rig = _Rig()
        ids = [f"i-{n}" for n in range(5)]
        for iid in ids:
            rig.add(_browser(), iid)

        async def slow(data, steps, canary):
            await asyncio.sleep(0.2)
            return None, None

        probe = rig.probe()
        probe._judge = slow
        started = time.monotonic()

        await probe.check(ids, rig.canary)

        assert time.monotonic() - started < 0.7  # serial would be 1.0 s

    async def test_the_round_ends_at_the_bound_whatever_the_clones_do(
        self, log, monkeypatch
    ):
        monkeypatch.setattr(clone_probe, "ROUND_SECONDS", 0.2)
        rig = _Rig()
        rig.add(_browser())

        async def hangs(data, steps, canary):
            await asyncio.Event().wait()

        probe = rig.probe()
        probe._judge = hangs
        started = time.monotonic()

        # bounded here too: with the bound removed this goes RED, it does not hang
        await asyncio.wait_for(probe.check([CLONE], rig.canary), 2)

        assert time.monotonic() - started < 2
        (warning,) = log.at("warning")
        assert warning.startswith("round cut off after ")


class TestTheFanOutIsBounded:
    """50 clones must not mean 50 canaries and 50 websockets at once: our own probes
    would load the host the canary reads, and excuse a real freeze."""

    async def test_at_most_four_probes_are_in_flight(self, log):
        rig = _Rig()
        ids = [f"i-{n}" for n in range(12)]
        for iid in ids:
            rig.add(_browser(), iid)
        running = peak = 0

        async def judge(data, steps, canary):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.05)
            running -= 1
            return None, None

        probe = rig.probe()
        probe._judge = judge

        await probe.check(ids, rig.canary)

        assert peak == clone_probe.PROBES_AT_ONCE == 4

    async def test_one_canary_per_round_however_many_clones(self, log):
        rig = _Rig()
        ids = [f"i-{n}" for n in range(9)]
        for iid in ids:
            rig.add(_browser(), iid)
        probe = rig.probe()

        await probe.check(ids, rig.canary)
        assert rig.canaries == 1
        assert rig.judged_with == [rig.the_canary] * 9  # the SAME one, every probe
        await probe.check(ids, rig.canary)

        assert rig.canaries == 2  # one per round

    async def test_no_clones_spawns_no_canary(self, log):
        rig = _Rig()

        await rig.probe().check([], rig.canary)

        assert rig.canaries == 0

    async def test_a_cut_off_clone_goes_first_next_round(self, log, monkeypatch):
        """More frozen clones than one round covers are rotated, not starved: the
        ones the bound cut off (or never reached) start the next round."""
        monkeypatch.setattr(clone_probe, "ROUND_SECONDS", 0.3)
        rig = _Rig()
        ids = [f"i-{n}" for n in range(8)]
        for iid in ids:
            rig.add(_browser(), iid)
        started: list[str] = []

        async def hangs(data, steps, canary):
            started.append(next(i for i, d in rig.instances.items() if d is data))
            await asyncio.Event().wait()

        probe = rig.probe()
        probe._judge = hangs

        await asyncio.wait_for(probe.check(ids, rig.canary), 3)
        first = list(started)
        started.clear()
        await asyncio.wait_for(probe.check(ids, rig.canary), 3)

        assert first == ids[:4]  # four slots, all hung until the bound
        assert started[:4] == ids[4:]  # the four never reached go first
        assert set(started) == set(ids[4:])  # and the first four wait their turn

    async def test_a_clone_that_is_gone_leaves_no_rotation_state(self, log):
        rig = _Rig()
        rig.add(_browser())
        probe = rig.probe()
        await probe.check([CLONE], rig.canary)
        assert CLONE in probe._started

        await probe.check([], rig.canary)

        assert probe._started == {}


# ---------------------------------------------------------------------------
# 3. the count of paused Fetch requests
# ---------------------------------------------------------------------------


def _paused_event():
    return SimpleNamespace(
        request_id=uc.cdp.fetch.RequestId("r1"),
        request=SimpleNamespace(url="https://example.invalid/", method="GET"),
        resource_type="Document",
        response_status_code=None,
        response_error_reason=None,
    )


class TestPausedFetchCount:
    async def test_a_handler_in_flight_counts_until_it_finishes(self, monkeypatch):
        system = DynamicHookSystem()
        release = asyncio.Event()
        entered = asyncio.Event()

        async def hooks(_tab, _request, _event=None):
            entered.set()
            await release.wait()

        monkeypatch.setattr(system, "_process_request_hooks", hooks)
        assert system.paused_in_flight(CLONE) == 0

        tasks = [
            asyncio.create_task(system._on_request_paused(None, _paused_event(), CLONE))
            for _ in range(2)
        ]
        await entered.wait()
        await asyncio.sleep(0)

        assert system.paused_in_flight(CLONE) == 2
        assert system.paused_in_flight("i-other") == 0
        release.set()
        await asyncio.gather(*tasks)
        assert system.paused_in_flight(CLONE) == 0
        assert system._paused_in_flight == {}

    async def test_a_handler_that_fails_is_not_counted_afterwards(self, monkeypatch):
        system = DynamicHookSystem()
        sent = []

        async def hooks(_tab, _request, _event=None):
            raise RuntimeError("hook blew up")

        class Tab:
            async def send(self, command):
                sent.append(command)

        monkeypatch.setattr(system, "_process_request_hooks", hooks)

        await system._on_request_paused(Tab(), _paused_event(), CLONE)

        assert len(sent) == 1  # the request was continued, as before
        assert system.paused_in_flight(CLONE) == 0

    async def test_a_cancelled_handler_is_not_counted_afterwards(self, monkeypatch):
        system = DynamicHookSystem()
        entered = asyncio.Event()

        async def hooks(_tab, _request, _event=None):
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(system, "_process_request_hooks", hooks)
        task = asyncio.create_task(
            system._on_request_paused(None, _paused_event(), CLONE)
        )
        await entered.wait()
        assert system.paused_in_flight(CLONE) == 1

        task.cancel()
        await asyncio.wait([task])

        assert system.paused_in_flight(CLONE) == 0

    async def test_the_default_seam_reads_the_one_hook_system(self, log, monkeypatch):
        from stealth_chrome_devtools_mcp.embedded.dynamic_hook_system import (
            dynamic_hook_system,
        )

        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True]
        monkeypatch.setattr(dynamic_hook_system, "_paused_in_flight", {CLONE: 7})

        probe = clone_probe.CloneProbe(
            rig, rig.judge, rig.fresh, rig.own, close=rig.close
        )
        await probe.check([CLONE], rig.canary)

        assert "paused_fetch: 7" in log.at("error")[0]


# ---------------------------------------------------------------------------
# 4. T-11617: an incident that goes on is not silent
# ---------------------------------------------------------------------------

STEP = 120.0  # the health loop's round, on the rig's clock


async def _rounds(rig, probe, count, *, first=0.0):
    """*count* rounds, one every :data:`STEP` s on the rig's clock, the first at
    *first*."""
    for index in range(count):
        rig.now = first + index * STEP
        await probe.check([CLONE], rig.canary)


class TestAnIncidentThatGoesOn:
    """2026-10-30: the 'lawsuit' clone logged ONE ERROR at 19:22:37 and then nothing
    for 1 h 49 min while Windows showed it Not Responding."""

    async def test_it_says_so_at_the_third_failed_round_and_not_before(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True] * 5
        probe = rig.probe()

        await _rounds(rig, probe, 2)
        assert len(log.at("error")) == 1  # the first miss's capture, nothing more

        await _rounds(rig, probe, 1, first=2 * STEP)

        _captured, again = log.at("error")
        assert again.startswith("FrozenCloneError: i-clone still unresponsive since ")
        assert re.search(r"since \d\d:\d\d:\d\d \(4 min, 3 rounds\)", again)
        assert "last probe failed (TimeoutError at evaluate)" in again
        # a different Sentry issue from the first miss's, and not one per message
        assert log.errors[1].sentry_fingerprint == (
            "frozen-clone",
            "still-unresponsive",
        )
        assert len(rig.fresh_asked) == 1 and len(rig.own_asked) == 1  # no re-capture

    async def test_the_since_time_is_the_logs_local_wall_clock(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True] * 3
        await _rounds(rig, rig.probe(), 3)

        [shown] = re.findall(r"since (\d\d:\d\d:\d\d)", log.at("error")[1])

        def seconds(moment: datetime) -> int:
            return moment.hour * 3600 + moment.minute * 60 + moment.second

        gap = seconds(datetime.now()) - seconds(datetime.strptime(shown, "%H:%M:%S"))
        assert abs((gap + 43200) % 86400 - 43200) < 120  # now, not UTC, not epoch

    async def test_it_repeats_at_the_interval_and_not_every_round(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True] * 40
        probe = rig.probe()

        await _rounds(rig, probe, 17)  # t = 0 .. 1920 s: the third round spoke at 240
        assert len(log.at("error")) == 2  # the capture, and the third round's line

        await _rounds(rig, probe, 1, first=17 * STEP)  # t = 2040 = 240 + 1800
        assert len(log.at("error")) == 3
        assert "still unresponsive" in log.at("error")[2]
        assert "(34 min, 18 rounds)" in log.at("error")[2]

        await _rounds(rig, probe, 2, first=18 * STEP)
        assert len(log.at("error")) == 3  # quiet again for another interval
        assert clone_probe.REPEAT_SECONDS == 15 * STEP  # the 2040 s above

    async def test_a_starved_round_advances_nothing(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True] * 10
        probe = rig.probe()
        await _rounds(rig, probe, 1)  # t=0: the capture, round 1
        rig.starved = "idle canary ran 9.0x slow"
        await _rounds(rig, probe, 3, first=STEP)  # t=120..360: excused, not counted
        rig.starved = None

        await _rounds(rig, probe, 1, first=4 * STEP)  # t=480: round 2
        assert len(log.at("error")) == 1

        await _rounds(rig, probe, 1, first=5 * STEP)  # t=600: round 3
        assert len(log.at("error")) == 2
        assert "(10 min, 3 rounds)" in log.at("error")[1]

    async def test_a_starved_round_past_the_ceiling_counts(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True] * 10
        probe = rig.probe()
        await _rounds(rig, probe, 1)  # t=0: round 1
        rig.starved = "idle canary ran 9.0x slow"
        await _rounds(rig, probe, 1, first=STEP)  # t=120: the run's first excuse
        rig.now = STEP + backend_eviction.STARVED_CEILING_SECONDS + 1
        await probe.check([CLONE], rig.canary)  # past it: round 2
        assert len(log.at("error")) == 1

        rig.now += STEP
        await probe.check([CLONE], rig.canary)  # round 3

        assert "3 rounds" in log.at("error")[1]

    async def test_a_pass_says_for_how_long_it_was_unresponsive_and_clears(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True, True, True, False]
        probe = rig.probe()

        await _rounds(rig, probe, 4)

        assert log.at("info") == [
            f"{CLONE} answers probes again after 6 min unresponsive (3 rounds)"
        ]
        assert probe.records == {}

    async def test_the_next_incident_counts_from_one(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True, True, True, False, True, True]
        probe = rig.probe()

        await _rounds(rig, probe, 6)

        # capture, "still unresponsive", then ONLY the second incident's capture:
        # its second round is not the third
        assert len(log.at("error")) == 3
        assert "still unresponsive" not in log.at("error")[2]

    async def test_the_open_incident_is_reported_with_its_start_and_rounds(self, log):
        rig = _Rig()
        rig.add(_browser())
        rig.misses[CLONE] = [True, True, False]
        probe = rig.probe()
        assert probe.open_incidents() == {}
        before = datetime.now(UTC).replace(microsecond=0)

        await _rounds(rig, probe, 2)

        [(iid, shown)] = probe.open_incidents().items()
        assert iid == CLONE and shown["failed_rounds"] == 2
        since = datetime.fromisoformat(shown["unresponsive_since"])
        assert since.utcoffset() == timedelta(0)  # UTC, ISO-8601
        assert before <= since <= datetime.now(UTC)
        await _rounds(rig, probe, 1, first=2 * STEP)
        assert probe.open_incidents() == {}


# ---------------------------------------------------------------------------
# T-23932: a clone whose browser is GONE is closed, not probed and reported forever
# ---------------------------------------------------------------------------

REFUSED = "ConnectionRefusedError at connect"


def _dead_pid() -> int:
    """The pid of a real process that has started and exited."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert not pid_alive.listed(child.pid)
    return child.pid


def _recorded(monkeypatch, pid: int, *, started=None, **fields) -> None:
    """The pid record a disposable clone's browser has (``auto_clone``)."""
    entry = {
        "pid": pid,
        "create_time": started,
        "user_data_dir": "C:/sessions/clone-1",
        "uses_custom_data_dir": True,
        "auto_clone": True,
    }
    entry.update(fields)
    monkeypatch.setitem(process_cleanup.browser_processes, CLONE, entry)


def _this_process() -> dict[str, object]:
    return {"pid": os.getpid(), "started": pid_alive.create_time(os.getpid())}


async def _live_rounds(rig, probe, count, *, first=0.0):
    """Like :func:`_rounds`, over what the manager still lists (as the health loop)."""
    for index in range(count):
        rig.now = first + index * STEP
        await probe.check(list(rig.instances), rig.canary)


class _ManagerRig(_Rig):
    """The REAL ``BrowserManager.get_instance``: it drops a browser whose process ended
    (``process_exit.browser_is_alive``), so a clone still listed has a live process."""

    def __init__(self) -> None:
        super().__init__()
        self.manager = BrowserManager()
        self.instances = self.manager._instances  # what the judge reads

    def add(self, browser, instance_id: str = CLONE) -> dict[str, object]:
        self.instances[instance_id] = {
            "browser": browser,
            "instance": BrowserInstance(
                instance_id=instance_id,
                headless=True,
                viewport={"width": 1280, "height": 720},
            ),
        }
        return self.instances[instance_id]

    async def get_instance(self, instance_id: str):
        return await self.manager.get_instance(instance_id)


def _listed_browser() -> FakeBrowser:
    browser = FakeBrowser(alive=True)
    browser.websocket_url = "ws://127.0.0.1:1/devtools/browser/clone"
    return browser


@pytest.fixture()
def records(monkeypatch):
    """An empty pid registry: the tests' records are the only ones there."""
    monkeypatch.setattr(process_cleanup, "browser_processes", {})


@pytest.mark.usefixtures("records")
class TestAGoneBrowserIsClosedNotProbedForever:
    """2.1.68: a disposable clone was probed for 1544 min / 695 rounds with
    ``ConnectionRefusedError at connect``, still listed, never closed, and reported
    every 30 min (``_goes_on``)."""

    async def test_a_listed_clone_with_a_live_pid_and_a_refused_port_is_closed(
        self, log, monkeypatch
    ):
        """The state production reaches: the manager lists it (its process is up),
        the pid is the recorded browser, and the port refuses round after round."""
        rig = _ManagerRig()
        rig.add(_listed_browser())
        rig.failure = REFUSED
        rig.own_answers = False  # our own connection to it fails too
        rig.misses[CLONE] = [True] * 100
        mine = _this_process()
        _recorded(monkeypatch, mine["pid"], started=mine["started"])
        probe = rig.probe()

        await _live_rounds(rig, probe, 10)  # 0 .. 1080 s of refusals: N - 1 rounds
        assert rig.closed == []
        assert any("still unresponsive" in m for m in log.at("error"))  # as before

        await _live_rounds(rig, probe, 1, first=10 * STEP)  # 1200 s
        assert rig.closed == [CLONE]
        [warning] = [m for m in log.at("warning") if "is gone" in m]
        assert "refused for 20 min" in warning and "no longer probed" in warning
        assert probe.records == {} and probe.open_incidents() == {}

        errors, probed = len(log.at("error")), len(rig.judged_with)
        await _live_rounds(rig, probe, 40, first=11 * STEP)
        assert len(rig.judged_with) == probed  # never probed again
        assert len(log.at("error")) == errors  # nor reported
        assert rig.closed == [CLONE]

    async def test_our_own_connection_still_answering_keeps_a_refusing_clone_open(
        self, log, monkeypatch
    ):
        """The slow rule closes a process that is still alive: a browser this
        backend can still drive is up, whatever a fresh connect says."""
        rig = _ManagerRig()
        rig.add(_listed_browser())
        rig.failure = REFUSED
        rig.own_answers = True
        rig.misses[CLONE] = [True] * 100
        mine = _this_process()
        _recorded(monkeypatch, mine["pid"], started=mine["started"])

        await _live_rounds(rig, rig.probe(), 40)  # 80 min of refusals

        assert rig.closed == []
        assert any("still unresponsive" in m for m in log.at("error"))  # as today
        assert len(rig.own_asked) > 1  # the capture's, and the witness asked again

    async def test_our_own_connection_not_answering_in_time_is_not_shown_dead(
        self, log, monkeypatch
    ):
        rig = _ManagerRig()
        rig.add(_listed_browser())
        rig.failure = REFUSED
        rig.misses[CLONE] = [True] * 40
        mine = _this_process()
        _recorded(monkeypatch, mine["pid"], started=mine["started"])
        monkeypatch.setattr(clone_probe, "ANSWER_SECONDS", 0.05)

        async def hangs(_browser) -> None:
            await asyncio.Event().wait()

        rig.own = hangs

        # the witness is bounded by ANSWER_SECONDS: if that bound is lost this must
        # fail here, quickly, and not hang the run
        async with asyncio.timeout(5):
            await _live_rounds(rig, rig.probe(), 14)

        assert rig.closed == []  # hung is not dead

    async def test_two_refusals_twenty_minutes_apart_are_not_a_run(
        self, log, monkeypatch
    ):
        """The window is a span of clock, not of probes: a stall or a suspend between
        two refusals is time in which nothing was observed."""
        rig = _Rig()
        rig.add(_browser())
        rig.failure = REFUSED
        rig.own_answers = False
        rig.misses[CLONE] = [True, True, True]
        mine = _this_process()
        _recorded(monkeypatch, mine["pid"], started=mine["started"])
        probe = rig.probe()

        rig.now = 0.0
        await probe.check([CLONE], rig.canary)
        rig.now = clone_probe.GONE_AFTER_SECONDS
        await probe.check([CLONE], rig.canary)

        assert rig.closed == []  # 2 probed rounds: under GONE_ROUNDS

        rig.now = clone_probe.GONE_AFTER_SECONDS + STEP
        await probe.check([CLONE], rig.canary)
        assert rig.closed == [CLONE]  # the third probed round completes the run

    @pytest.mark.parametrize(
        "text",
        [
            "TimeoutError at connect",  # the connect timed out: nothing was refused
            "OSError at connect",  # several addresses failed: not one refusal
            "ConnectionResetError at connect",
            "ConnectionRefusedError at createTarget",  # refused after connecting
        ],
    )
    async def test_only_the_probes_own_refusal_text_counts(
        self, log, monkeypatch, text
    ):
        rig = _Rig()
        rig.add(_browser())
        rig.failure = text
        rig.own_answers = False
        rig.misses[CLONE] = [True] * 40
        _recorded(monkeypatch, _dead_pid())

        await _live_rounds(rig, rig.probe(), 40)

        assert rig.closed == []

    async def test_a_browser_the_manager_sees_ended_is_not_probed_at_all(
        self, log, monkeypatch
    ):
        rig = _ManagerRig()
        rig.add(FakeBrowser(alive=False))  # its process has exited
        rig.failure = REFUSED
        rig.misses[CLONE] = [True] * 5

        await _live_rounds(rig, rig.probe(), 5)

        assert rig.judged_with == [] and rig.closed == []
        assert log.at("error") == []  # the manager's own discard owns this case

    async def test_it_is_closed_after_the_third_refused_round(self, log, monkeypatch):
        """The fast rule, for a pid that is gone while the manager still lists it."""
        rig = _Rig()
        rig.add(_browser())
        rig.failure = REFUSED
        rig.misses[CLONE] = [True] * 50
        _recorded(monkeypatch, _dead_pid())
        probe = rig.probe()

        await _live_rounds(rig, probe, 2)
        assert rig.closed == []  # two refusals are a browser still starting

        await _live_rounds(rig, probe, 1, first=2 * STEP)
        assert rig.closed == [CLONE]
        [warning] = [m for m in log.at("warning") if "is gone" in m]
        assert "3 rounds in a row" in warning and "no longer probed" in warning
        assert probe.records == {} and probe.open_incidents() == {}

        probed = len(rig.judged_with)
        await _live_rounds(rig, probe, 40, first=3 * STEP)
        assert len(rig.judged_with) == probed  # never probed again
        assert rig.closed == [CLONE]
        # the first miss's capture is the incident's one ERROR: no repeat, no more
        assert len(log.at("error")) == 1
        assert not any("still unresponsive" in m for m in log.at("error"))

    async def test_a_recycled_pid_is_not_the_browser(self, log, monkeypatch):
        rig = _Rig()
        rig.add(_browser())
        rig.failure = REFUSED
        rig.misses[CLONE] = [True] * 5
        mine = _this_process()
        _recorded(monkeypatch, mine["pid"], started=mine["started"] - 3600.0)

        await _live_rounds(rig, rig.probe(), 3)

        assert rig.closed == [CLONE]

    async def test_a_refusal_from_a_real_closed_port_is_the_one_the_probe_names(
        self, log, monkeypatch
    ):
        """The probe's own words for it, not a string typed into this test."""
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        listener.close()  # nothing listens there now: a real refusal
        health = browser_health.BrowserHealth(
            SimpleNamespace(), close=None, arm_interception=None
        )
        rig = _Rig()
        rig.the_canary = SimpleNamespace(window=lambda: SimpleNamespace(factor=_none))
        rig.add(_browser())
        rig.instances[CLONE][
            "browser"
        ].websocket_url = f"ws://127.0.0.1:{port}/devtools/browser/gone"
        _recorded(monkeypatch, _dead_pid())
        probe = clone_probe.CloneProbe(
            rig,
            health._judged,
            rig.fresh,
            rig.own,
            close=rig.close,
            clock=lambda: rig.now,
        )

        await _live_rounds(rig, probe, 3)

        [capture] = log.at("error")
        assert f"clone probe failed ({REFUSED})" in capture
        assert rig.closed == [CLONE]

    @pytest.mark.parametrize("pid_is", ["dead", "live"])
    async def test_a_timeout_streak_of_any_length_is_left_to_the_capture(
        self, log, monkeypatch, pid_is
    ):
        rig = _ManagerRig()
        rig.add(_listed_browser())
        rig.misses[CLONE] = [True] * 100  # TimeoutError at evaluate: the port is open
        mine = _this_process()
        pid = _dead_pid() if pid_is == "dead" else mine["pid"]
        _recorded(
            monkeypatch, pid, started=mine["started"] if pid_is == "live" else None
        )

        await _live_rounds(rig, rig.probe(), 100)  # over three hours

        assert rig.closed == []
        assert any("still unresponsive" in m for m in log.at("error"))

    async def test_a_refusal_with_the_browser_still_running_is_not_gone_early(
        self, log, monkeypatch
    ):
        rig = _Rig()
        rig.add(_browser())
        rig.failure = REFUSED
        rig.misses[CLONE] = [True] * 10
        mine = _this_process()
        _recorded(monkeypatch, mine["pid"], started=mine["started"])

        await _live_rounds(rig, rig.probe(), 10)  # 1080 s: under the slow rule

        assert rig.closed == []
        assert any("still unresponsive" in m for m in log.at("error"))

    @pytest.mark.parametrize("pid_is", ["dead", "live"])
    async def test_refusals_that_are_not_in_a_row_are_not_counted_together(
        self, log, monkeypatch, pid_is
    ):
        """Two refusals, a timeout, two more: never three (fast) nor 20 min (slow)."""
        rig = _Rig()
        rig.add(_browser())
        rig.failure = REFUSED
        mine = _this_process()
        pid = _dead_pid() if pid_is == "dead" else mine["pid"]
        _recorded(
            monkeypatch, pid, started=mine["started"] if pid_is == "live" else None
        )
        probe = rig.probe()
        rig.misses[CLONE] = [True, True]
        await _live_rounds(rig, probe, 2)
        rig.failure, rig.misses[CLONE] = "TimeoutError at evaluate", [True]
        await _live_rounds(rig, probe, 1, first=2 * STEP)
        rig.failure, rig.misses[CLONE] = REFUSED, [True, True]
        await _live_rounds(rig, probe, 2, first=3 * STEP)
        assert rig.closed == []

    async def test_the_slow_rules_clock_starts_over_after_an_answer(
        self, log, monkeypatch
    ):
        rig = _Rig()
        rig.add(_browser())
        rig.failure = REFUSED
        rig.own_answers = False  # so the clock alone decides, not the witness
        mine = _this_process()
        _recorded(monkeypatch, mine["pid"], started=mine["started"])
        rig.misses[CLONE] = [True] * 9 + [False] + [True] * 9

        await _live_rounds(rig, rig.probe(), 19)  # 36 min in all, never 20 in a row

        assert rig.closed == []

    async def test_a_pid_that_cannot_be_asked_about_is_not_shown_gone(
        self, log, monkeypatch
    ):
        rig = _Rig()
        rig.add(_browser())
        rig.failure = REFUSED
        rig.misses[CLONE] = [True] * 5
        _recorded(monkeypatch, _dead_pid())

        def denied(_pid):
            raise psutil.AccessDenied(1)

        monkeypatch.setattr(psutil, "pid_exists", denied)
        monkeypatch.setattr(psutil, "Process", denied)

        await _live_rounds(rig, rig.probe(), 5)

        assert rig.closed == []

    @pytest.mark.parametrize("pid_is", ["dead", "live"])
    @pytest.mark.parametrize(
        "record",
        [
            {"auto_clone": False},  # a named session: its directory outlives it
            {"auto_clone": False, "uses_custom_data_dir": True},
            {"auto_clone": None},  # a legacy record: neither key says disposable
            None,  # no record at all
        ],
        ids=["named", "named-custom-dir", "legacy", "no-record"],
    )
    async def test_nothing_that_is_not_a_disposable_clone_is_closed(
        self, log, monkeypatch, record, pid_is
    ):
        rig = _ManagerRig()
        rig.add(_listed_browser())
        rig.failure = REFUSED
        rig.misses[CLONE] = [True] * 40
        mine = _this_process()
        pid = _dead_pid() if pid_is == "dead" else mine["pid"]
        if record is not None:
            _recorded(
                monkeypatch,
                pid,
                started=mine["started"] if pid_is == "live" else None,
                **record,
            )

        await _live_rounds(rig, rig.probe(), 40)  # 80 min: past both rules

        assert rig.closed == []  # the same symptom, today's behaviour
        assert any("still unresponsive" in m for m in log.at("error"))


async def _none() -> None:
    return None
