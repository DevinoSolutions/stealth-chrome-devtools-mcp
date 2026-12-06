"""THE one home for "the reader of this process's stdout has gone" (T-23933).

A process that writes to a pipe is told, by the OS, when nobody reads the other
end any more. That is an ordinary end for a program whose job is to talk to a
client, not a failure of the program. Two surfaces here answer it, and they must
agree on what the event IS, so they share this one definition:

* the ``stealthy`` CLI (``cli_call``) turns it into exit 141 and a quiet stdout;
* the stdio proxy (``singleton._bridge``) turns it into a quiet normal exit.

The same proxy has a second, separate rule for its STDERR (T-24809, ``quiet_stderr``
and ``abandon_stderr_if_dead``): a client that leaves usually ends stdin first and
never sees stdout written, so it cannot hang on the stdout event.

What the event looks like, measured
-----------------------------------
* **POSIX:** ``BrokenPipeError`` (``EPIPE``).
* **Windows:** a bare ``OSError`` with ``EINVAL`` (22), measured on a real closed
  pipe both by the CLI (round 4) and by the stdio proxy's own writer (T-23933).
  ``EINVAL`` is a far broader errno than ``EPIPE`` and a cold start's own
  ``OSError(22)`` would read as a client leaving, so that arm exists on Windows
  only, the one platform it was measured on.

Why the proxy needs more than the type
--------------------------------------
``mcp.server.stdio.stdio_server`` runs its ``stdout_writer`` in a task group. When
the client (Claude Code) exits, that writer's ``await stdout.flush()`` gets the
error above, the group cancels the body, and the exception leaves the ``async
with`` as a ``BaseExceptionGroup`` (anyio always wraps, and Python 3.14 shows it
as a group holding the ``BrokenPipeError``). Nothing in ``_bridge`` caught it, so
it reached ``sys.excepthook``: a traceback, exit 1, and a Sentry issue
(``STEALTH-CHROME-DEVTOOLS-MCP-FA``, 626 events on 2.1.68).

An error type is not enough to call it "the client left". The same
``BrokenPipeError`` or Windows ``OSError(22)`` out of the proxy's OWN work (a
socket to the backend, a cold start) is a real defect. So the proxy's test is the
type AND the origin: the leaf's traceback passes through ``stdout_writer`` in
``mcp.server.stdio``. A group is accepted only if EVERY leaf passes, so a group
that also holds an unrelated error is re-raised whole and still reported.

A leaf: stdlib only.
"""

from __future__ import annotations

import atexit
import contextlib
import errno
import logging
import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import TracebackType

logger = logging.getLogger(__name__)

#: Read at call time, not bound into a default, so a test can pin both arms.
WINDOWS = sys.platform == "win32"

#: Where ``stdio_server`` writes the client's stdout, as a frame names it.
STDIO_MODULE = "mcp.server.stdio"
STDIO_WRITER = "stdout_writer"


def is_reader_gone(exc: BaseException, *, windows: bool | None = None) -> bool:
    """Is ``exc`` a write to a stdout whose reader has left?

    Two measured spellings of ONE event: see the module docstring. ``windows``
    defaults to the real platform (:data:`WINDOWS`).
    """
    on_windows = WINDOWS if windows is None else windows
    return isinstance(exc, BrokenPipeError) or (
        isinstance(exc, OSError)
        and (exc.errno == errno.EPIPE or (on_windows and exc.errno == errno.EINVAL))
    )


def _abandon(name: str) -> None:
    """Point this process's ``sys.<name>`` at the void, once its reader has gone.

    Whatever was buffered is still flushed when the interpreter finalises, that
    write fails again OUTSIDE every handler there is, and CPython answers with
    ``Exception ignored in: <_io.TextIOWrapper name='<stdout>'>`` on stderr and
    exit **120**. Re-pointing the descriptor at the null device makes that final
    flush a no-op, so the code we chose is the code the shell sees.

    Tolerating a missing ``fileno`` is the whole mechanism and not laziness: a
    captured or replaced stream has no descriptor, and a stream that owns none
    cannot fail to flush one. A ``None`` stream (no console) has no ``fileno``
    either, which is the ``AttributeError`` arm.

    **Nothing in this body may raise.** Every caller sits inside a handler, so an
    escape here reaches ``sys.excepthook`` (round-4 M1: ``os.open`` sat unguarded
    between two guarded calls and EMFILE took it).
    """
    try:
        target = getattr(sys, name).fileno()
    except (OSError, ValueError, AttributeError):
        # Asked FIRST so the null device is never opened for a stream that cannot
        # use it.
        return
    try:
        spare = os.open(os.devnull, os.O_WRONLY)
    except OSError:
        # Descriptor exhaustion. The exit flush may then still fail and cost
        # us 120, but that is the interpreter's code and not an escape of ours.
        return
    try:
        os.dup2(spare, target)
    except OSError:
        # A `dup2` that fails leaves the descriptor exactly as it was — the
        # redirect did not happen, nothing was half-done — so the worst outcome
        # is the 120 this exists to prevent, never a traceback out of the caller.
        pass
    finally:
        with contextlib.suppress(OSError):
            os.close(spare)


