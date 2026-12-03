"""THE one home for "may the bearer token go to the listener on this port" (T-23694).

``backend_token`` makes the secret and the proof; this module decides, once per
listener, whether the secret goes to it. The token grants full MCP and vault-route
access to the live backend, and the clients send it to a PORT read from a registry that
can outlive its backend: a local process that binds a dead recorded port would otherwise
collect it from the first liveness probe, heartbeat, tool call or poll. So no
first-party client attaches the token on its own (:func:`token_headers`); a listener is
shown to be this user's backend first (:func:`vouch`, which runs
``backend_token``'s listener proof) and is remembered for as long as the process that
proved itself lives, so a heartbeat and a hundred calls ask once.

**Three outcomes, by what the listener answers to the proof request**

* a proof that verifies: the token goes to it;
* a proof that does not (wrong, malformed, encoded, oversized) or any status but 404:
  refused, with ``backend_token``'s own sentence, which names ``stealthy restart``;
* 404, a backend of an older RELEASE that never had a proof route: the token goes only
  when the operating system says the pid the registry records for that port is alive,
  runs this package and has the port open for listening (:func:`_legacy_unowned`, which
  asks that one pid and scans nothing), and ONE warning says the backend predates the
  proof. Otherwise refused, with a sentence naming the port, the pid and the cure.

A refusal is remembered (:func:`refusal_for`) so the client that cannot go on, the
stdio proxy, can answer a call with the sentence instead of waiting.

A leaf over ``backend_token`` and ``backend_registry``; ``httpx``, ``anyio``, ``psutil``
and ``pid_alive`` are imported inside the functions that use them, so the proxy's cold
start pays for none of them before it needs one.
"""

from __future__ import annotations

import logging
import threading
import time
import urllib.parse
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import backend_registry, backend_token

if TYPE_CHECKING:
    from collections.abc import Generator

    import httpx

_logger = logging.getLogger("stealth.backend_token")


class UntrustedBackendError(Exception):
    """The listener on a recorded port could not be shown to be this user's backend, so
    the bearer token was not sent to it. The message is :func:`vouch`'s sentence; the
    CLI exits 3 on it."""


#: ``(host, port)`` of a listener shown to be ours -> ``(pid, expires)``. One entry is
#: one proof, good for as long as ``pid``, the process recorded for that port when it
#: was shown, is alive. A proof with no live recorded process to end it (a listener the
#: registry does not name, or names a dead pid for) lasts :data:`UNPINNED_SECONDS`
#: instead: ``expires`` is then the time it ends, and ``pid`` is ``None``.
_vouched: dict[tuple[str, int], tuple[int | None, float | None]] = {}
UNPINNED_SECONDS = 60.0
#: The clock an unpinned proof is measured on (a seam: the suite sets it).
_clock = time.monotonic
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


def recorded_pid(port: int) -> int | None:
    """The pid the backend registry records for ``port``, or ``None``."""
    entry = backend_registry.backend_on_port(
        backend_registry.read_record(backend_registry.SERVER_STATE_FILE), port
    )
    pid = entry.get("pid") if entry else None
    return pid if isinstance(pid, int) and not isinstance(pid, bool) else None


def is_our_backend(pid: object) -> bool:
    """True only if ``pid`` is a process running OUR HTTP backend: the module name
    **plus** ``--transport`` in its command line, which excludes the stdio proxy (same
    module, no ``--transport``), unrelated processes and recycled pids."""
    import psutil

    if not isinstance(pid, int):
        return False
    try:
        joined = " ".join(psutil.Process(pid).cmdline())
    except (psutil.Error, OSError):
        return False
    return "stealth_chrome_devtools_mcp" in joined and "--transport" in joined


