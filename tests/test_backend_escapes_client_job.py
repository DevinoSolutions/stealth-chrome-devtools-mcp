"""F-867: the backend outlives the Job Object the MCP client wraps our proxy in.

The reference MCP Python SDK (``mcp/os/win32/utilities.py::create_windows_process``)
puts EVERY stdio server it starts into a Windows Job Object with
``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` and no ``BREAKAWAY_OK``. Our per-session
stdio proxy is that server. When the proxy wins the cold-start lock and spawns
the shared HTTP backend, the backend is created INSIDE that job — job membership
is inherited by children, and ``DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`` say
nothing about jobs. The moment that ONE client session ends, either
``TerminateJobObject`` or simply the last ``CloseHandle`` on the job kills every
member, and the backend serving every OTHER session dies with no traceback, no
uvicorn shutdown and an empty fault log (the F-859 §11 shape, seen in CI: v2.1.4
publish run 34797141480 attempt 1).

**Why the membership query uses OUR OWN job handle.** ``IsProcessInJob(h, NULL)``
answers "is this process in ANY job", and Claude Code's tool shell — like a CI
runner's — is itself inside a job, so every process spawned from a test is a
member by inheritance and the NULL query is always True. That is exactly why
F-866's pin could only make a relative assertion. Here the job is one we created,
so ``IsProcessInJob(backend, job)`` is a precise question about the job that would
do the killing. Membership is fixed at creation and cannot change afterwards, so
the pin records it BEFORE closing the handle and asserts liveness after.

The pin is a real spawn through the real ``singleton._start_server_process`` (the
module swapped for a sleeper, the interpreter kept), driven from a helper process
that we assign to the job first — the helper waits on a line of stdin before it
spawns, so there is no spawn-before-assign race. Everything the spawn would write
to ``~/.stealth-mcp`` is diverted inside the helper, because a live user backend
is recorded there.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import warnings
from ctypes import wintypes
from pathlib import Path
from typing import TYPE_CHECKING

import psutil
import pytest

from stealth_chrome_devtools_mcp.embedded import backend_launch, desktop_launch

if TYPE_CHECKING:
    from collections.abc import Callable

# Applied to the one real-spawn test only: the verdict classifier below is pure
# and its pin must run on every platform.
_windows_only = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows Job Objects (F-867)"
)

# JOBOBJECTINFOCLASS.JobObjectExtendedLimitInformation
_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
# Hard upper bounds for a loaded host. A real hang still fails inside them: the
# helper's pid deadline, then the reader's join, then the helper's exit wait.
_PID_READY_TIMEOUT = 60.0
_ANNOUNCE_JOIN = 120.0
_HELPER_EXIT_WAIT = 60.0
_READER_JOIN = 10.0
_CREATE_NO_WINDOW = 0x08000000

_HELPER = '''\
"""Spawns the backend through the REAL launcher, from inside the caller's job."""

import logging
import sys
import time
from pathlib import Path

logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="LOG %(message)s")

from stealth_chrome_devtools_mcp.embedded import (
    backend_launch,
    backend_registry,
    singleton,
)

# Read the rung off the line a post-mortem would read, on the one logger a
# proxy's file handler is installed on. Reading the log rather than the return
# value also pins that the line exists at all: without it, a CI cell could not
# say which rung served there. The prefix comes from the leaf, so a rename
# cannot silently turn this into "unlogged".
rungs = []


class RungHandler(logging.Handler):
    def emit(self, record):
        text = record.getMessage()
        prefix = backend_launch.SPAWN_LOG_PREFIX
        if prefix in text:
            rungs.append(text.split(prefix, 1)[1].split(" rung", 1)[0])


logging.getLogger("stealth.proxy").addHandler(RungHandler())
logging.getLogger("stealth.proxy").setLevel(logging.INFO)

state = Path(sys.argv[1])

