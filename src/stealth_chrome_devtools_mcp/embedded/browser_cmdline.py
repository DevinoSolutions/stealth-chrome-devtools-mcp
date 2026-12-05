"""THE one home for what a RUNNING browser's own command line says about it.

Four facts about one browser, and a fifth job (:func:`named_processes`, the one
walk of the process table). The four exist because a browser that outlived the
backend which spawned it (F-888) has nothing else left to describe it: the
process that knew which of its processes was the browser, its port, its
headlessness and the proxy it was dialling through has exited, and the record
that process wrote may never have existed — the stranded Seller Central Chrome
(pid 115652) has no entry at all, because the successor backend rewrote
``browser_pids.json`` without it.

So the argv IS the record for these facts, and each one is read the same way:
``psutil`` gives a LIST, never a command string, so quoting is a non-issue, and
both spellings of a flag are accepted because a caller's args reach Chrome
through ``merge_browser_args`` while nodriver appends its own with ``=``.

A leaf: ``psutil``, stdlib ``socket``, ``debug_logger`` (a skipped process is
logged), ``pid_alive`` (whether a pid whose argv came back empty is still running)
and ``browser_pid_registry`` for the two things it must not re-spell — what a
usable port is, and how two paths are compared. It states FACTS and decides
nothing: every judgement is ``browser_reattach``'s and ``profile_lock``'s, its
two consumers of the argv facts since F-931. The process walk is read by
``process_cleanup``'s two scans and ``spawn_exhaustion.live_chromium_processes``
(T-11618).
"""

from __future__ import annotations

import contextlib
import contextvars
import socket
from dataclasses import dataclass, field
from time import sleep
from typing import TYPE_CHECKING

import psutil

if TYPE_CHECKING:  # pragma: no cover - typing only
    from collections.abc import Callable, Collection, Iterator
    from pathlib import Path

from stealth_chrome_devtools_mcp.embedded import browser_pid_registry, pid_alive
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger

DEBUG_PORT_FLAG = "--remote-debugging-port"

# Chromium gives every CHILD process a ``--type=`` (renderer, gpu-process,
# utility, crashpad-handler); the browser process alone has none. That is what
# `browser_process` reads, and it is the only structural difference in the argv.
TYPE_FLAG = "--type"

# Only a proxy on one of these is ours to judge: the authenticated forwarder
# always binds loopback, and a remote proxy was never tied to a backend's life.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})

# A loopback connect either answers or refuses at once; this only bounds a
# pathological local firewall, and it is spent once per adoption candidate.
_PROXY_PROBE_SECONDS = 0.5

# How long a browser process that refused its command line is given before it is
# asked once more (T-24672). The refusals worth waiting for are a helper in the
# middle of its own start or exit, which settle in tens of milliseconds; the same
# order as ``profile_copy.RENAME_BACKOFF_SECONDS``, the other short wait on a
# racing process. A leaf does not import that, so the value is spelled here.
_REREAD_PAUSE_SECONDS = 0.1


def arguments(pid: int) -> list[str]:
    """That pid's argv, or empty when it cannot be read.

    ``SystemError`` is the macOS binding's own failure (psutil 7.2.2,
    "proc_cmdline returned a result with an exception set", seen for a process
    that was exiting): it is not a ``psutil.Error``, so it is named here."""
    try:
        return list(psutil.Process(pid).cmdline())
    except (psutil.Error, OSError, ValueError, SystemError):
        return []


@dataclass
class _Sweep:
    """What one sweep remembers between its questions: which (pid, kept?) verdicts
    it has already reported, and whether it has already spent its one pause."""

    noted: set[tuple[int, bool]] = field(default_factory=set)
    paused: bool = False


_SWEEP: contextvars.ContextVar[_Sweep | None] = contextvars.ContextVar(
    "browser_cmdline_sweep", default=None
)


@contextlib.contextmanager
def sweep() -> Iterator[None]:
    """One sweep over many directories (T-24672): inside it a pid is reported once
    per verdict (at most twice: cleared, and kept) and the re-read pause is paid
    ONCE, however many directories ask. A sweep
    nested in another is the outer one, so reaper and cap sweep share a scope."""
    if _SWEEP.get() is not None:
        yield
        return
    token = _SWEEP.set(_Sweep())
    try:
        yield
    finally:
        _SWEEP.reset(token)