def _legacy_unowned(port: int, pid: int | None) -> str | None:
    """Why a listener with NO proof route cannot be taken for the backend recorded on
    its port, or ``None`` when the operating system says it is that backend: the
    recorded pid is alive, runs this package and has ``port`` open for listening. Asked
    of that one pid only (no scan of the machine); anything the OS will not say is a
    refusal, and the sentence names the port, the pid and the cure."""
    import psutil

    head = (
        "it has no proof route (HTTP 404, as a backend of an older release), and "
        "the operating system could not confirm that the process recorded for "
        f"port {port}"
    )
    if pid is None:
        reason = "exists: none is recorded"
    else:
        head += f" (pid {pid})"
        try:
            listening = any(
                c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
                for c in psutil.Process(pid).net_connections(kind="inet")
            )
            ours = is_our_backend(pid)
        except psutil.NoSuchProcess:
            reason = "is running"
        except (psutil.Error, OSError) as exc:
            reason = f"can be inspected by this account ({type(exc).__name__})"
        else:
            if listening and ours:
                return None
            reason = "listens on it" if not listening else "runs this package"
    return f"{head} {reason}; `stealthy restart` replaces it"


def vouched(url: str) -> bool:
    """Whether the listener at ``url`` was shown to be this user's backend and the
    process recorded when it was shown is still there (or, with none to watch, the
    proof is under a minute old). No network: a dead process drops the entry, so
    whatever binds that port next proves itself anew."""
    from stealth_chrome_devtools_mcp.embedded import pid_alive

    key = _origin(url)
    held = _vouched.get(key) if key is not None else None
    if held is None:
        return False
    pid, expires = held
    if (expires is not None and _clock() > expires) or (
        pid is not None and not pid_alive.alive(pid, unknown=True)
    ):
        forget(url)
        return False
    return True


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
    listener that has not been through :func:`vouch`: the one place a first-party
    client takes the token from for a recorded port, so a stranger there gets none."""
    return backend_token.auth_headers() if vouched(url) else {}


def vouch(client: httpx.Client, base_url: str, who: str = "the listener") -> str | None:
    """``None`` when the bearer token may be sent to the listener at ``base_url``, else
    the sentence saying why not (and that nothing was sent). The three outcomes are the
    module's; a verdict is kept per listener (see :func:`vouched`).

    ``httpx.HTTPError`` from a connection that cannot be made is the caller's."""
    if vouched(base_url):
        return None
    key = _origin(base_url)
    if key is None:
        return f"{who} has no address to prove ({base_url!r}); nothing was sent to it"
    pid = recorded_pid(key[1])
    legacy: list[bool] = []

    def no_route() -> str | None:
        why = _legacy_unowned(key[1], pid)
        legacy.append(why is None)
        return why

    why = backend_token.unproven(client, base_url, no_route=no_route)
    if why is not None:
        sentence = (
            f"{who} could not be shown to be this user's backend ({why}); "
            "nothing was sent to it"
        )
        with _lock:
            said = _refused.get(key) == sentence
            _refused[key] = sentence
        if not said:
            _logger.warning("%s", sentence)
        return sentence
    from stealth_chrome_devtools_mcp.embedded import pid_alive

    pinned = pid is not None and pid_alive.alive(pid, unknown=True)
    with _lock:
        _vouched[key] = (pid, None) if pinned else (None, _clock() + UNPINNED_SECONDS)
        _refused.pop(key, None)
    if any(legacy):
        _logger.warning(
            "the backend on port %d (pid %s) predates the backend proof, so it is "
            "trusted on the operating system's word that it owns the port; "
            "`stealthy restart` replaces it with one that proves itself",
            key[1],
            pid,
        )
    return None


def vouch_url(url: str, who: str = "the listener", timeout: float = 5.0) -> str | None:
    """:func:`vouch` over its own short-lived client (no proxy from the environment:
    the request names a loopback port and nothing may route it elsewhere)."""
    import httpx

    with httpx.Client(trust_env=False, timeout=timeout) as client:
        return vouch(client, url, who)


async def avouch(
    url: str, who: str = "the listener", budget_seconds: float = 5.0
) -> str | None:
    """:func:`vouch_url` off the event loop, for the async clients."""
    import anyio

    return await anyio.to_thread.run_sync(vouch_url, url, who, budget_seconds)


def bearer_auth() -> httpx.Auth:
    """An ``httpx`` auth that adds the token to a request only when its listener has
    been through :func:`vouch` (:func:`token_headers`), for the clients that are built
    before the URL they will be used on is known."""
    import httpx

    class _VouchedBearer(httpx.Auth):
        def auth_flow(
            self, request: httpx.Request
        ) -> Generator[httpx.Request, httpx.Response, None]:
            request.headers.update(token_headers(str(request.url)))
            yield request

    return _VouchedBearer()
