"""THE one home for "may the bearer token go to the listener on this port" (T-23694).

``backend_token`` makes the secret and the proof, and ``backend_token.prove`` is THE
one decision "this listener holds this user's proof secret" (uncached: the vault
routes, which carry a key or a password, ask it before every request). This module is
the layer above it for the bearer token, which a client sends many times a second: it
runs that proof, remembers which PROCESS the operating system says was listening on
the port when it passed, and gives the token to a request only while that same process
is still the one listening there.

The token grants full MCP and vault-route access to the live backend, and the clients
send it to a PORT read from a registry that can outlive its backend: a local process
that binds a dead recorded port would otherwise collect it from the first probe,
heartbeat, tool call or poll. So no first-party client attaches the token on its own
(:func:`token_headers`, :func:`bearer_auth`).

**What is kept, and when it stops being good.** A proof is of the LISTENER, and a pid
alone is not the listener (a backend that is shutting down closes its socket well
before its process ends, and the port can be bound by a stranger in that gap). So the
entry is ``(port) -> (pid, start time)`` of the process the OS named as the one
listening on that port, and it is used only when, AT THAT USE, the OS says that same
process (not a recycled pid) still has that port open for listening. Anything else (no
listener, another process, a pid that cannot be read, a psutil error) drops the entry,
and the next :func:`vouch` proves over HTTP again before any token is sent. It fails
closed everywhere: if the OS will not name the one process listening on the port, the
proof is made and the token is NOT sent.

**The race that is left, said plainly.** The check and the connection are two steps.
A stranger that takes the port between the OS check and the moment a NEW connection is
made can receive the request that carries the token. A connection that was already open
to the proven process cannot be taken over. Closing that gap needs the token to go with
the proof on one connection, which the backend's protocol does not offer, so it is
narrowed (one OS look-up per use, none cached) and not closed.

**Refusals.** A proof that does not verify, or a listener with no proof route (HTTP
404, a backend from before 2.1.71, or not ours; 2.1.40 to 2.1.70 answer their own 401),
is refused with ``backend_token.prove``'s sentence, which names the port and
``stealthy restart``. The token is never sent to it: an older backend either checks it
(and is refused anyway) or ignores it (so withholding costs nothing). The refusal is
remembered (:func:`refusal_for`) so the client that cannot go on, the stdio proxy, can
answer a call with the sentence instead of waiting.

A leaf over ``backend_token``; ``httpx``, ``anyio``, ``psutil`` and ``pid_alive`` are
imported inside the functions that use them, so the proxy's cold start pays for none of
them before it needs one.
"""

from __future__ import annotations

import logging
import threading
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import backend_token

if TYPE_CHECKING:
    from collections.abc import Generator

    import httpx

_logger = logging.getLogger("stealth.backend_token")


class UntrustedBackendError(Exception):
    """The listener on a recorded port could not be shown to be this user's backend, so
    the bearer token was not sent to it. The message is :func:`vouch`'s sentence; the
    CLI exits 3 on it."""


@dataclass(frozen=True)
class _Pin:
    """The process the OS named as the listener when it proved itself: the pair, never
    the pid (a number is recycled)."""

    pid: int
    started: float


#: ``(host, port)`` of a listener shown to be ours -> the process that was listening.
_vouched: dict[tuple[str, int], _Pin] = {}
#: ``(host, port)`` -> the sentence its last check ended on, while it keeps failing.
_refused: dict[tuple[str, int], str] = {}
_lock = threading.Lock()


def _origin(url: str) -> tuple[str, int] | None:
    parts = urllib.parse.urlsplit(url)
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    return (parts.hostname.lower(), port) if parts.hostname else None


def _listens(process: object, port: int) -> bool:
    """Whether the ``psutil.Process`` has ``port`` open for listening. A process the OS
    will not describe does not."""
    import psutil

    try:
        return any(
            c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
            for c in process.net_connections(kind="inet")  # type: ignore[attr-defined]
        )
    except (psutil.Error, OSError):
        return False