def unreadable_browsers(
    is_browser_name: Callable[[str], bool], profile: Path | None = None
) -> tuple[int, ...]:
    """The pids of browser-named processes whose command line cannot be READ
    (``AccessDenied``: an elevated or another user's Chrome). A process like that
    names no profile to any scan, so its profile reads as FREE; a caller about to
    DELETE a profile asks this first, because the holder is then not ruled out
    (T-5968). Spawn selection does not: refusing every spawn because some other
    user runs a Chrome would be a different, much larger change.

    With *profile*, the caller is asking about THAT directory, and a refusal is
    read once more after :data:`_REREAD_PAUSE_SECONDS` (T-24672): a process that
    is gone then (``NoSuchProcess``, a zombie included), or readable and on
    another ``--user-data-dir``, no longer stands in the way, and the caller says
    why in one line. A process still refused, one that answers an empty argv (a
    live Chrome does during its launcher ``exec``), one that fails any other way,
    and one now readable ON *profile* all stay in the answer: nothing is assumed
    safe because it is the same user's, since an elevated or protected process
    of one's own is unreadable for good. Inside :func:`sweep` the pause is paid
    once and each pid is reported once per verdict. Without *profile* the answer is the
    first read's, unchanged."""
    refused = []
    for process, name in named_processes():
        if not is_browser_name(name):
            continue
        try:
            process.cmdline()
        except psutil.AccessDenied:
            refused.append((process, name))
        except (psutil.Error, OSError, SystemError):
            continue
    if profile is None or not refused:
        return tuple(process.pid for process, _name in refused)
    return tuple(process.pid for process, _name in _reread(refused, profile))


def _second_read(process: psutil.Process, target: str | None) -> tuple[bool, str]:
    """Whether *process*, refused a moment ago, STILL stands in the way of the
    directory *target* (normalized), and the clause that says what the second
    read found. Only two findings clear it: the process is gone, or it answers a
    command line that names another ``--user-data-dir``. Everything else keeps it
    in the way, an empty argv and an unexpected failure included."""
    try:
        cmdline = process.cmdline()
    except psutil.NoSuchProcess:
        return False, "is gone on a second read"
    except (psutil.Error, OSError, SystemError):
        return True, "still cannot be read"
    if not cmdline:
        return True, "still cannot be read (it answers an empty command line)"
    on_disk = browser_pid_registry.normalize_path(
        flag_value(cmdline, "--user-data-dir")
    )
    if on_disk != target:
        return False, "is on another profile on a second read"
    return True, "can be read on a second read and has this profile open"


def _reread(
    refused: list[tuple[psutil.Process, str]], profile: Path
) -> list[tuple[psutil.Process, str]]:
    """Of *refused*, the ones still standing in the way of *profile*, each
    reported once per sweep (see :func:`unreadable_browsers`)."""
    state = _SWEEP.get()
    if state is None or not state.paused:
        sleep(_REREAD_PAUSE_SECONDS)
        if state is not None:
            state.paused = True
    target = browser_pid_registry.normalize_path(str(profile))
    blocking = []
    for process, name in refused:
        blocks, finding = _second_read(process, target)
        if blocks:
            blocking.append((process, name))
        if state is not None:
            if (process.pid, blocks) in state.noted:
                continue
            state.noted.add((process.pid, blocks))
        who = f"browser process pid {process.pid} ({name}) {finding}"
        debug_logger.log_info(
            "browser_cmdline",
            "unreadable_browser",
            f"kept {profile.name}: {who}, so it is not ruled out as the holder"
            if blocks
            else f"{who}, so it no longer holds back {profile.name}",
        )
    return blocking


def named_processes() -> Iterator[tuple[psutil.Process, str]]:
    """Every live process with its name, skipping any psutil cannot read.

    THE one walk of the process table. ``psutil.process_iter(["name"])`` reads
    the name INSIDE the generator, so an exception from that read ends the
    generator and no ``try`` around the loop body can see it: on macOS
    ``name()`` falls back to ``cmdline()`` for a truncated name and psutil 7.2.2
    raised ``SystemError`` ("proc_cmdline returned a result with an exception
    set"), which failed the whole scan and, through ``profile_lock``, the spawn
    (T-11618). Here the generator reads no attributes; the name is read per
    process in a ``try`` that skips that one process and goes on. What can still
    end the walk is psutil's own bookkeeping, not a name: listing the pids, and
    ``Process(pid)`` reading the creation time (which absorbs only
    ``AccessDenied``, ``ZombieProcess`` and ``NoSuchProcess``).

    Still the cheap field only, one read per process: ``cmdline`` for the whole
    table is one PEB read per process on Windows, so a caller reads it lazily
    from the process this yields, for the few browser-named ones. ``psutil.Error``
    covers a process that vanished or is not ours, ``OSError`` a failed system
    call, ``SystemError`` the macOS binding's error with an exception set.

    A skip is never silent unless it is the ordinary kind (a process that
    vanished, or one that is not ours): any other is logged with the pid and the
    exception type, because a skipped process reads as "not running" and a
    holder dropping out of a scan must leave a trace.
    """
    for process in psutil.process_iter():
        try:
            name = process.name() or ""
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        except (psutil.Error, OSError, SystemError) as error:
            debug_logger.log_warning(
                "browser_cmdline",
                "named_processes",
                f"Skipping pid {process.pid}: its name could not be read "
                f"({type(error).__name__}: {error})",
            )
            continue
        yield process, name


