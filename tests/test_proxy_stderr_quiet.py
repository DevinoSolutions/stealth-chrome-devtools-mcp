"""The stdio proxy never lets its stderr decide how it ends (T-24809).

Two measured defects, both on the REAL ``server.main()`` -> ``run_stdio_proxy`` ->
``singleton._bridge`` path with the real ``stdio_server`` and
``quiet_when_reader_gone`` over real pipes (Windows, Python 3.13). Only the two
things that would start a backend are replaced in the child: ``ensure_server_running``
(it answers a port) and ``_proxy_streams`` (the pump to that backend).

1. **Blocked on stderr.** The proxy's own logger writes to its file, but every other
   logger (``mcp``, ``httpx``, ``anyio``) passes WARNING and above to the ROOT
   logger, which had no handler, so Python's last-resort handler wrote them to
   stderr. A client that is alive and not draining stderr (a Windows anonymous pipe
   holds 4096 bytes) therefore blocked the proxy inside ``logging`` after a few
   warnings. Measured before: still blocked at the bound with 64 KiB logged.
2. **Exit 120.** When the client goes, every pipe it held goes with it. ``reader_gone``
   pointed stdout at the null device and not stderr, so anything the proxy wrote to
   the dead stderr stayed in the buffer and the interpreter's final flush failed:
   exit 120, not 0.

A third shape is measured and deliberately NOT pinned: a client that closes stdout
and keeps stdin open leaves the proxy waiting, because ``stdio_server``'s stdin read
is a worker thread that anyio cannot cancel; it ends 0.08 s after stdin closes.

Every wait is bounded: there is no global pytest timeout. A child still alive at the
bound is killed and the test fails with a sentence naming what hung, and the child's
own ``faulthandler`` dump (to a file, never to the pipe under test) is attached.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import pathlib
import runpy
import subprocess
import sys
import textwrap
import time
from typing import NamedTuple

import pytest

from stealth_chrome_devtools_mcp.embedded import reader_gone

BOUND = 30
#: The child's own stack dump, early enough that the parent's kill has not erased it.
DUMP_AT = BOUND - 8
#: A third-party WARNING of about a kilobyte, as ``httpx`` and ``mcp`` write them.
KIB = "w" * 1023

_CHILD = textwrap.dedent(
    """
    import atexit, faulthandler, json, logging, os, sys, time, warnings
    import anyio
    from mcp import types
    from mcp.shared.message import SessionMessage

    cfg = json.loads(sys.argv[1])
    faulthandler.dump_traceback_later(
        cfg["dump_at"], exit=False, file=open(cfg["dump"], "w")
    )
    from stealth_chrome_devtools_mcp import server
    from stealth_chrome_devtools_mcp.embedded import singleton

    third_party = logging.getLogger("httpx")

    def say(text):
        # What the dependencies do: WARNING through THEIR logger, then the root.
        third_party.warning(text)

    def speak(scenario):
        if scenario == "gone-logged":
            say(cfg["kib"])
        elif scenario == "gone-direct":
            warnings.warn(cfg["kib"] + str(time.monotonic()))  # straight to stderr

    def tolerant_write(text):
        # What Python's own writers do with a dead stderr: try, and carry on.
        try:
            print(text, file=sys.stderr)
        except OSError:
            pass

    async def proxy_streams(client_read, client_write, port):
        scenario = cfg["scenario"]
        if scenario == "boom":
            raise RuntimeError("the proxy failed to start")
        if scenario.startswith("eof-"):
            # The usual way a client leaves: stdin ends first, stdout is never
            # written, so the stdout writer never meets EPIPE.
            async for _ in client_read:
                pass
            if scenario == "eof-warn":
                warnings.warn(cfg["kib"] + str(time.monotonic()))
            elif scenario == "eof-print":
                tolerant_write(cfg["kib"])
            elif scenario == "eof-bare-print":  # no try: the OSError is the proxy's
                print(cfg["kib"], file=sys.stderr)
            elif scenario == "eof-atexit":  # written while the interpreter comes down
                atexit.register(tolerant_write, cfg["kib"])
            return
        if scenario == "warnings":
            for _ in range(cfg["count"]):
                say(cfg["kib"])
            open(cfg["marker"], "w").write("logged")
            async for _ in client_read:  # until the client's stdin ends
                pass
            return
        await anyio.sleep(cfg["wait"])  # the parent closes its pipe ends meanwhile
        try:
            speak(scenario)  # the client is gone and nothing has noticed yet
            await client_write.send(SessionMessage(types.JSONRPCMessage(
                types.JSONRPCNotification(jsonrpc="2.0", method="ping"))))
            await anyio.sleep(30)  # the writer notices its reader is gone, cancels us
        finally:
            speak(scenario)  # and again while the proxy is coming down

    if cfg["scenario"] == "eof-after-loop":
        real_bridge = singleton._bridge

        async def bridge(port):
            await real_bridge(port)
            raise RuntimeError("raised after the proxy loop ended")

        singleton._bridge = bridge
    if cfg.get("unopenable_log"):
        # A directory where the log FILE should be: opening it fails at emit time.
        os.makedirs(os.path.join(cfg["logs"], "proxy-%d.log" % os.getpid()))
    singleton.ensure_server_running = lambda port=None: 4242
    singleton._proxy_streams = proxy_streams
    sys.argv = ["stealth-chrome-devtools-mcp", "--singleton-port", "4242"]
    server.main()
    """
)


class Run(NamedTuple):
    code: int
    seconds: float
    stderr: bytes
    log: str


def _spawn(tmp_path: pathlib.Path, scenario: str, *, log_dir=None, **extra):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    logs = tmp_path / "logs"
    env = dict(os.environ)
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        STEALTH_MCP_LOG_DIR=str(log_dir or logs),
        STEALTH_MCP_NO_ERROR_REPORTING="1",
        STEALTH_MCP_NO_AUTO_RECOVERY="1",
        STEALTH_MCP_BROWSER_SESSION_ROOT=str(tmp_path / "sessions"),
        PYTHONUTF8="1",
    )
    cfg = {
        "scenario": scenario,
        "dump_at": DUMP_AT,
        "dump": str(tmp_path / f"{scenario}-dump.txt"),
        "marker": str(tmp_path / f"{scenario}-marker.txt"),
        "kib": KIB,
        "logs": str(logs),
        "count": 256,  # KiB: more than a Linux pipe (64 KiB) holds, not just Windows
        "wait": 1.5,
        **extra,
    }
    child = subprocess.Popen(  # noqa: S603  PERMANENT(our own interpreter, fixed argv)
        [sys.executable, "-c", _CHILD, json.dumps(cfg)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    return child, cfg


def _hung(child: subprocess.Popen, cfg: dict, what: str) -> None:
    """Kill the child and fail naming what it was doing, with its own stack dump."""
    child.kill()
    child.wait()
    dump = pathlib.Path(cfg["dump"]).read_text(errors="replace")[-2500:]
    pytest.fail(f"{what}; its threads then (faulthandler):\n{dump}")


def _log_text(tmp_path: pathlib.Path) -> str:
    return "".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in sorted((tmp_path / "logs").glob("proxy-*.log"))
    )


def _close(*streams) -> None:
    for stream in streams:
        if stream is not None:
            stream.close()


def _gone(
    tmp_path: pathlib.Path, scenario: str, *, closes=("stdin", "stdout", "stderr")
) -> Run:
    """The client has exited: it closed its end of every pipe in ``closes``."""
    child, cfg = _spawn(tmp_path, scenario)
    started = time.monotonic()
    _close(*(getattr(child, name) for name in closes))
    try:
        code = child.wait(timeout=BOUND)
    except subprocess.TimeoutExpired:
        _hung(
            child, cfg, f"the proxy was still running {BOUND} s after its client went"
        )
    return Run(code, time.monotonic() - started, b"", _log_text(tmp_path))


def _alive_then_end(tmp_path: pathlib.Path, **extra) -> tuple[int, bytes, float, float]:
    """A live client that never drains stderr; the proxy logs 256 KiB of WARNING.

    Returns (exit code, what stderr held, seconds to log, seconds to exit after
    stdin ended). A child still blocked at the bound is killed and named.
    """
    child, cfg = _spawn(tmp_path, "warnings", **extra)
    started = time.monotonic()
    try:
        marker = tmp_path / "warnings-marker.txt"
        while not marker.exists():
            if child.poll() is not None or time.monotonic() - started > BOUND:
                break
            time.sleep(0.1)
        if not marker.exists():
            _hung(
                child,
                cfg,
                f"the proxy was still blocked {BOUND} s after it logged 256 KiB "
                "of WARNING (writing a stderr pipe nobody reads)",
            )
        logged_after = time.monotonic() - started
        closing = time.monotonic()
        child.stdin.close()  # the client ends the session
        try:
            code = child.wait(timeout=BOUND)
        except subprocess.TimeoutExpired:
            _hung(child, cfg, f"the proxy did not exit {BOUND} s after stdin ended")
        ended_after = time.monotonic() - closing
        stderr = child.stderr.read()
    finally:
        child.kill()
        _close(child.stdin, child.stdout, child.stderr)
    return code, stderr, logged_after, ended_after


class TestAliveButNotDrainingStderr:
    def test_a_stderr_pipe_nobody_reads_does_not_stop_the_proxy(self, tmp_path):
        """Defect 1: 256 KiB of third-party WARNING, 64 Windows pipes, unread."""
        code, stderr, logged, ended = _alive_then_end(tmp_path)
        print(f"logged 256 KiB in {logged:.1f} s, exit {code} {ended:.1f} s")
        assert code == 0
        assert stderr == b"", stderr[:500]
        assert _log_text(tmp_path).count(KIB) == 256, "every line is in the file"

    def test_a_log_dir_that_cannot_be_created_does_not_bring_stderr_back(
        self, tmp_path
    ):
        """No file handler to attach: ``lastResort`` must not take its place."""
        blocker = tmp_path / "blocker"
        blocker.write_text("a file where the log directory should go")
        code, stderr, logged, ended = _alive_then_end(
            tmp_path, log_dir=blocker / "logs"
        )
        print(f"no log dir: logged in {logged:.1f} s, exit {code} {ended:.1f} s")
        assert code == 0
        assert stderr == b"", stderr[:500]

    def test_a_log_file_that_cannot_be_opened_prints_no_logging_errors(self, tmp_path):
        """``delay=True`` opens at the first record; its failure is not stderr's."""
        code, stderr, logged, ended = _alive_then_end(tmp_path, unopenable_log=True)
        print(f"unopenable file: logged in {logged:.1f} s, exit {code} {ended:.1f} s")
        assert code == 0
        assert stderr == b"", stderr[:500]

    def test_the_warnings_are_not_lost_they_are_in_the_proxy_log(self, tmp_path):
        child, cfg = _spawn(tmp_path, "warnings", count=8)
        try:
            marker = tmp_path / "warnings-marker.txt"
            deadline = time.monotonic() + BOUND
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            assert marker.exists(), "the child never finished logging"
            child.stdin.close()
            child.wait(timeout=BOUND)
        finally:
            child.kill()
            _close(child.stdin, child.stdout, child.stderr)
        assert _log_text(tmp_path).count(KIB) == 8


