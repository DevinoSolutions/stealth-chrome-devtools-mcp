"""The stdio proxy ends quietly when its client has gone (T-23933).

Sentry STEALTH-CHROME-DEVTOOLS-MCP-FA (626 events on 2.1.68, CPython 3.14): after
Claude Code exits, ``mcp.server.stdio``'s ``stdout_writer`` gets EPIPE from
``await stdout.flush()``, anyio's task group wraps it in an ``ExceptionGroup``, and
nothing in ``singleton._bridge`` caught it, so it reached ``sys.excepthook``:
traceback, exit 1, an issue.

Every shape here is built the way the library builds it: the REAL ``stdio_server``
over a stdout whose descriptor refuses the write, so the group, its nesting and the
traceback frames the rule reads are anyio's and the SDK's own, not a hand-made
lookalike. One node runs the whole thing in a child process over a really closed
pipe. Both directions are pinned: the client leaving is quiet, and every other
failure, a group that merely CONTAINS it included, still surfaces.

Every wait is bounded: there is no global pytest timeout.
"""

from __future__ import annotations

import asyncio
import errno
import io
import subprocess
import sys
import textwrap
from typing import TYPE_CHECKING

import anyio
import pytest
from mcp import types
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage

from stealth_chrome_devtools_mcp.embedded import reader_gone, singleton

if TYPE_CHECKING:
    import pathlib

BOUND = 20


class _RefusingStdout(io.RawIOBase):
    """The write end of a pipe whose reader has gone: its FIRST write fails.

    Only the first, so that the wrapper the SDK builds can be finalised without
    an unraisable error landing on whichever test the garbage collector picks.
    """

    def __init__(self, error: OSError) -> None:
        self.error = error
        self.refused = 0

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        if not self.refused:
            self.refused += 1
            raise self.error
        return len(data)


class _Stdio:
    """Stands in for ``sys.stdout`` / ``sys.stdin``: ``stdio_server`` reads ``.buffer``."""

    def __init__(self, buffer) -> None:
        self.buffer = buffer


@pytest.fixture
def closed_stdout(monkeypatch):
    """``sys.stdout`` is a pipe nobody reads; ``sys.stdin`` is already at EOF.

    ``sys.stderr`` is a stream with no descriptor: the proxy abandons it too
    (T-24809), and pytest's own capture file is a real descriptor that a test
    must never point at the null device.
    """

    def install(error: OSError) -> _RefusingStdout:
        raw = _RefusingStdout(error)
        monkeypatch.setattr(sys, "stdout", _Stdio(io.BufferedWriter(raw)))
        monkeypatch.setattr(sys, "stdin", _Stdio(io.BytesIO(b"")))
        monkeypatch.setattr(sys, "stderr", io.StringIO())
        return raw

    return install


def _broken_pipe() -> BrokenPipeError:
    return BrokenPipeError(errno.EPIPE, "Broken pipe")


def _notification() -> SessionMessage:
    return SessionMessage(
        types.JSONRPCMessage(types.JSONRPCNotification(jsonrpc="2.0", method="ping"))
    )


async def _write_one_and_wait() -> None:
    """The proxy's role: a message for the client, then waiting on the backend."""
    async with stdio_server() as (_read, write):
        with anyio.fail_after(BOUND):
            await write.send(_notification())
            await anyio.sleep(BOUND)


def _the_groups_stdio_server_raises() -> BaseExceptionGroup:
    """The REAL exception: what ``stdio_server`` raises once the client is gone."""
    with pytest.raises(BaseExceptionGroup) as raised:
        asyncio.run(_write_one_and_wait())
    return raised.value


def _leaf(group: BaseExceptionGroup) -> BaseException:
    leaves = []

    def collect(exc: BaseException) -> None:
        if isinstance(exc, BaseExceptionGroup):
            for member in exc.exceptions:
                collect(member)
        else:
            leaves.append(exc)

    collect(group)
    assert len(leaves) == 1, leaves
    return leaves[0]


def _quietly(exc: BaseException) -> None:
    """Raise ``exc`` inside the context the proxy wraps ``stdio_server`` in."""
    with reader_gone.quiet_when_reader_gone():
        raise exc