def abandon_stdout() -> None:
    """Point stdout at the void: the reader of THIS stream has gone.

    The CLI's event (``stealthy ... | head -1``), where stderr is still a terminal
    somebody reads, so it is deliberately the only stream touched.
    """
    _abandon("stdout")


def abandon_stderr() -> None:
    """Point stderr at the void: nothing is going to read it again.

    Reached only through :func:`abandon_stderr_if_dead`, which has just seen a
    flush of it fail. Not part of :func:`abandon_stdout`: the CLI's stderr is a
    terminal that outlives its stdout pipe.
    """
    _abandon("stderr")


def abandon_stderr_if_dead() -> None:
    """At exit, flush stderr; if that fails, abandon it (T-24809).

    A client that exits closes every pipe it held. Anything the proxy then writes
    to its stderr (a ``warnings`` text, a ``print``, an ``atexit`` handler) fails
    at the write and STAYS in the buffer, and the interpreter's own final flush
    fails on it: exit 120. That happens whichever way the client left, the stdout
    writer's EPIPE or, the usual way, stdin ending first with nothing ever
    written to stdout, so this is not tied to either event.

    It tries the flush instead of probing the pipe: the flush is exactly what
    would fail at finalisation, it needs no platform test (Windows reports a dead
    pipe as ``OSError(EINVAL)``, POSIX as ``BrokenPipeError`` because Python
    ignores SIGPIPE, and both are ``OSError``), and a stderr somebody still reads
    flushes, so it is never redirected. A zero-byte write would prove nothing:
    POSIX returns 0 for it without looking at the readers.

    What it cannot see is a write made AFTER it has run: :func:`quiet_stderr`
    registers it at the proxy's start so that only a handler registered before
    that, or the interpreter's own teardown, runs later.
    """
    try:
        sys.stderr.flush()
    except (OSError, ValueError, AttributeError):
        # The buffered text cannot be delivered and never will be: dropping it is
        # the point (``None``, a closed stream and a dead pipe all land here).
        abandon_stderr()


def quiet_stderr() -> None:
    """Make the stdio proxy's stderr something that cannot decide how it ends.

    Called once, first, from the proxy's start. A pipe nobody reads holds 4096
    bytes on Windows, so a client that is alive and does not drain stderr blocked
    the proxy in the logging module after a few warnings; and one that has gone
    turned the buffered remainder into exit 120 (above).

    * ``logging.lastResort`` is what writes a handler-less record (a dependency's
      WARNING when ``configure_logging`` could not create the log directory) to
      stderr, and ``logging.raiseExceptions`` is what makes a handler that fails
      (a log file that cannot be opened when the first record arrives) print a
      multi-KB "Logging error" there for every record. Both are switched off for
      this process only. A record the proxy cannot file is then dropped, which is
      the cost, instead of stalling the proxy.
    * :func:`abandon_stderr_if_dead` runs at exit. Idempotent.
    """
    logging.raiseExceptions = False
    logging.lastResort = None
    atexit.unregister(abandon_stderr_if_dead)
    atexit.register(abandon_stderr_if_dead)


def _written_by_stdio_server(exc: BaseException) -> bool:
    """Did ``exc`` pass through ``stdio_server``'s ``stdout_writer``?

    The traceback is read, not the message: a frame is what says WHERE the write
    failed, and an unrelated ``BrokenPipeError`` has none of these frames.
    """
    traceback: TracebackType | None = exc.__traceback__
    while traceback is not None:
        frame = traceback.tb_frame
        if (
            frame.f_globals.get("__name__") == STDIO_MODULE
            and frame.f_code.co_name == STDIO_WRITER
        ):
            return True
        traceback = traceback.tb_next
    return False


def _is_the_client_leaving(exc: BaseException) -> bool:
    """One LEAF: the stdio writer's reader-gone error. A group is never a leaf."""
    return is_reader_gone(exc) and _written_by_stdio_server(exc)


def is_the_client_leaving(exc: BaseException) -> bool:
    """Is ``exc`` the stdio writer losing its reader, and nothing else?

    A bare exception qualifies by itself; a group only if EVERY leaf does, so a
    group mixing it with any other failure is a real failure and is not this.
    """
    if isinstance(exc, BaseExceptionGroup):
        _matched, rest = exc.split(_is_the_client_leaving)
        return rest is None
    return _is_the_client_leaving(exc)


@contextlib.contextmanager
def quiet_when_reader_gone() -> Iterator[None]:
    """Let the stdio proxy end normally when its client has gone.

    Wrap the ``async with stdio_server()`` block. Whatever leaves it that
    :func:`is_the_client_leaving` accepts ends the block quietly with stdout
    abandoned (see :func:`abandon_stdout`); anything else, a mixed group
    included, propagates unchanged.
    """
    try:
        yield
    except (BaseExceptionGroup, OSError) as exc:
        if not is_the_client_leaving(exc):
            raise
        abandon_stdout()
        logger.info("the stdio client went away; ending the proxy")