class TestClientGone:
    """The client has exited and closed all three pipes: exit 0, whatever is written."""

    def test_a_warning_logged_after_the_client_went_still_exits_0(self, tmp_path):
        """Stdout writer meets EPIPE first. 1 KB logged to the dead stderr."""
        done = _gone(tmp_path, "gone-logged")
        print(f"gone-logged: exit {done.code} in {done.seconds:.1f} s")
        assert done.code == 0
        assert KIB in done.log

    def test_a_write_straight_to_the_dead_stderr_still_exits_0(self, tmp_path):
        """Stdout writer meets EPIPE first, with logging out of the way."""
        done = _gone(tmp_path, "gone-direct")
        print(f"gone-direct: exit {done.code} in {done.seconds:.1f} s")
        assert done.code == 0

    @pytest.mark.parametrize("scenario", ["eof-warn", "eof-print", "eof-atexit"])
    def test_the_usual_way_out_stdin_ends_first_exits_0(self, tmp_path, scenario):
        """Nothing is ever written to stdout, so no EPIPE: the proxy ends on stdin EOF.

        ``warnings.warn`` and a ``print`` to stderr after the loop, and a write
        made while the interpreter is coming down (an ``atexit`` handler the
        proxy's own code registered).
        """
        done = _gone(tmp_path, scenario)
        print(f"{scenario}: exit {done.code} in {done.seconds:.1f} s")
        assert done.code == 0