class TestTheRealShape:
    def test_stdio_server_raises_a_group_holding_the_broken_pipe(self, closed_stdout):
        """The premise, measured on the running Python: a GROUP, not the bare error."""
        closed_stdout(_broken_pipe())
        group = _the_groups_stdio_server_raises()
        assert isinstance(group, BaseExceptionGroup)
        assert isinstance(_leaf(group), BrokenPipeError)

    def test_the_bridge_ends_quietly_when_the_client_has_gone(
        self, closed_stdout, monkeypatch
    ):
        """The defect: ``_bridge`` let that group reach ``sys.excepthook``."""
        closed_stdout(_broken_pipe())
        abandoned = []
        monkeypatch.setattr(reader_gone, "abandon_stdout", lambda: abandoned.append(1))
        monkeypatch.setattr(reader_gone, "abandon_stderr", lambda: abandoned.append(2))

        async def proxy(_read, write, _port):
            await write.send(_notification())
            await anyio.sleep(BOUND)

        monkeypatch.setattr(singleton, "_proxy_streams", proxy)

        async def run() -> None:
            with anyio.fail_after(BOUND):
                await singleton._bridge(0)

        asyncio.run(run())  # returning at all is the claim: nothing raised
        assert abandoned == [1, 2]  # both of the dead client's pipes

    def test_a_group_inside_a_group_is_the_same_event(self, closed_stdout):
        closed_stdout(_broken_pipe())
        inner = _the_groups_stdio_server_raises()
        outer = ExceptionGroup("outer", [inner])
        _quietly(outer)
        _quietly(ExceptionGroup("outermost", [outer]))

    def test_the_bare_error_is_the_same_event(self, closed_stdout):
        """An anyio that does not wrap, or a flush outside the group."""
        closed_stdout(_broken_pipe())
        _quietly(_leaf(_the_groups_stdio_server_raises()))


class TestEverythingElseStillSurfaces:
    def test_a_group_that_also_holds_another_failure_is_reported_whole(
        self, closed_stdout
    ):
        closed_stdout(_broken_pipe())
        leaving = _the_groups_stdio_server_raises()
        mixed = ExceptionGroup("mixed", [leaving, RuntimeError("a real defect")])
        with pytest.raises(ExceptionGroup) as raised:
            _quietly(mixed)
        assert raised.value is mixed

    def test_a_broken_pipe_from_anywhere_but_the_stdout_writer_is_reported(self):
        """The proxy's own sockets can break too; that is not "the client left"."""
        elsewhere = _broken_pipe()
        with pytest.raises(BrokenPipeError):
            _quietly(elsewhere)
        group = ExceptionGroup("g", [_broken_pipe()])
        with pytest.raises(ExceptionGroup) as raised:
            _quietly(group)
        assert raised.value is group

    def test_a_reset_is_not_the_measured_event_and_is_reported(self, closed_stdout):
        closed_stdout(ConnectionResetError(errno.ECONNRESET, "Connection reset"))
        group = _the_groups_stdio_server_raises()
        with pytest.raises(BaseExceptionGroup) as raised:
            _quietly(group)
        assert raised.value is group

    def test_cancellation_is_never_swallowed(self):
        with pytest.raises(asyncio.CancelledError):
            with reader_gone.quiet_when_reader_gone():
                raise asyncio.CancelledError


class TestTheWindowsSpelling:
    """A closed pipe is a bare ``OSError(EINVAL)`` there (measured), and only there."""

    @pytest.fixture
    def einval(self, closed_stdout):
        closed_stdout(OSError(errno.EINVAL, "Invalid argument"))
        return _the_groups_stdio_server_raises()

    def test_on_windows_it_is_the_client_leaving(self, einval, monkeypatch):
        monkeypatch.setattr(reader_gone, "WINDOWS", True)
        _quietly(einval)

    def test_elsewhere_it_is_reported(self, einval, monkeypatch):
        monkeypatch.setattr(reader_gone, "WINDOWS", False)
        with pytest.raises(BaseExceptionGroup) as raised:
            _quietly(einval)
        assert raised.value is einval

    def test_the_windows_arm_is_bound_to_the_real_platform(self):
        assert reader_gone.WINDOWS is (sys.platform == "win32")


