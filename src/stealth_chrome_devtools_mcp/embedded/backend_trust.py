"""THE one home for "may the bearer token go to the listener on this port" (T-23694).

``backend_token`` makes the secret and the proof, and ``backend_token.prove`` is THE
one decision "this listener holds this user's proof secret" (uncached: the vault
routes, which carry a key or a password, ask it before every request). This module is
the layer above it for the bearer token, which a client sends many times a second: it
runs that proof, remembers which PROCESS the listener was, and gives the token to a
request only while that same process still has the port open for listening.

The token grants full MCP and vault-route access to the live backend, and the clients
send it to a PORT read from a registry that can outlive its backend: a local process
that binds a dead recorded port would otherwise collect it from the first probe,
heartbeat, tool call or poll. So no first-party client attaches the token on its own
(:func:`token_headers`, :func:`bearer_auth`).

**Which process, and who says so.** A backend from 2.1.72 puts its own pid in the
proof, signed under the same secret and bound to the port and the nonce
(``backend_token.PID_HEADER``): the pid is the backend's word, not the registry's. The
client then asks that process, not the machine, "do you have this port open for
listening, on the address I dial" (``psutil.Process.net_connections``, which an account
may ask of its own processes on Linux, macOS and Windows), and keeps ``(pid, start
time)``. A backend from before 2.1.72 says no pid; then the machine's table
(``psutil.net_connections``: Linux names the account's own processes, Windows names
all, macOS raises ``AccessDenied`` for an account that is not root) must show exactly
one named process listening on the dialled address, before and after the proof.

**Where the OS cannot answer: prove again, every use, send nothing otherwise.** A proof
from an old backend on a machine whose table cannot be read (macOS), or a process the
OS will not describe, leaves nothing to remember. :func:`vouch` then hands the caller
that made the proof a :class:`Ticket`, good for ONE request (and a same-origin redirect
of it), and nothing is stored anywhere: a ticket that is dropped (a cancellation, a
failure before the request) takes its grant with it, and it cannot be spent by another
caller or on another listener. That is a loopback round trip per request instead of a
look at one process. The token is never sent on the strength of an earlier proof, and a
listener that cannot prove itself is never refused for the OS's silence.

**What counts as a listener.** Only a socket that can receive a connection to the
dialled address: the same IP, or the wildcard (``0.0.0.0``, ``::``). Something bound
to ``[::1]`` or another address beside the backend on ``127.0.0.1`` cannot receive what
we send and never refuses a healthy backend. A listener on a dialled address that the
OS will not name (Linux, another account's socket) is not attributable and is refused.

**When what is kept stops being good.** At every use, the pinned process is asked
whether it still has that port open for listening (a backend closes its socket well
before its process ends, so "the pid is alive" is not the question, and a recycled pid
is not the process). That is the whole check: it looks at ONE process and does not look
for other listeners on the port at use time (the table is read when the proof is made,
and a process that stopped listening is what drops the entry). Anything else (not
listening, another process, a process that cannot be read) drops the entry, and the
next :func:`vouch` proves over HTTP again before any token is sent. It fails closed
everywhere. No time-based cache sits in front of that check.

**Nobody listening is not a refusal.** When the table is readable and shows nobody on
the dialled address, or (where it cannot be read, macOS) a connection to it is refused,
that is a connection that cannot be made (``httpx.ConnectError``): a cold start polls a
port nothing has bound yet, in a state directory whose ``backend.proof`` the backend
has not written yet, and ``backend_token.prove`` answers "no secret" BEFORE any
network. Read as a refusal, that ended the readiness wait at once (the CI red on the
first version of this change). The wait (``backend_probe.await_ready``) also gives a
refusal a grace period, so a listener whose registry record or replacement is still
settling is not given up on; a listener that keeps refusing is, after it.

**The race that is left, said plainly.** The check and the connection are two steps.
A stranger that takes the port between the check and the moment a NEW connection is
made can receive the request that carries the token. A connection that was already
open to the proven process cannot be taken over. Closing that gap needs the token to
go with the proof on one connection, which the backend's protocol does not offer, so
it is narrowed (one look at one process per use, no time-based cache) and not closed.

**Refusals.** A proof that does not verify, or a listener with no proof route (HTTP
404, a backend from before 2.1.71, or not ours; 2.1.40 to 2.1.70 answer their own 401),
is refused with ``backend_token.prove``'s sentence, which names the port and
``stealthy restart``. The token is never sent to it: an older backend either checks it
(and is refused anyway) or ignores it (so withholding costs nothing). A listener that
answers the proof too slowly is refused with a sentence that says so. The refusal is
remembered (:func:`refusal_for`) so the client that cannot go on, the stdio proxy, can
answer a call with the sentence instead of waiting. A listener that is only LATE is not
slow (T-26254): a proof whose budget the caller's own deadline cut below
``backend_token.PROOF_SECONDS`` that times out is seen (:func:`seen_for`) and is no
refusal, so a backend that bound in the last seconds of a wait is not answered to
the client's queued calls as one to restart; they wait for the next wait, which gives
its proof the whole budget when that wait's deadline is at least
``PROOF_SECONDS`` (the production waits are: 45 s for a heal, 120 s for startup and
the CLI).

**Whose listener it is, and what is no evidence of it (T-24097).** A refusal says the
token was not sent; whether the listener is ANOTHER PROGRAM is a narrower question, and
:func:`is_stranger` answers it: only when the listener ANSWERED the proof with something
that is not this user's proof (``backend_token.Unproven.answered``: a body that is not
the proof, an encoded or oversized one, bytes that are not HTTP). A proof that times
out, a connection that is refused, reset or closed (all raised; a reset or a close
leaves its sentence in :func:`seen_for`, and :func:`refusal_for` stays as it was), a
listener with no proof route (a backend from before it, or another program), and a
listener that did prove itself but whose process the OS could not show are NOT
evidence, and a slow backend of ours is never read as a stranger.
``backend_probe`` turns the evidence into the ``stranger`` verdict, and nothing here or
there ever terminates anything.

A leaf over ``backend_token``; ``httpx``, ``anyio``, ``psutil`` and ``pid_alive`` are
imported inside the functions that use them, so the proxy's cold start pays for none of
them before it needs one.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import backend_token

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator

    import httpx

_logger = logging.getLogger("stealth.backend_token")


class UntrustedBackendError(Exception):
    """The listener on a recorded port could not be shown to be this user's backend, so
    the bearer token was not sent to it. The message is :func:`vouch`'s sentence; the
    CLI exits 3 on it."""


@dataclass(frozen=True)
class _Pin:
    """The process that was the listener when it proved itself: the pair, never the pid
    (a number is recycled)."""

    pid: int
    started: float


class Ticket:
    """What :func:`vouch` hands the caller that proved a listener, to build the token
    headers of its own request with (:func:`token_headers`, :meth:`headers`).

    A ticket is for ONE listener, the ``(host, port)`` it was made for, and it says so
    itself: :meth:`headers` gives the token only to a request for that same listener
    (T-24164). The hosts are compared as :func:`_origin` writes them: the name lower-
    cased and the port, with the scheme's default when none is given, and nothing else.
    ``127.0.0.1``, ``localhost`` and ``[::1]`` are three different listeners to this
    comparison, because a name can resolve to several addresses and the proof and the
    process that was named were for the one that was dialled; a request that spells the
    listener another way proves it again.

    For a listener whose process is remembered it is only the way to ask
    :func:`token_headers` (the process is looked at again at each use). For one the OS
    cannot name it is the proof itself, single-use: the first :meth:`headers` for its
    listener carries the token, every later one is empty, and it is held by nobody but
    the caller that made the proof, so it cannot outlive that caller or go to another
    listener. A proof covers one request and any same-origin redirect of it (an
    ``httpx`` client with ``follow_redirects`` re-sends the header it was given to the
    same host and port without asking again, and never to another origin); the next
    request of its own to the same listener (a probe's cleanup ``DELETE``, say) is
    proved again."""

    __slots__ = ("_once", "_origin", "_spent")

    def __init__(self, url: str, *, once: bool) -> None:
        self._origin = _origin(url)
        self._once = once
        self._spent = False

    def headers(self, url: str) -> dict[str, str]:
        """The token for a request to ``url``, or nothing: another listener, a URL with
        no address, a ticket made for none, and a single-use ticket already spent."""
        if self._origin is None or _origin(url) != self._origin:
            return {}
        if not self._once:
            return token_headers(url)
        with _lock:
            spent, self._spent = self._spent, True
        return {} if spent else backend_token.auth_headers()


#: ``(host, port)`` of a listener shown to be ours -> the process that was listening.
_vouched: dict[tuple[str, int], _Pin] = {}
#: ``(host, port)`` -> the sentence its last check ended on, while it keeps failing.
_refused: dict[tuple[str, int], str] = {}
#: ``(host, port)`` -> the sentence for a connection the listener took and dropped
#: without answering, or (T-26254) for a proof that a budget its caller's deadline cut
#: short could not finish in, while that is the last thing seen there. NOT a refusal: it
#: is no evidence about whose listener it is (our own backend, dying or restarting, ends
#: the proof the same way; one that bound late has not had the time), so
#: :func:`refusal_for` never gives it; :func:`seen_for` does.
#: In short: what was seen without a verdict (a reset, or a proof cut short by its
#: caller's deadline), not only resets.
_dropped: dict[tuple[str, int], str] = {}
_lock = threading.Lock()


def _origin(url: str) -> tuple[str, int] | None:
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    return (parts.hostname.lower(), port) if parts.hostname else None


def _normal(ip: str) -> str:
    """``ip`` as the address a v4 client would be talking to (``::ffff:1.2.3.4`` is
    ``1.2.3.4``), or as given when it is not an address."""
    try:
        parsed = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return ip
    mapped = getattr(parsed, "ipv4_mapped", None)
    return str(mapped or parsed)


def _dialled(host: str, port: int) -> frozenset[str] | None:
    """The addresses a connection to ``host`` goes to, or ``None`` when they cannot be
    said (then every listener on the port counts: fail closed)."""
    try:
        return frozenset({_normal(str(ipaddress.ip_address(host)))})
    except ValueError:
        pass
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return None
    return frozenset(_normal(str(entry[4][0])) for entry in found) or None


def _covers(ip: str, dialled: frozenset[str] | None) -> bool:
    """Whether a socket listening on ``ip`` can receive a connection to the dialled
    addresses: it is one of them, or the wildcard (which a dual-stack ``::`` is for
    ``127.0.0.1`` too, so it counts for either family)."""
    if dialled is None:
        return True
    return _normal(ip) in dialled or _normal(ip) in ("0.0.0.0", "::")  # noqa: S104  PERMANENT(the wildcards are what is being matched, not bound)


def _listens(process: object, host: str, port: int) -> bool | None:
    """Whether the ``psutil.Process`` has ``port`` open for listening on an address
    that ``host`` reaches: ``True``/``False``, or ``None`` when the OS will not say
    (``AccessDenied``, a failed call), which is not a ``False`` and not a ``True``."""
    import psutil

    dialled = _dialled(host, port)
    try:
        rows = process.net_connections(kind="tcp")  # type: ignore[attr-defined]
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return False
    except (psutil.Error, OSError):
        return None
    return any(
        c.status == psutil.CONN_LISTEN
        and c.laddr
        and c.laddr.port == port
        and _covers(c.laddr.ip, dialled)
        for c in rows
    )


def _listener_pids(host: str, port: int) -> set[int | None] | None:
    """Who the machine's table says has ``port`` open for listening on an address that
    ``host`` reaches: the set of their pids, ``None`` standing for a listener the OS
    will not name (Linux, another account's socket); EMPTY when the table is shown and
    nobody listens there; and ``None`` (not a set) when the table cannot be read at
    all (macOS, for an account that is not root)."""
    import psutil

    dialled = _dialled(host, port)
    try:
        return {
            c.pid
            for c in psutil.net_connections(kind="tcp")
            if c.status == psutil.CONN_LISTEN
            and c.laddr
            and c.laddr.port == port
            and _covers(c.laddr.ip, dialled)
        }
    except (psutil.Error, OSError):
        return None


def _started(pid: int) -> float | None:
    from stealth_chrome_devtools_mcp.embedded import pid_alive

    return pid_alive.create_time(pid)


def vouched(url: str) -> bool:
    """Whether the listener at ``url`` was shown to be this user's backend AND the OS
    says the process that was listening then still has that port open for listening
    now. Asked at every use: no network, one look at one process. A failure drops the
    entry, so whatever answers next proves itself anew."""
    from stealth_chrome_devtools_mcp.embedded import pid_alive

    key = _origin(url)
    pin = _vouched.get(key) if key is not None else None
    if pin is None or key is None:
        return False
    process = pid_alive.identified(pin.pid, pin.started)
    if process is not None and _listens(process, key[0], key[1]) is True:
        return True
    forget(url)
    return False


def forget(url: str) -> None:
    """Drop what is known of the listener at ``url``; the next call proves it again."""
    key = _origin(url)
    if key is not None:
        with _lock:
            _vouched.pop(key, None)


def refusal_for(url: str) -> str | None:
    """The sentence the last :func:`vouch` of ``url`` was refused with, or ``None``. A
    connection the listener dropped without answering is not a refusal and is not here
    (:func:`seen_for`): the stdio proxy answers queued calls with this sentence, and a
    backend of ours that is dying or restarting ends the proof that way too."""
    key = _origin(url)
    return _refused.get(key) if key is not None else None


def seen_for(url: str) -> str | None:
    """What the last :func:`vouch` of ``url`` saw, for a wait that is ending and names
    it: the dropped connection or the proof a cut-short budget could not finish if
    that is the latest, else :func:`refusal_for`'s."""
    key = _origin(url)
    if key is None:
        return None
    return _dropped.get(key) or _refused.get(key)


def is_stranger(proved: Ticket | str | None) -> bool:
    """Whether what :func:`vouch` returned says the listener is NOT this user's backend
    (T-24097): it was refused AND it answered the proof request with something that is
    not a proof (``backend_token.Unproven.answered``). THE one place that reads it.

    A refusal that is not that is no such evidence and stays what it was: the proof
    could not be asked (this shell has no secret), the listener has no proof route (a
    backend from before the proof, or another program), the OS could not show the one
    process that listens (the listener DID prove itself), or the answer was too slow or
    never came (those raise, and are no verdict about whose listener it is)."""
    return isinstance(proved, backend_token.Unproven) and proved.answered


def token_headers(url: str, proved: Ticket | str | None = None) -> dict[str, str]:
    """``backend_token.auth_headers()`` for a request to ``url``, and ``{}`` for a
    listener that is not :func:`vouched` and has no :class:`Ticket` of its own: the one
    place a first-party client takes the token from for a recorded port, so a stranger
    there gets none. ``proved`` is what :func:`vouch` returned to this caller (a
    sentence, or nothing, is no ticket); a ticket made for another listener than
    ``url`` is none either (T-24164: that no caller passes one is not the guarantee)."""
    if isinstance(proved, Ticket):
        return proved.headers(url)
    return backend_token.auth_headers() if vouched(url) else {}


def _refuse(key: tuple[str, int], sentence: str) -> str:
    with _lock:
        said = _refused.get(key) == sentence
        _refused[key] = sentence
        _dropped.pop(key, None)  # what is seen now is this, not an older drop
    if not said:
        _logger.warning("%s", sentence)
    return sentence


def _drop(key: tuple[str, int], sentence: str) -> None:
    """Remember what was seen at a listener that is no verdict about it (a connection
    dropped without an answer, a proof a cut-short budget could not finish) for
    :func:`seen_for` only; a refusal an earlier check left stays exactly as it was
    (:func:`refusal_for`)."""
    with _lock:
        said = _dropped.get(key) == sentence
        _dropped[key] = sentence
    if not said:
        _logger.warning("%s", sentence)


def _identify(
    host: str,
    port: int,
    said: int | None,
    before: set[int | None] | None,
    who: str,
) -> tuple[_Pin | None, str | None]:
    """``(pin, None)`` for a process to remember, ``(None, None)`` when the OS cannot
    name one (the proof then holds for this use only), or ``(None, sentence)`` for a
    listener that is not shown to be the proven one."""
    after = _listener_pids(host, port)
    if said is not None:
        named, why = _named_by_proof(host, port, said, after)
    else:
        named, why = _named_by_table(before, after)
    if why:
        return None, _not_shown(who, port, why)
    started = _started(named) if named else None
    if not named or started is None:
        return None, None
    return _Pin(named, started), None


def _named_by_proof(
    host: str, port: int, said: int, after: set[int | None] | None
) -> tuple[int | None, str | None]:
    """``(pid, None)`` for the pid the backend signed when that process listens on the
    dialled address and no other does; ``(None, None)`` when the OS will not say."""
    from stealth_chrome_devtools_mcp.embedded import pid_alive

    process = pid_alive.identified(said, None)
    listens = _listens(process, host, port) if process is not None else False
    if listens is False:
        return None, "the process that proved itself does not listen there"
    if after is not None and after != {said}:
        return None, "another process, or one the OS will not name, also listens there"
    return (said if listens else None), None


def _named_by_table(
    before: set[int | None] | None, after: set[int | None] | None
) -> tuple[int | None, str | None]:
    """The one process the machine's table names before and after the proof, for a
    backend that gave no pid; ``(None, None)`` when the table cannot be read."""
    if before is None or after is None:
        return None, None
    if before != after or len(after) != 1 or None in after:
        return None, (
            "the operating system did not name one process that has the port open "
            "for listening, before and after the proof"
        )
    (named,) = after
    return named, None


def _not_shown(who: str, port: int, why: str) -> str:
    return (
        f"{who} could not be shown to be this user's backend ({why}; port {port}; "
        "`stealthy restart` starts a backend that can be named); nothing was sent to it"
    )


def vouch(
    client: httpx.Client,
    base_url: str,
    who: str | None = None,
    *,
    seconds: float = backend_token.PROOF_SECONDS,
    cut_short: bool = False,
) -> Ticket | str:
    """A :class:`Ticket` when the bearer token may be sent to the listener at
    ``base_url``, else the sentence saying why not (and that nothing was sent). The
    proof is ``backend_token.prove``'s, bounded to ``seconds`` in all; what is added
    here is the process the answer is kept for (:func:`vouched`), or, where the OS
    cannot name one, a ticket that is the proof, good for one request and its
    same-origin redirects.

    ``httpx.HTTPError`` from a connection that cannot be made (nobody is listening
    there either), a proof that does not finish in time or a connection dropped without
    an answer is the caller's: a dead, stalled or dying listener is not a stranger (a
    stalled one leaves a sentence for :func:`refusal_for`, a dropped one for
    :func:`seen_for`, which say what was seen). ``cut_short`` says ``seconds`` is less
    than the proof is entitled to because the caller's deadline is near: a timeout of it
    is no verdict about the listener, so it is only seen (:func:`seen_for`, never
    :func:`refusal_for`), and it does not replace a drop or a refusal already seen
    there."""
    if vouched(base_url):
        return Ticket(base_url, once=False)
    key = _origin(base_url)
    if key is None:
        return (
            f"{who or 'the listener'} has no address to prove ({base_url!r}); "
            "nothing was sent to it"
        )
    host, port = key
    who = who or f"the listener on port {port}"
    before = _require_a_listener(host, port, seconds, key)
    try:
        sentence, said = backend_token.prove_pid(client, base_url, who, seconds=seconds)
    except Exception as exc:
        import httpx

        if isinstance(exc, httpx.TimeoutException):
            if cut_short:
                with _lock:
                    seen = key in _dropped or key in _refused
                if not seen:
                    # T-26254: a listener that bound in the last seconds of the wait
                    # never had a whole proof budget, so it is LATE, not slow: seen, and
                    # not a refusal, or the proxy answers its client's queued calls (and
                    # the CLI raises) "answered too slowly ... `stealthy restart`".
                    _drop(
                        key,
                        f"{who} did not finish proving itself in the {seconds:g} s "
                        "its caller's deadline left for it (less than the "
                        f"{backend_token.PROOF_SECONDS:g} s a proof is given), so it "
                        "may only have started listening late; nothing was sent to it "
                        "and nothing here shows it slow or another program's",
                    )
                # T-26229: whatever was seen there already (a drop, a refusal) is better
                # evidence than a budget the deadline cut short, and is left as it was.
                raise
            _refuse(
                key,
                f"{who} answered too slowly to prove itself (the proof did not finish "
                f"in {seconds:g} s); `stealthy restart` starts a backend that answers; "
                "nothing was sent to it",
            )
        elif isinstance(
            exc, (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError)
        ):
            _drop(
                key,
                _not_shown(
                    who,
                    port,
                    "it took the proof request and dropped the connection without "
                    "answering it",
                ),
            )
        raise
    if sentence:
        return _refuse(key, sentence)
    pin, refusal = _identify(host, port, said, before, who)
    if refusal:
        return _refuse(key, refusal)
    with _lock:
        if pin is not None:
            _vouched[key] = pin
        _refused.pop(key, None)
        _dropped.pop(key, None)
    return Ticket(base_url, once=pin is None)


def _require_a_listener(
    host: str, port: int, seconds: float, key: tuple[str, int]
) -> set[int | None] | None:
    """The table of who listens (:func:`_listener_pids`), after ``httpx.ConnectError``
    when nobody does: there is nothing to prove or refuse, and a cold start is waiting
    for one (the proof's own "no secret" answer comes before the network and would make
    it a refusal). Where the table cannot be read (macOS) a refused connection says the
    same, and a connection that is neither made nor refused is left to the proof."""
    table = _listener_pids(host, port)
    nobody = table == set()
    if table is None:
        try:
            socket.create_connection((host, port), timeout=min(seconds, 3.0)).close()
        except TimeoutError:
            pass
        except OSError:
            nobody = True
    if nobody:
        import httpx

        with _lock:
            # whatever refused or dropped before is not what is there now
            _refused.pop(key, None)
            _dropped.pop(key, None)
        raise httpx.ConnectError(f"nothing is listening on port {port}")
    return table


def vouch_url(
    url: str,
    who: str | None = None,
    seconds: float = backend_token.PROOF_SECONDS,
    cut_short: bool = False,
) -> Ticket | str:
    """:func:`vouch` over its own short-lived client (no proxy from the environment:
    the request names a loopback port and nothing may route it elsewhere)."""
    import httpx

    with httpx.Client(trust_env=False, timeout=seconds) as client:
        return vouch(client, url, who, seconds=seconds, cut_short=cut_short)


async def avouch(
    url: str,
    who: str | None = None,
    budget_seconds: float = backend_token.PROOF_SECONDS,
    cut_short: bool = False,
) -> Ticket | str:
    """:func:`vouch_url` off the event loop, for the async clients."""
    import anyio

    return await anyio.to_thread.run_sync(
        vouch_url, url, who, budget_seconds, cut_short
    )


def bearer_auth() -> httpx.Auth:
    """An ``httpx`` auth that adds the token to a request only when its listener is
    :func:`vouched` at that moment (looked at off the event loop for an async client),
    for the clients that are built before the URL they will be used on is known. Where
    the OS cannot name the listener it proves it for each request and uses the
    :class:`Ticket` that proof gave right there, which nothing else can reach."""
    import httpx

    class _VouchedBearer(httpx.Auth):
        def auth_flow(
            self, request: httpx.Request
        ) -> Generator[httpx.Request, httpx.Response, None]:
            url = str(request.url)
            headers = token_headers(url)
            if not headers:
                headers = token_headers(url, vouch_url(url))
            request.headers.update(headers)
            yield request

        async def async_auth_flow(
            self, request: httpx.Request
        ) -> AsyncGenerator[httpx.Request, httpx.Response]:
            import anyio

            url = str(request.url)
            headers = await anyio.to_thread.run_sync(token_headers, url)
            if not headers:
                proved = await avouch(url)
                headers = await anyio.to_thread.run_sync(token_headers, url, proved)
            request.headers.update(headers)
            yield request

    return _VouchedBearer()