class TestABarePrintToTheDeadStderr:
    def test_exits_1_its_own_honest_code_and_not_120(self, tmp_path):
        """A write that does not catch its error raises ``OSError`` at the call.

        The process then dies of that exception: exit 1, which is its truthful
        code. Before the guard the unflushable remainder of the traceback turned
        that 1 into 120.
        """
        done = _gone(tmp_path, "eof-bare-print")
        print(f"eof-bare-print: exit {done.code} in {done.seconds:.1f} s")
        assert done.code == 1


class TestStderrWithALiveReaderIsLeftAlone:
    def test_a_traceback_after_the_proxy_loop_still_reaches_it(self, tmp_path):
        child, cfg = _spawn(tmp_path, "eof-after-loop")
        try:
            child.stdin.close()
            try:
                code = child.wait(timeout=BOUND)
            except subprocess.TimeoutExpired:
                _hung(child, cfg, f"the proxy did not end {BOUND} s after it failed")
            stderr = child.stderr.read()
        finally:
            child.kill()
            _close(child.stdin, child.stdout, child.stderr)
        assert code != 0
        assert b"RuntimeError: raised after the proxy loop ended" in stderr, stderr[
            -500:
        ]


class TestStartupFailureIsStillSeen:
    def test_an_uncaught_failure_reaches_the_stderr_a_human_reads(self, tmp_path):
        """What a person running the proxy in a terminal needs is not silenced."""
        child, cfg = _spawn(tmp_path, "boom")
        try:
            child.stdin.close()
            try:
                code = child.wait(timeout=BOUND)
            except subprocess.TimeoutExpired:
                _hung(child, cfg, f"the proxy did not end {BOUND} s after it failed")
            stderr = child.stderr.read()
        finally:
            child.kill()
            _close(child.stdin, child.stdout, child.stderr)
        assert code != 0
        assert b"RuntimeError: the proxy failed to start" in stderr, stderr[-500:]