backend_registry.STATE_DIR = state
singleton.PORT_FILE = state / "server.port"
singleton._ensure_state_dir = lambda: None
singleton._server_version = lambda: "1.2.1"

recorded = {{}}
singleton._write_server_state = lambda port, version, pid, fp: recorded.update(pid=pid)

# Keep the REAL interpreter choice (F-866); swap only the module for a sleeper.
real_cmd = singleton._server_process_cmd(4321)
singleton._server_process_cmd = lambda port: [
    real_cmd[0],
    "-c",
    "import time; time.sleep({sleep})",
]

# The shipped 20 s pid hand-back is sized for an idle host; the pre-push lane runs
# this under load, where a slow scheduler dispatch would fall to the plain spawn
# and read as "the scheduler rung is missing". Widen only the helper's deadline.
backend_launch.PID_READY_TIMEOUT = {pid_timeout}

# Wait to be assigned to the job before spawning anything.
sys.stdin.readline()

started = time.monotonic()
singleton._start_server_process(4321)
handback = time.monotonic() - started

print("HANDBACK", f"{{handback:.1f}}", flush=True)
print("RUNG", rungs[-1] if rungs else "unlogged", flush=True)
print("PID", recorded["pid"], flush=True)

time.sleep({sleep})
'''


class _JobObjectBasicLimitInformation(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.POINTER(ctypes.c_ulong)),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    )


class _IoCounters(ctypes.Structure):
    _fields_ = (
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    )


class _JobObjectExtendedLimitInformation(ctypes.Structure):
    _fields_ = (
        ("BasicLimitInformation", _JobObjectBasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


def _kernel32():
    return ctypes.windll.kernel32


def _make_kill_on_close_job():
    """A job built exactly the way the MCP SDK builds the one around our proxy."""
    kernel = _kernel32()
    job = kernel.CreateJobObjectW(None, None)
    assert job, f"CreateJobObjectW failed: {kernel.GetLastError()}"
    info = _JobObjectExtendedLimitInformation()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    assert kernel.SetInformationJobObject(
        wintypes.HANDLE(job),
        _EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ), f"SetInformationJobObject failed: {kernel.GetLastError()}"
    return job


def _in_job(process_handle, job) -> bool:
    result = wintypes.BOOL()
    kernel = _kernel32()
    assert kernel.IsProcessInJob(
        wintypes.HANDLE(process_handle), wintypes.HANDLE(job), ctypes.byref(result)
    ), f"IsProcessInJob failed: {kernel.GetLastError()}"
    return bool(result.value)


def _still_running(process_handle) -> bool:
    code = wintypes.DWORD()
    kernel = _kernel32()
    assert kernel.GetExitCodeProcess(
        wintypes.HANDLE(process_handle), ctypes.byref(code)
    ), f"GetExitCodeProcess failed: {kernel.GetLastError()}"
    return code.value == _STILL_ACTIVE


def _drain_helper_output(helper, sink: list[str], announced: threading.Event) -> None:
    """Drain the helper's merged stdout/stderr to its end, flagging the pid line.

    Not "until the pid": the helper lives on after it and keeps logging, and a
    pipe nobody reads holds 4096 bytes on Windows, so a reader that stopped at
    the pid left the helper to block on its next burst and a failure to be
    reported as the wrong thing, with what it said lost (T-24809, as T-24808).
    """
    try:
        for line in helper.stdout:
            sink.append(line.rstrip())
            if line.startswith("PID "):
                announced.set()
    finally:
        announced.set()  # the helper's output ended: nothing more can announce


# backend_launch.HANDBACK_TIMEOUT_PHRASE is the phrase _run_task logs when the
# task was created and run but no pid came back in time. It is how "the scheduler
# is slow" is told apart from "the scheduler is unavailable" (no task, no console
# session, ...), which log other lines. Importing the constant rather than
# retyping it means a reword cannot silently turn a slow host back into a red.


def _handback_seconds(transcript: str) -> float | None:
    """The helper's measured pid hand-back, or None when it printed none."""
    for line in transcript.splitlines():
        if line.startswith("HANDBACK "):
            try:
                return float(line.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def _rung_verdict(rung: str, transcript: str, budget: float) -> tuple[str, str]:
    """Classify a helper transcript as ``(kind, message)``.

    ``escaped`` for the breakaway/scheduler rungs (the escape assertions then
    run, unchanged). ``slow`` only when the scheduler task ran, no pid came back
    AND the measured hand-back reached ``budget``: a hand-back well under the
    budget that still logged the line means the task itself broke. Everything
    else on the plain rung is ``unavailable``, a real red.
    """
    if rung in {"breakaway", "scheduler"}:
        return "escaped", ""
    measured = _handback_seconds(transcript)
    if (
        rung == "plain"
        and backend_launch.HANDBACK_TIMEOUT_PHRASE in transcript
        and measured is not None
        and measured >= budget
    ):
        return (
            "slow",
            f"pid hand-back took {measured:.1f}s against a {budget:.0f}s budget",
        )
    return "unavailable", (
        f"F-867: rung {rung!r} served (hand-back {measured}s, budget "
        f"{budget:.0f}s) — the scheduler was unavailable on this runner "
        f"(F-867 §6), or its task ran and broke, so the backend stayed inside "
        f"the client's job:\n{transcript}"
    )


def _slow_on_every_attempt(attempt: Callable[[int], str | None]) -> list[str] | None:
    """Run ``attempt`` up to twice; return both slow messages, else None.

    ``attempt`` returns None once the escape was exercised (and its assertions
    passed) or a message when the hand-back was slow. A slow hand-back is retried
    ONCE on a fresh spawn, because "task ran, no pid" is also what a hung or
    crashed intermediary looks like: only two slow attempts in a row are skipped.
    """
    first = attempt(1)
    if first is None:
        return None
    second = attempt(2)
    if second is None:
        return None
    return [first, second]


@_windows_only
@pytest.mark.parametrize("session_end", ["close_handle", "terminate_job"])
def test_the_backend_survives_the_clients_job_ending(tmp_path, session_end):
    # The helper runs in THIS session, so the leaf's own gate answers for it. A
    # runner with no logged-on console session has no scheduler rung at all, and
    # rung 1 cannot escape the SDK's job — so there is nothing here to exercise,
    # and saying the fix is unverified beats a red that means "not applicable".
    if not backend_launch._same_session_as_console():
        pytest.skip(
            "F-867: this runner has no logged-on console session (own session "
            f"{backend_launch._own_session_id()}, console "
            f"{desktop_launch._active_console_session_id()}); the scheduler rung "
            "cannot exist here, so the escape cannot be exercised — the fix is "
            "UNVERIFIED on this cell"
        )
    slow = _slow_on_every_attempt(
        lambda n: _exercise_once(tmp_path / f"attempt{n}", session_end)
    )
    if slow is not None:
        pytest.skip(
            "F-867: the scheduler task ran but handed back no pid on both attempts "
            f"({slow[0]}; then {slow[1]}), so the plain spawn served and the escape "
            "was NOT exercised. Skipped, not passed (T-8308): a scheduler that "
            "hangs for good looks the same, so a green run elsewhere is what "
            "verifies this fix; an idle host hands back in about 1s"
        )


def _exercise_once(tmp_path: Path, session_end: str) -> str | None:
    """One spawn from inside a fresh job: None once verified, else a slow message."""
    tmp_path.mkdir()
    helper_py = tmp_path / "helper.py"
    helper_py.write_text(
        _HELPER.format(sleep=120, pid_timeout=_PID_READY_TIMEOUT), encoding="utf-8"
    )
    state = tmp_path / "state"
    state.mkdir()

    env = _child_env(tmp_path)
    job = _make_kill_on_close_job()
    kernel = _kernel32()
    helper = subprocess.Popen(
        [sys.executable, str(helper_py), str(state)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
        creationflags=_CREATE_NO_WINDOW,
    )
    lines: list[str] = []
    backend_handle = None
    backend_pid = None
    try:
        assert kernel.AssignProcessToJobObject(
            wintypes.HANDLE(job), wintypes.HANDLE(int(helper._handle))
        ), f"AssignProcessToJobObject failed: {kernel.GetLastError()}"
        # Sanity: the job is real and the helper is in it.
        assert _in_job(int(helper._handle), job)

        helper.stdin.write("go\n")
        helper.stdin.flush()
        announced = threading.Event()
        reader = threading.Thread(
            target=_drain_helper_output, args=(helper, lines, announced), daemon=True
        )
        reader.start()
        announced_in_time = announced.wait(_ANNOUNCE_JOIN)
        transcript = "\n".join(lines)
        assert announced_in_time, f"helper never announced a pid:\n{transcript}"
        pid_lines = [line for line in lines if line.startswith("PID ")]
        assert pid_lines, f"helper never announced a pid:\n{transcript}"
        backend_pid = int(pid_lines[-1].split()[1])
        rung = next(
            (line.split()[1] for line in lines if line.startswith("RUNG ")), "unlogged"
        )
        # Two different failures, so two different messages. This one is not
        # about rungs at all: nothing matched backend_launch.SPAWN_LOG_PREFIX, so
        # the line a post-mortem reads to learn which rung served is gone.
        assert rung != "unlogged", (
            "F-867: the spawn logged no "
            f"{backend_launch.SPAWN_LOG_PREFIX!r} line, so no log can say which "
            f"rung served:\n{transcript}"
        )
        # Named before the escape assertions, because it is the reason for them:
        # only a rung that leaves the job can pass them.
        verdict, message = _rung_verdict(rung, transcript, _PID_READY_TIMEOUT)
        if verdict == "slow":
            return message
        assert verdict == "escaped", message

        backend_handle = kernel.OpenProcess(
            _PROCESS_QUERY_LIMITED_INFORMATION, False, backend_pid
        )
        assert backend_handle, (
            f"the backend (pid {backend_pid}) was gone before the job even "
            f"closed:\n{transcript}"
        )
        # Membership is fixed at creation, so read it while the handle is open.
        member = _in_job(backend_handle, job)

        if session_end == "terminate_job":
            kernel.TerminateJobObject(wintypes.HANDLE(job), 1)
        kernel.CloseHandle(wintypes.HANDLE(job))
        job = None

        _wait_for_exit(helper, _HELPER_EXIT_WAIT)
        reader.join(_READER_JOIN)  # its output ends with the helper's: quick
        transcript = "\n".join(lines)  # all it said, to its end
        assert helper.poll() is not None, (
            f"the client's proxy outlived its own job ({session_end}); the pin "
            f"cannot say anything about the backend:\n{transcript}"
        )
        assert not member, (
            f"F-867: the backend (pid {backend_pid}) was created INSIDE the "
            f"client's job, so ending that one session kills it:\n{transcript}"
        )
        assert _still_running(backend_handle), (
            f"F-867: the backend (pid {backend_pid}) died when the client's job "
            f"ended ({session_end}):\n{transcript}"
        )
        # pytest prints the warnings summary for PASSING tests too, so this is
        # how a CI cell's own log says which rung protected the backend there.
        handback = next(
            (line.split()[1] for line in lines if line.startswith("HANDBACK ")), "?"
        )
        warnings.warn(
            f"F-867 pin: backend escaped the client job via rung {rung!r} "
            f"({session_end}), pid hand-back took {handback}s",
            stacklevel=1,
        )
        return None
    finally:
        if backend_handle:
            kernel.CloseHandle(wintypes.HANDLE(backend_handle))
        if job:
            kernel.CloseHandle(wintypes.HANDLE(job))
        if backend_pid is not None:
            _kill(backend_pid)
        _kill(helper.pid)


def _child_env(tmp_path: Path) -> dict[str, str]:
    """The helper's environment: the real one, with every state path diverted.

    ``HOME``/``USERPROFILE`` are the important two and they were missing
    (F-903 review S7). This helper runs REAL backend-spawn code, and the
    suite-wide fence in ``tests/operator_fence.py`` is in-process only -- it
    cannot reach a child. The helper fences itself by hand, but only three
    names (``backend_registry.STATE_DIR``, ``singleton.PORT_FILE``, and stubs
    for ``_ensure_state_dir``/``_write_server_state``); ``singleton
    .SERVER_STATE_FILE``, ``singleton.STATE_DIR`` and ``singleton.LOCK_FILE``
    were computed from the operator's real home at the child's own import and
    left pointing there. Nothing landed, because the only writer is stubbed --
    which is one un-stubbed writer away from the operator's real record.
    Redirecting the home makes those three derive somewhere harmless, which is
    what every other spawning test in this suite already does.
    """
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["STEALTH_MCP_LOG_DIR"] = str(tmp_path / "logs")
    env["STEALTH_MCP_NO_ERROR_REPORTING"] = "1"
    env["PYTHONUTF8"] = "1"
    return env


def _wait_for_exit(helper: subprocess.Popen, timeout: float) -> None:
    try:
        helper.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pass


def _kill(pid: int) -> None:
    try:
        process = psutil.Process(pid)
        for child in process.children(recursive=True):
            try:
                child.kill()
            except psutil.Error:
                pass
        process.kill()
    except psutil.Error:
        pass


def test_a_slow_scheduler_handback_is_told_apart_from_an_unavailable_scheduler(
    caplog, monkeypatch
):
    # The timeout line is the REAL one: drive _run_task with a task that is
    # created and run but never hands back a pid, rather than typing it here.
    class _Ok:
        returncode = 0
        stderr = ""

    caplog.set_level("WARNING", logger="stealth.proxy")
    monkeypatch.setattr(desktop_launch, "_schtasks", lambda args: _Ok())
    monkeypatch.setattr(backend_launch, "PID_READY_TIMEOUT", 0.05)
    pid = backend_launch._run_task("t", "cmd", Path("nope.pid"), Path("nope.err"))
    assert pid is None
    real_line = "\n".join(r.getMessage() for r in caplog.records)
    assert backend_launch.HANDBACK_TIMEOUT_PHRASE in real_line

    def transcript(handback):
        return f"LOG F-867: {real_line}\nHANDBACK {handback}\nRUNG plain\nPID 1"

    kind, message = _rung_verdict("plain", transcript("60.9"), 60.0)
    assert kind == "slow"
    assert "60.9s" in message
    assert "60s budget" in message

    # The line is logged for ANY created-and-run task with no pid, so a hand-back
    # well under the budget is a broken task, not a slow host.
    kind, message = _rung_verdict("plain", transcript("3.2"), 60.0)
    assert kind == "unavailable"
    assert "3.2s" in message

    # No hand-back line: the task was never created or run.
    gone = "LOG F-867: could not create the backend-launch task t\nRUNG plain"
    kind, message = _rung_verdict("plain", gone, 60.0)
    assert kind == "unavailable"
    assert "unavailable" in message

    for rung in ("breakaway", "scheduler"):
        assert _rung_verdict(rung, transcript("60.9"), 60.0)[0] == "escaped"


def test_a_slow_handback_is_retried_once_and_only_two_in_a_row_skip():
    def run(outcomes):
        calls = []

        def attempt(n):
            calls.append(n)
            return outcomes[n - 1]

        return _slow_on_every_attempt(attempt), calls

    assert run([None]) == (None, [1])
    assert run(["slow", None]) == (None, [1, 2])
    assert run(["slow a", "slow b"]) == (["slow a", "slow b"], [1, 2])