def _listener_of(port: int) -> _Pin | None:
    """The one process the OS says has ``port`` open for listening, or ``None`` when it
    names none, more than one, or cannot say. The machine's table first; when the OS
    will not show it to this account (macOS), the process the registry records for the
    port, but only if the OS confirms THAT process listens there."""
    import psutil

    from stealth_chrome_devtools_mcp.embedded import backend_registry, pid_alive

    pids: set[int] = set()
    try:
        pids = {
            c.pid
            for c in psutil.net_connections(kind="inet")
            if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
        }
    except (psutil.Error, OSError):
        entry = backend_registry.backend_on_port(
            backend_registry.read_record(backend_registry.SERVER_STATE_FILE), port
        )
        recorded = entry.get("pid") if entry else None
        process = pid_alive.identified(recorded, None)
        if process is not None and _listens(process, port):
            pids = {process.pid}
    pids.discard(0)
    if len(pids) != 1:
        return None
    pid = pids.pop()
    started = pid_alive.create_time(pid)
    return _Pin(pid, started) if started is not None else None


def vouched(url: str) -> bool:
    """Whether the listener at ``url`` was shown to be this user's backend AND the OS
    says the process that was listening then is still listening on that port now. Asked
    at every use: no network, one look at one process. A failure drops the entry, so
    whatever answers next proves itself anew."""
    from stealth_chrome_devtools_mcp.embedded import pid_alive

    key = _origin(url)
    pin = _vouched.get(key) if key is not None else None
    if pin is None or key is None:
        return False
    process = pid_alive.identified(pin.pid, pin.started)
    if process is not None and _listens(process, key[1]):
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
    """The sentence the last :func:`vouch` of ``url`` was refused with, or ``None``."""
    key = _origin(url)
    return _refused.get(key) if key is not None else None


def token_headers(url: str) -> dict[str, str]:
    """``backend_token.auth_headers()`` for a request to ``url``, and ``{}`` for a
    listener that is not :func:`vouched`: the one place a first-party client takes the
    token from for a recorded port, so a stranger there gets none."""
    return backend_token.auth_headers() if vouched(url) else {}


def _refuse(key: tuple[str, int], sentence: str) -> str:
    with _lock:
        said = _refused.get(key) == sentence
        _refused[key] = sentence
    if not said:
        _logger.warning("%s", sentence)
    return sentence


def vouch(
    client: httpx.Client,
    base_url: str,
    who: str | None = None,
    *,
    seconds: float = backend_token.PROOF_SECONDS,
) -> str | None:
    """``None`` when the bearer token may be sent to the listener at ``base_url``, else
    the sentence saying why not (and that nothing was sent). The proof is
    ``backend_token.prove``'s, bounded to ``seconds`` in all; what is added here is that
    the OS names the one process listening on the port before and after it, and that
    process is what the answer is kept for (:func:`vouched`).

    ``httpx.HTTPError`` from a connection that cannot be made or a proof that does not
    finish in time is the caller's: a dead or stalled listener is not a stranger."""
    if vouched(base_url):
        return None
    key = _origin(base_url)
    if key is None:
        return (
            f"{who or 'the listener'} has no address to prove ({base_url!r}); "
            "nothing was sent to it"
        )
    who = who or f"the listener on port {key[1]}"
    before = _listener_of(key[1])
    if sentence := backend_token.prove(client, base_url, who, seconds=seconds):
        return _refuse(key, sentence)
    after = _listener_of(key[1])
    if before is None or after != before:
        return _refuse(
            key,
            f"{who} could not be shown to be this user's backend (the operating "
            f"system did not name one process that has port {key[1]} open for "
            "listening, before and after the proof; `stealthy restart` starts a "
            "backend whose process it can name); nothing was sent to it",
        )
    with _lock:
        _vouched[key] = before
        _refused.pop(key, None)
    return None


def vouch_url(
    url: str, who: str | None = None, seconds: float = backend_token.PROOF_SECONDS
) -> str | None:
    """:func:`vouch` over its own short-lived client (no proxy from the environment:
    the request names a loopback port and nothing may route it elsewhere)."""
    import httpx

    with httpx.Client(trust_env=False, timeout=seconds) as client:
        return vouch(client, url, who, seconds=seconds)


async def avouch(
    url: str,
    who: str | None = None,
    budget_seconds: float = backend_token.PROOF_SECONDS,
) -> str | None:
    """:func:`vouch_url` off the event loop, for the async clients."""
    import anyio

    return await anyio.to_thread.run_sync(vouch_url, url, who, budget_seconds)


def bearer_auth() -> httpx.Auth:
    """An ``httpx`` auth that adds the token to a request only when its listener is
    :func:`vouched` at that moment, for the clients that are built before the URL they
    will be used on is known."""
    import httpx

    class _VouchedBearer(httpx.Auth):
        def auth_flow(
            self, request: httpx.Request
        ) -> Generator[httpx.Request, httpx.Response, None]:
            request.headers.update(token_headers(str(request.url)))
            yield request

    return _VouchedBearer()