class _Stderr:
    def __init__(self, flush_error: BaseException | None) -> None:
        self.flush_error = flush_error

    def flush(self) -> None:
        if self.flush_error is not None:
            raise self.flush_error


class TestTheExitGuard:
    """``abandon_stderr_if_dead`` runs at exit, before the interpreter's own flush."""

    @pytest.fixture
    def abandoned(self, monkeypatch):
        calls: list[int] = []
        monkeypatch.setattr(reader_gone, "abandon_stderr", lambda: calls.append(1))
        return calls

    def test_a_stderr_that_flushes_is_never_redirected(self, monkeypatch, abandoned):
        monkeypatch.setattr(sys, "stderr", _Stderr(None))
        reader_gone.abandon_stderr_if_dead()
        assert abandoned == []

    @pytest.mark.parametrize(
        "error", [BrokenPipeError(), OSError(22, "Invalid argument"), ValueError()]
    )
    def test_a_stderr_that_cannot_flush_is_redirected(
        self, monkeypatch, abandoned, error
    ):
        monkeypatch.setattr(sys, "stderr", _Stderr(error))
        reader_gone.abandon_stderr_if_dead()
        assert abandoned == [1]

    def test_calling_it_again_leaves_one_guard_not_several(self):
        """Idempotent on the REAL ``atexit``, counted by how often it RUNS.

        ``atexit._ncallbacks()`` is no count of live handlers (it keeps the slot
        of an unregistered one), so a child interpreter calls ``quiet_stderr``
        three times with a counting stand-in for the guard and exits: the real
        ``atexit`` runs whatever is still registered. It also leaves logging
        with nowhere to write.
        """
        code = textwrap.dedent(
            """
            import logging, sys
            from stealth_chrome_devtools_mcp.embedded import reader_gone

            reader_gone.abandon_stderr_if_dead = lambda: print("GUARD-RAN")
            for _ in range(3):
                reader_gone.quiet_stderr()
            print("LASTRESORT", logging.lastResort, "RAISE", logging.raiseExceptions)
            """
        )
        done = subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "STEALTH_MCP_NO_ERROR_REPORTING": "1"},
        )
        assert done.returncode == 0, done.stderr
        assert done.stdout.count("GUARD-RAN") == 1, done.stdout
        assert "LASTRESORT None RAISE False" in done.stdout