def test_the_cli_and_the_proxy_share_one_definition_of_a_gone_reader(monkeypatch):
    """A second predicate would drift; the CLI's name is a delegate of this one."""
    from stealth_chrome_devtools_mcp import cli_call

    for windows in (True, False):
        monkeypatch.setattr(cli_call, "_WINDOWS", windows)
        for exc in (
            _broken_pipe(),
            OSError(errno.EINVAL, "Invalid argument"),
            OSError(errno.ENOENT, "No such file"),
            RuntimeError("x"),
        ):
            assert cli_call._reader_gone(exc) is reader_gone.is_reader_gone(
                exc, windows=windows
            )


_CHILD = textwrap.dedent(
    """
    import faulthandler
    import sys
    import anyio
    from mcp import types
    from mcp.server.stdio import stdio_server
    from mcp.shared.message import SessionMessage
    from stealth_chrome_devtools_mcp.embedded import reader_gone

    quiet = sys.argv[1] == "quiet"
    sys.stderr.write("." * int(sys.argv[2]))  # stderr volume the parent must survive
    sys.stderr.flush()
    # A child still here at the parent's bound says where, on stderr.
    faulthandler.dump_traceback_later(int(sys.argv[3]), exit=False)

    async def body():
        async with stdio_server() as (_read, write):
            await anyio.sleep(2)  # the parent closes its read end meanwhile
            await write.send(SessionMessage(types.JSONRPCMessage(
                types.JSONRPCNotification(jsonrpc="2.0", method="ping"))))
            await anyio.sleep(30)

    async def main():
        if quiet:
            with reader_gone.quiet_when_reader_gone():
                await body()
        else:
            await body()

    anyio.run(main)
    """
)

CHILD_BOUND = BOUND * 3


def _run_child(
    mode: str, tmp_path: pathlib.Path, *, noise: int = 0
) -> subprocess.CompletedProcess:
    """The real thing: a child whose stdout pipe has really lost its reader.

    Its stderr goes to a FILE, never to a pipe. A pipe the parent does not drain
    while it waits holds 4096 bytes on Windows, and the loud child's traceback is
    about that long (3672 B on 3.11.14, 4074 B on 3.13.18, more under a longer
    path), so on the release gate's Windows py3.13 cell (T-24808) the child blocked
    in ``traceback.print`` on a full pipe and ``wait`` timed out at 60 s with
    nothing said: the test, not the proxy, was what hung. ``noise`` is that many
    bytes written to stderr first, to pin the volume whatever the paths are.
    """
    stderr_path = tmp_path / f"{mode}-stderr.txt"
    with stderr_path.open("wb") as stderr:
        child = subprocess.Popen(
            [sys.executable, "-c", _CHILD, mode, str(noise), str(CHILD_BOUND - 5)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
        )
        try:
            assert child.stdout is not None and child.stdin is not None
            child.stdout.close()  # nobody reads the child's stdout any more...
            child.stdin.close()  # ...and nobody writes its stdin: the client is gone
            try:
                code = child.wait(timeout=CHILD_BOUND)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                pytest.fail(
                    f"the {mode} child was still running {CHILD_BOUND} s after its "
                    "client went; its threads then (faulthandler, from its stderr):\n"
                    + stderr_path.read_text(errors="replace")[-3000:]
                )
        finally:
            child.kill()
            for stream in (child.stdin, child.stdout):
                if stream is not None:
                    stream.close()
    return subprocess.CompletedProcess(child.args, code, b"", stderr_path.read_bytes())


def test_a_real_closed_pipe_ends_the_child_with_exit_0_and_a_silent_stderr(tmp_path):
    raised = _run_child("loud", tmp_path)
    assert raised.returncode != 0, "premise: without the fix the child crashes"
    assert b"Error" in raised.stderr, raised.stderr

    quiet = _run_child("quiet", tmp_path)
    assert quiet.returncode == 0, quiet.stderr
    assert quiet.stderr == b"", quiet.stderr


def test_a_child_whose_stderr_outgrows_a_pipe_is_still_waited_for_and_read(tmp_path):
    """T-24808: 64 KiB is sixteen pipes' worth, whatever the paths in a traceback."""
    raised = _run_child("loud", tmp_path, noise=64 * 1024)
    assert raised.returncode != 0
    assert raised.stderr.startswith(b"." * 1024)
    assert b"Error" in raised.stderr