def flag_value(cmdline: list[str], flag: str) -> str | None:
    """``--flag=value`` or ``--flag value``, whichever spelling is present."""
    for index, arg in enumerate(cmdline):
        if arg.startswith(f"{flag}="):
            return arg.split("=", 1)[1]
        if arg == flag and index + 1 < len(cmdline):
            return cmdline[index + 1]
    return None


def debug_port(pid: int, expect_dir: str | None = None) -> int | None:
    """``--remote-debugging-port`` off that pid's command line, or None.

    *expect_dir* JOINS the port to the profile (F-888 review M4). Conditions 3
    and 4 of the adoption rule are otherwise independent — one proves *a* Chrome
    holds the pid, the other produces *a* port, and nothing tied them together.
    That gap is reachable: ``_fallback_pid_identity_ok`` answers True when the
    record carries no ``create_time``, so on a machine with hundreds of orphan
    Chromes a RECYCLED pid landing on some other chrome.exe satisfies "alive +
    Chromium-family", and this function would then read a STRANGER's debugging
    port — which adoption would stamp our ownership over and a later
    ``close_instance`` would kill. Comparing the process's own
    ``--user-data-dir`` against the directory we recorded closes it: the same
    process must be on the same profile, or it is not our browser.
    """
    cmdline = arguments(pid)
    if not cmdline:
        return None
    if expect_dir is not None:
        on_disk = flag_value(cmdline, "--user-data-dir")
        if browser_pid_registry.normalize_path(
            on_disk
        ) != browser_pid_registry.normalize_path(expect_dir):
            return None
    return browser_pid_registry.valid_port(flag_value(cmdline, DEBUG_PORT_FLAG))


def browser_process(pids: Collection[int] | None, expect_dir: str) -> int | None:
    """Which of *pids* is the BROWSER process on *expect_dir* — not one of its
    children (F-888 review, measured after the fact).

    A profile is held by a whole process TREE, and until F-931 the witness that
    named a holder did not say which member it had named:
    ``profile_lock.profile_hold`` answered from ``process_cleanup``'s cmdline
    scan, which is a SET, so the pid it reported was whichever member iterated
    first. Measured on Chrome 153, one real spawn, eleven processes on one
    profile: the browser (no ``--type``), six renderers, two utilities, a
    gpu-process and a crashpad-handler. Only the browser and the renderers carry
    ``--remote-debugging-port`` at all, so in the run where the witness named a
    ``utility`` child the endpoint ladder found nothing and the adoption
    declined — silently, because "no port" and "nothing holds this directory"
    were the same answer. In the run where it happened to name the browser,
    everything worked. That was one bug with a coin flip in front of it.

    **Since F-931 ``profile_hold`` asks this module too**, so its pid is already
    the browser and the two witnesses cannot disagree. This function is not
    thereby redundant: it answers a DIFFERENT question — which member is the
    browser and whether there is EXACTLY ONE — and an ambiguous tree is no
    answer to adopt from while it is still plainly held.

    Adopting a child would be worse than declining even when its argv did carry
    the port: the pid is stamped onto ``Browser._process_pid``, so
    ``process_exit.browser_is_alive`` would discard the instance the
    moment that renderer recycled, and ``close_instance`` would kill a renderer
    and leave the browser running.

    ``--type`` is the whole rule and nothing else is consulted — not the parent
    pid (the browser's own parent is whatever launched it, which on Windows is a
    trampoline that has already exited) and not the port (a renderer has it too).

    Returns None when no member qualifies **and when more than one does**, which
    the caller reports rather than swallows. Chrome's process singleton normally
    guarantees exactly one browser per directory, but the states this whole
    feature operates in are precisely the ones where it does not hold: F-871's
    stale or absent ``SingletonLock``, and a hard-killed Chrome on Windows whose
    ``lockfile`` says nothing about a pid. Taking ``[0]`` of two roots would put
    the same set-ordering coin flip back — SILENTLY, which is the property this
    function exists to remove — so an ambiguous answer is no answer.
    """
    return browser_members(pids, expect_dir).sole