class TestOnlyTheStdioProxyIsQuieted:
    """The backend and the CLI have a stderr somebody reads, or a log of their own.

    ``conftest`` unregisters the exit guard after every test, so a product path
    that registered it outside the proxy would be cleaned up silently there: this
    class is what would notice. Each test fails if ``quiet_stderr()`` moves out of
    the stdio branch of ``server.main``.
    """

    @pytest.fixture
    def spy(self, monkeypatch):
        """Count calls to the REAL ``quiet_stderr`` and to ``atexit.register``."""
        calls: list[str] = []
        real = reader_gone.quiet_stderr

        def counting() -> None:
            calls.append("quiet_stderr")
            real()

        monkeypatch.setattr(reader_gone, "quiet_stderr", counting)
        monkeypatch.setattr(logging, "raiseExceptions", True)
        monkeypatch.setattr(logging, "lastResort", logging.lastResort)
        monkeypatch.setattr(
            atexit, "register", lambda fn, *a, **k: calls.append(f"atexit:{fn}")
        )
        monkeypatch.setattr(atexit, "unregister", lambda fn: None)
        return calls

    def _start_seams(self, monkeypatch) -> list[str]:
        """Everything that would start a backend or a proxy, replaced.

        Returns the list the ``runpy.run_path`` stand-in appends to.
        """
        runpy_calls: list[str] = []
        from stealth_chrome_devtools_mcp import server as entrypoint
        from stealth_chrome_devtools_mcp.embedded import logging_setup, singleton

        monkeypatch.setattr(logging_setup, "configure_logging", lambda role: None)
        monkeypatch.setattr(entrypoint, "_start_proxy_error_reporting", lambda: None)
        monkeypatch.setattr(singleton, "ensure_server_running", lambda port: 4242)
        monkeypatch.setattr(singleton, "run_stdio_proxy", lambda port: None)
        monkeypatch.setattr(
            runpy, "run_path", lambda *a, **k: runpy_calls.append(a[0] if a else "")
        )
        return runpy_calls

    def test_the_stdio_branch_quiets_it_once_and_effectively(self, spy, monkeypatch):
        self._start_seams(monkeypatch)
        monkeypatch.setattr(sys, "argv", ["stealth-chrome-devtools-mcp"])
        from stealth_chrome_devtools_mcp import server as entrypoint

        entrypoint.main()
        assert [c for c in spy if c == "quiet_stderr"] == ["quiet_stderr"]
        assert any(c.startswith("atexit:") for c in spy)
        assert logging.raiseExceptions is False
        assert logging.lastResort is None

    def test_the_backend_role_leaves_it_alone(self, spy, monkeypatch):
        """``--transport http`` is the runpy branch that becomes the backend."""
        runpy_calls = self._start_seams(monkeypatch)
        monkeypatch.setattr(sys, "argv", ["x", "--transport", "http"])
        lastresort = logging.lastResort
        from stealth_chrome_devtools_mcp import server as entrypoint

        entrypoint.main()
        assert runpy_calls, "premise: the http branch reached the runpy load"
        assert spy == []
        assert logging.raiseExceptions is True
        assert logging.lastResort is lastresort

    def test_the_cli_leaves_it_alone(self, spy, capsys):
        from stealth_chrome_devtools_mcp import cli

        assert cli.main([]) != 0  # no verb: argparse's usage, nothing started
        assert "usage" in capsys.readouterr().out.lower()
        assert spy == []
        assert logging.raiseExceptions is True