@dataclass(frozen=True)
class Members:
    """Which of a profile's live processes are BROWSERS, and whether every one
    of the others could be read (F-931).

    Two facts because a caller needs both, and collapsing them is the defect
    this exists to prevent: an empty ``browsers`` with an empty ``unreadable``
    is the ESTABLISHED statement "the browser has gone and only its children
    are left", while an empty one with pids in ``unreadable`` says only that we
    could not tell — ``reap_guard``'s distinction, at a different witness.

    ``unreadable`` carries the PIDS and not a bool (F-931 M1) because the
    caller has to be able to NAME one: ``profile_lock`` composes the sentence
    F-914's refusal quotes verbatim, and reporting ``min(pids)`` over the whole
    scan named whichever member sorted first — routinely one we had read
    perfectly well, which is the ``min(pids)`` defect F-931 removes from the
    browser branch, re-made in the branch beside it.
    """

    browsers: tuple[int, ...]
    unreadable: tuple[int, ...]

    @property
    def sole(self) -> int | None:
        """The ONE browser here, or None when none qualifies **and when more
        than one does** — :func:`browser_process`'s rule, which is argued there
        and spelled once."""
        return self.browsers[0] if len(self.browsers) == 1 else None


def browser_members(pids: Collection[int] | None, expect_dir: str) -> Members:
    """Which of *pids* are browser processes on *expect_dir*.

    The structural rule is :func:`browser_process`'s and is argued there; what
    this adds is the THIRD outcome that function has no way to report, because
    it answers one pid or None. ``profile_lock.profile_hold`` needs it: an
    argv it could not read is not evidence that a browser is absent, and a
    directory shown free on that evidence is two browsers on one profile.

    A pid missing from the process table contributes NOTHING and is not
    "unreadable" — the scan that produced *pids* and this read are two moments,
    and a process that exited between them is an established negative.
    """
    found: list[int] = []
    unreadable: list[int] = []
    for pid in pids or ():
        if not isinstance(pid, int):
            continue
        cmdline = arguments(pid)
        if not cmdline:
            # `arguments` collapses "gone" and "refused" into an empty list, so
            # the pid itself is what tells them apart.
            if pid_alive.alive(pid, unknown=True):
                unreadable.append(pid)
            continue
        if flag_value(cmdline, TYPE_FLAG) is not None:
            continue
        on_disk = flag_value(cmdline, "--user-data-dir")
        if browser_pid_registry.normalize_path(
            on_disk
        ) != browser_pid_registry.normalize_path(expect_dir):
            continue
        found.append(pid)
    return Members(tuple(found), tuple(unreadable))


def is_headless(pid: int) -> bool:
    """Whether the browser on *pid* was launched headless (F-888 review M2).

    Measured, not assumed: ``BrowserInstance.headless`` defaults to False and an
    adopted instance used to report that default about a browser this backend
    never launched, so a headless one was listed as headed. Chrome spells it
    ``--headless`` or ``--headless=new``; either is the answer.
    """
    return any(
        arg == "--headless" or arg.startswith("--headless=") for arg in arguments(pid)
    )


def dead_local_proxy(pid: int) -> str | None:
    """``host:port`` of a loopback proxy this browser was launched behind that
    nothing is listening on any more, or None (F-888 review M3).

    An authenticated ``proxy=`` spawn does not put the caller's proxy on Chrome's
    command line: it starts an ``AuthenticatedProxyForwarder`` INSIDE the backend
    and points Chrome at ``127.0.0.1:<forwarder port>``. That object dies with its
    backend while the launch arg lives on, so an adopted browser can come back
    with every navigation failing at a closed local port.

    The test is a CONNECT, not the mere presence of the flag: a caller may
    legitimately run their own local proxy that is still up, and warning about
    that would be a lie. Only loopback is examined — a remote proxy is not ours
    to judge and was never tied to the dead backend's lifetime.
    """
    value = flag_value(arguments(pid), "--proxy-server")
    if not value:
        return None
    endpoint_part = value.rsplit("/", 1)[-1]
    host, _, port_text = endpoint_part.rpartition(":")
    if host.lower() not in _LOOPBACK_HOSTS:
        return None
    port = browser_pid_registry.valid_port(port_text)
    if port is None:
        return None
    with socket.socket() as probe:
        probe.settimeout(_PROXY_PROBE_SECONDS)
        try:
            probe.connect((host, port))
        except OSError:
            return f"{host}:{port}"
    return None
