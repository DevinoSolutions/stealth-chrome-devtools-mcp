"""THE one home for "ask the backend's MCP endpoint whether it is genuinely
ready", in both the shapes this tree needs.

Extracted from ``singleton`` by the F-889 review, which needed room in a file at
exactly its LOC budget — and which found the extraction already named. That
file's own docstring had carried it as a standing debt since plan_M1:

    The ~10 duplicated lines of that twin's ``initialize`` shape are deliberate
    (plan_M1 SS2.2 #4: M1/M3 regions stay disjoint); consolidating is a finding.

This is that consolidation. The two callers keep their DIFFERENT shapes, because
the difference is real and load-bearing:

* :func:`ready` is ONE attempt, synchronous, so a sync caller (discovery, the
  CLI) can call it directly and the watchdog can drive it off-thread;
* :func:`await_ready` POLLS to a deadline, asynchronously, because a cold start
  has to be waited out rather than sampled.

What they no longer duplicate is the thing that was actually copied: the
``initialize`` REQUEST — its JSON-RPC envelope, its negotiated protocol version,
its two headers, and the throwaway-session ``DELETE`` that keeps a probe from
leaking one MCP session per call. A second spelling of that payload is how a
probe comes to prove something subtly different from what the backend will
actually do for a client.

**Why an ``initialize`` and not a socket connect** (F-301/F-501): a wedged
backend — dispatch loop dead, socket still open — passes a connect every time,
so the sole auto-recovery watchdog never armed against the exact failure it
exists for. And not "any HTTP response" either: a freshly bound uvicorn socket
answers 4xx while FastMCP's session manager is still starting, and forwarding to
it then fails with 400. Only a 200 to a real ``initialize`` proves the MCP layer
will accept a client's session.

**The steady heartbeat is the exception, and only because it is steady**
(F-960). Every stdio proxy's watchdog asks every ~2 s, for as long as it lives.
Paid as an ``initialize`` that is a new TCP connection (TIME_WAIT) and a new MCP
session, ServerSession and task group on the backend per beat: 38 proxies left
~5,600 sessions listed and ~2,200 sockets in TIME_WAIT. :class:`Heartbeat` asks
:data:`HEALTH_PATH` instead — a route on the SAME app and event loop that
answers 200 only while the session manager is running, and creates no session —
over ONE keep-alive connection. It proves the same two things the
``initialize`` was chosen for: a wedged loop cannot answer, and a manager still
starting answers 503. Against a backend that predates the route (404) it falls
back to :func:`ready`, so mixed versions keep working. The cold-start poll and
the identity gate stay on ``initialize``: they are rare, and a first contact
should prove the MCP layer end to end.

**A 401 is its own verdict, and not a strike** (F-1018 follow-up). The backend
answered, so it is alive; what is wrong is OUR credential (the token file deleted,
unreadable behind an antivirus lock, or another user's). :meth:`Heartbeat.verdict`
says :data:`VERDICT_UNAUTHORIZED` for it, :meth:`Heartbeat.alive` stays True, and the
watchdog never strikes a healthy backend for something only this client can fix —
which, with the confirmation probe 401ing the same way, used to condemn a backend
that owned browsers. The cause is logged at WARNING once per run of 401s, not per beat.

**The same three verdicts for every other reader** (T-6550). :func:`probe` is the one
attempt that tells them apart; :func:`ready` is ``probe == alive`` for the callers that
need "can I talk to it" (the CLI's ``responsive``/``wedged`` ladder, the port-selection
and release-gate probes). ``singleton._same_identity_backend_ready`` is the reuse gate
and the cold-start and self-heal paths consult it, so it asks :func:`probe` and treats
:data:`VERDICT_UNAUTHORIZED` as a backend of ours that is merely refusing this client:
never evicted, never replaced, never answered DEAD. :func:`await_ready` logs the same
cause once while it keeps polling.

**A fourth verdict: a listener that is not ours** (T-24097). A refused proof used to be
ignored here: the probe went on and asked the listener, without the token, so a program
that answered 200 to everything was ALIVE. Now a listener that ANSWERED the proof with
something that is not this user's proof (``backend_trust.is_stranger``) and does not
answer the anonymous request with OUR 401 is :data:`VERDICT_STRANGER`: not alive, not
reusable, and not a reason to wait (``refusal`` is ``False`` for it). Our own 401 still
wins (a backend whose secret this shell does not hold is alive and refusing us), and
only an ANSWER counts: a timeout, a reset or a dropped connection is
:data:`VERDICT_DEAD` as before and condemns nothing new. Bytes that are not HTTP are an
answer to the proof, but the request after it raises before :func:`_judged` runs, so
:func:`probe` and :class:`Heartbeat` still say :data:`VERDICT_DEAD` for them and only
:func:`await_ready` names them, after its grace. Nothing is terminated for any
verdict here; the one kill site acts only on a process it identifies as one of our
backends.

**Never raises.** Every failure — connection refused, timeout, a malformed
answer — resolves to False. That is ``singleton._server_is_healthy``'s
fail-closed contract: a probe error reads as "not ready" and never propagates,
and the CALLER decides when repeated failures are worth a WARNING. DEBUG here,
because both of these fire routinely during an ordinary cold start.

**A launched backend that exits ends the wait** (T-14185). :func:`await_ready` asks
``backend_exit`` whether the process this proxy spawned for the URL's port is
still there, after each failed poll, and gives up at once with the cause when it
is not; ``backend_exit`` owns the question and what it reads, this module only asks.

A leaf: ``httpx`` and ``mcp.types`` (imported lazily, inside the functions, so
the stdio proxy's cold start does not pay for them before it needs them) and
nothing of ours but the leaf ``backend_token`` (and ``backend_exit``, imported inside
:func:`await_ready` for the same cold-start reason). The URL
arrives as an argument, so nothing here decides which backend is being asked about.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import logging
import threading
import time
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import backend_token, backend_trust

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

    import httpx

_logger = logging.getLogger("stealth.proxy")

#: THE path the backend serves MCP on, passed to ``mcp.run(path=…)`` by the
#: backend and used in every URL the proxy builds (F-943). Explicit because the
#: library's DEFAULT moved under us: fastmcp 2.11 served ``/mcp/`` and
#: redirected ``/mcp``, 2.14 serves ``/mcp`` and 307s ``/mcp/`` — and a probe
#: that does not follow redirects then never sees its 200, so every proxy timed
#: out on a backend that was up. Pinned to the 2.11 spelling so a proxy and a
#: backend from either side of the bump still agree.
MCP_PATH = "/mcp/"

#: THE path the backend answers the session-free liveness question on (F-960),
#: registered by ``session_hygiene.install`` and asked by :class:`Heartbeat`.
#: Nowhere near :data:`MCP_PATH`, so no MCP request can ever be routed to it.
HEALTH_PATH = "/_stealth/health"

#: The only answer that proves the MCP layer will accept a client's session. A
#: freshly bound uvicorn socket answers 4xx while FastMCP's session manager is
#: still starting, so "any HTTP response" is not the test.
_READY_STATUS = 200

#: What a backend that predates :data:`HEALTH_PATH` answers there.
_NO_ROUTE_STATUS = 404

#: What a backend that enforces the bearer token answers a client without it
#: (``backend_token``): proof that it is alive and that THIS client cannot talk to it.
_UNAUTHORIZED_STATUS = 401

#: The things a :class:`Heartbeat` beat or a :func:`probe` can conclude.
VERDICT_ALIVE = "alive"
VERDICT_UNAUTHORIZED = "unauthorized"
VERDICT_DEAD = "dead"
#: The listener ANSWERED the proof request with something that is not this user's proof
#: (``backend_trust.is_stranger``) and is not our backend refusing us: it is some other
#: program on the port (T-24097). Not a backend that may be reused, not alive, and not
#: DEAD either, because nothing here says our backend died: it says whose listener this
#: is, and the answer never leads to terminating anything.
VERDICT_STRANGER = "stranger"

#: What a probe calls itself, so a backend's logs can tell the two apart from
#: each other and from a real client.
LIVENESS_CLIENT = "liveness-probe"
READINESS_CLIENT = "readiness-probe"

#: The poll cadence :func:`await_ready` starts at and the ceiling it backs off
#: to. Unchanged from the loop this moved out of.
_POLL_START_SECONDS = 0.1
_POLL_MAX_SECONDS = 1.0
#: The per-attempt transport budget inside the polling loop.
_POLL_ATTEMPT_SECONDS = 10.0
#: The least an attempt after the first is started with (T-26229). The proof is bounded
#: to the attempt's budget in all (``backend_token._bounded``), and a few milliseconds
#: is less than a loopback exchange takes on a loaded machine: an attempt started on the
#: last sliver of the deadline timed out on any listener, and that timeout wrote "too
#: slowly to prove itself" over what the earlier attempts had seen (a connection the
#: listener reset), then ended the wait on it. A sliver is not an attempt. A poll with
#: more than this and less than ``backend_token.PROOF_SECONDS`` is still cut short, and
#: says so to ``avouch`` (``cut_short``), so its timeout does not replace a drop.
_POLL_MIN_ATTEMPT_SECONDS = 0.25
#: How long a listener that will not prove itself is waited on before the wait gives
#: up on it (T-23694): a cold start races its own registry record, a replaced
#: backend its old one, and neither is a stranger.
_REFUSAL_GRACE_SECONDS = 5.0

_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


#: Set by :func:`withhold_token`: the probes in this context send no bearer token.
_WITHHOLD: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "probe_withholds_token", default=False
)


@contextlib.contextmanager
def withhold_token() -> Iterator[None]:
    """Probe WITHOUT the bearer token (T-22231): a caller that must show who answers on
    a recorded port before anything secret goes there (``backend_token.prove``) finds
    the port this way. A backend of ours answers its own 401 ("refusing", alive and
    refusing only an anonymous caller); a stranger's socket learns nothing. The run of
    401s a withheld probe sees is not the token being wrong, so it is not noted."""
    reset = _WITHHOLD.set(True)
    try:
        yield
    finally:
        _WITHHOLD.reset(reset)


def _headers(
    url: str, proved: backend_trust.Ticket | str | None = None
) -> dict[str, str]:
    """What every probe request to ``url`` sends: the JSON-RPC content types plus
    F-1018's bearer token (empty when there is none, which an old backend ignores and
    a new one answers 401 - "not ready", the same fail-closed verdict) - but only to a
    listener that proved itself (T-23694: ``proved`` is what ``backend_trust.vouch``
    returned to this caller, run by each probe before it asks) - and no token at all
    inside :func:`withhold_token`."""
    if _WITHHOLD.get():
        return dict(_HEADERS)
    return {**_HEADERS, **backend_trust.token_headers(url, proved)}


def _prove(
    client: httpx.Client, url: str, timeout: float
) -> backend_trust.Ticket | str | None:
    """``backend_trust.vouch`` of ``url`` bounded to ``timeout``, or nothing inside
    :func:`withhold_token` (no token goes, so nothing is proved). ``httpx.HTTPError``
    is the caller's."""
    return (
        None if _WITHHOLD.get() else backend_trust.vouch(client, url, seconds=timeout)
    )


def _judged(verdict: str, proved: backend_trust.Ticket | str | None) -> str:
    """What the answer ``verdict`` to a request made WITHOUT a proved token is, given
    what the proof of that listener said (T-24097). A listener that answered the proof
    with something that is not this user's proof is another program, so whatever else it
    answered (a 200 to the ``initialize`` included, which used to read ALIVE) it is
    :data:`VERDICT_STRANGER`; the one exception is OUR backend's own 401, which a
    backend whose secret this shell does not hold (a token rotated under it, one
    started before an update) answers, and which stays :data:`VERDICT_UNAUTHORIZED`:
    alive, refusing only us, and never replaced for that (T-6550). Only the proof's
    positive refusal counts: a proof that timed out, was dropped or has no route
    (a backend from before the proof, which this cannot tell from another program) is
    judged by the request alone, as it was."""
    if backend_trust.is_stranger(proved) and verdict != VERDICT_UNAUTHORIZED:
        return VERDICT_STRANGER
    return verdict


def _proved_headers(client: httpx.Client, url: str, timeout: float) -> dict[str, str]:
    """The headers of ONE request to ``url``: the listener is proved first
    (:func:`_prove`) and the token is in them only if it passed. A request is one use
    of a proof (T-24164), so a probe's session ``DELETE`` asks again instead of riding
    on the ``initialize``'s; where a process is remembered that is a look at one
    process, and where none can be (a single-use ticket) it is one more loopback
    proof. ``httpx.HTTPError`` is the caller's."""
    return _headers(url, _prove(client, url, timeout))


async def _aproved_headers(url: str, attempt: float) -> dict[str, str]:
    """:func:`_proved_headers` for the async readiness poll (its own short-lived proof
    client, off the event loop), bounded to ``attempt``."""
    if _WITHHOLD.get():
        return dict(_HEADERS)
    return _headers(url, await backend_trust.avouch(url, budget_seconds=attempt))


def _request(client_name: str) -> dict[str, object]:
    """THE one ``initialize`` payload. Both probes send exactly this."""
    from mcp.types import DEFAULT_NEGOTIATED_VERSION

    return {
        "jsonrpc": "2.0",
        "id": 0,
        "method": "initialize",
        "params": {
            "protocolVersion": DEFAULT_NEGOTIATED_VERSION,
            "capabilities": {},
            "clientInfo": {"name": client_name, "version": "0"},
        },
    }


def _is_ours_401(resp: httpx.Response) -> bool:
    """True iff ``resp`` is a 401 the bearer-token middleware wrote: its own body
    and ``www-authenticate`` (``backend_token.is_our_refusal``), which any other
    auth-protected server on the port does not send. THE one place that judges it."""
    return resp.status_code == _UNAUTHORIZED_STATUS and backend_token.is_our_refusal(
        resp.headers, resp.content
    )


def _verdict_of(resp: httpx.Response) -> str:
    if _is_ours_401(resp):
        return VERDICT_UNAUTHORIZED
    return VERDICT_ALIVE if resp.status_code == _READY_STATUS else VERDICT_DEAD


def probe(url: str, timeout: float, *, client_name: str = LIVENESS_CLIENT) -> str:
    """One synchronous attempt: :data:`VERDICT_ALIVE` iff ``url`` answers an
    ``initialize`` 200, :data:`VERDICT_UNAUTHORIZED` iff it answers with OUR
    backend's own 401 (alive, and refusing only us), :data:`VERDICT_STRANGER` iff it
    answered the proof with something that is not this user's proof and is not our 401
    (:func:`_judged`), else :data:`VERDICT_DEAD`, which includes a 401 in anyone else's
    words and a listener that sent bytes that are not HTTP. Never raises."""
    import httpx

    verdict = VERDICT_DEAD
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout), trust_env=False) as client:
            # the token goes only if it passes, and a proof is good for one request:
            # the cleanup DELETE below is its own request and is proved first too
            proved = _prove(client, url, timeout)
            resp = client.post(
                url, json=_request(client_name), headers=_headers(url, proved)
            )
            verdict = _judged(_verdict_of(resp), proved)
            if verdict == VERDICT_ALIVE:
                _discard_session(
                    client.delete,
                    url,
                    resp.headers.get("mcp-session-id"),
                    lambda: _proved_headers(client, url, timeout),
                )
    except Exception as exc:
        _logger.debug("liveness probe attempt failed", exc_info=exc)
    if not _WITHHOLD.get():
        _note(url, verdict)
    _last.seen = (url, verdict)
    return verdict


def ready(url: str, timeout: float, *, client_name: str = LIVENESS_CLIENT) -> bool:
    """One synchronous attempt: True iff ``url`` answers an ``initialize`` 200.

    "Can I talk to it", and a 401 is no: for "is it alive" ask :func:`probe`."""
    return probe(url, timeout, client_name=client_name) == VERDICT_ALIVE


def refused(url: str, timeout: float = 2.0) -> bool:
    """True iff ``url`` answers OUR backend's 401: up, and refusing only us.
    Answered in a 401's own time, so the budget is short (a display path)."""
    return probe(url, timeout) == VERDICT_UNAUTHORIZED


#: How long one run of 401s from the same backend is waited out before only a
#: restart cures it: a token file regenerated under a backend that keeps the old
#: one in memory 401s every client for ever. Past this, ``refusal`` says EVICT -
#: and ``backend_eviction.clear_stale`` still spares a backend that owns browsers.
PERSISTENT_UNAUTHORIZED_SECONDS = 120.0

#: Set while the current run of 401s has been said, cleared by any other answer, so
#: the WARNING is once per run and not once per probe (a cold start polls for
#: seconds). Heartbeat keeps its own per-instance flag: it is ONE watchdog's run.
_unauthorized_said = threading.Event()
#: url -> when its current run of 401s began; any other answer ends the run.
_unauthorized_since: dict[str, float] = {}
#: The clock the run is measured on (a seam: the suite sets it).
_clock = time.monotonic
#: The last ``(url, verdict)`` this thread's :func:`probe` reached, for :func:`refusal`.
_last = threading.local()


def _note(url: str, verdict: str) -> None:
    """Record one answer: the WARNING once per run of 401s, and when the run began."""
    if verdict != VERDICT_UNAUTHORIZED:
        _unauthorized_said.clear()
        _unauthorized_since.pop(url, None)
        return
    _unauthorized_since.setdefault(url, _clock())
    if not _unauthorized_said.is_set():
        _unauthorized_said.set()
        _logger.warning(
            "%s; the backend is answering, so it is not treated as dead",
            backend_token.UNAUTHORIZED,
        )


def cure_for(url: str) -> str | None:
    """The sentence to attach to a "no backend" report when ``url``'s last answer
    was OUR backend's 401 (a run is open), else ``None``: the one place the cure
    (``backend_token.UNAUTHORIZED``, which names ``stealthy restart``) is chosen."""
    return backend_token.UNAUTHORIZED if url in _unauthorized_since else None


def refusal(url: str, *, ours: Callable[[], bool]) -> bool | None:
    """What the reuse gate does with the answer THIS thread's last :func:`probe`
    of ``url`` got, consuming it: ``None`` when it was no 401 of ours or ``ours()``
    cannot vouch that the process answering is our own backend (another program on the
    port gets no more trust for answering 401); ``True`` to
    reuse a backend that is merely refusing us; ``False`` once that has gone on
    past :data:`PERSISTENT_UNAUTHORIZED_SECONDS`, so only a restart cures it, and at
    once for :data:`VERDICT_STRANGER` (T-24097): a listener that answered the proof
    with something that is not ours is not a backend that is slow, and waiting out
    the patience window for it only delays the proxy moving to a port of its own.
    Nothing is terminated either way (that is ``backend_eviction``'s rule, which
    only ever acts on a backend this tree launched and can name).

    Reads the probe the gate just made, so a gate pass costs ONE ``initialize``."""
    seen, _last.seen = getattr(_last, "seen", None), None
    if seen == (url, VERDICT_STRANGER):
        return False  # another program: not reusable, and no patience will change it
    if seen != (url, VERDICT_UNAUTHORIZED) or not ours():
        return None
    since = _unauthorized_since.get(url, _clock())
    return _clock() - since < PERSISTENT_UNAUTHORIZED_SECONDS


def health_url(mcp_url: str) -> str:
    """The :data:`HEALTH_PATH` URL on the same backend ``mcp_url`` points at."""
    from urllib.parse import urlsplit, urlunsplit

    return urlunsplit(
        urlsplit(mcp_url)._replace(path=HEALTH_PATH, query="", fragment="")
    )


class Heartbeat:
    """The steady liveness probe: one keep-alive connection, no MCP session.

    One per watchdog (F-960). :meth:`alive` is :func:`ready`'s contract — one
    synchronous attempt, never raises, False on any failure — so it drops into
    the same off-thread slot. It is safe to call from whichever worker thread
    the watchdog's ``to_thread`` picks: the client is built under a lock and
    ``httpx.Client`` is itself thread-safe.

    A failed beat discards the client, so the next one opens a fresh
    connection rather than trusting a socket the failure may have poisoned.
    """

    def __init__(self, mcp_url: str) -> None:
        self._mcp_url = mcp_url
        self._health_url = health_url(mcp_url)
        self._lock = threading.Lock()
        self._client: httpx.Client | None = None
        self._legacy = False
        self._said_unauthorized = False

    def alive(self, timeout: float) -> bool:
        """False for :data:`VERDICT_DEAD` and :data:`VERDICT_STRANGER` (another
        program answers on the port, which is no backend of ours being alive) and
        true when the session manager is running or the backend answered and refused
        us (:data:`VERDICT_UNAUTHORIZED`, which is not a strike). See the module doc;
        :meth:`verdict` says which."""
        return self.verdict(timeout) not in (VERDICT_DEAD, VERDICT_STRANGER)

    def verdict(self, timeout: float) -> str:
        """One beat: :data:`VERDICT_ALIVE`, :data:`VERDICT_UNAUTHORIZED`,
        :data:`VERDICT_STRANGER` or :data:`VERDICT_DEAD`. Never raises."""
        if self._legacy:
            verdict = probe(self._mcp_url, timeout)
            if verdict in (VERDICT_DEAD, VERDICT_STRANGER):
                self._legacy = False  # a replaced backend may serve the route now
            return verdict
        try:
            client = self._connection()
            proved = backend_trust.vouch(
                client, self._mcp_url, seconds=timeout
            )  # cached while it holds
            resp = client.get(
                self._health_url,
                timeout=timeout,
                headers=backend_trust.token_headers(self._mcp_url, proved),
            )
        except Exception as exc:
            _logger.debug("liveness heartbeat failed", exc_info=exc)
            self.close()
            backend_trust.forget(self._mcp_url)  # whatever answers next proves itself
            self._said_unauthorized = False  # a 401 after an outage is a new run
            return VERDICT_DEAD
        if backend_trust.is_stranger(proved) and not _is_ours_401(resp):
            self._said_unauthorized = False
            return VERDICT_STRANGER  # whatever it answered, 200 included (T-24097)
        if resp.status_code == _NO_ROUTE_STATUS:
            _logger.debug(
                "backend has no %s route; probing with initialize", HEALTH_PATH
            )
            self._legacy = True
            return self.verdict(timeout)
        if _is_ours_401(resp):
            if not self._said_unauthorized:
                self._said_unauthorized = True
                _logger.warning(
                    "liveness heartbeat: %s; the backend is answering, so this is "
                    "not counted as a failed beat",
                    backend_token.UNAUTHORIZED,
                )
            return VERDICT_UNAUTHORIZED
        self._said_unauthorized = False
        return _verdict_of(resp)

    def close(self) -> None:
        """Drop the connection. Best-effort; a later :meth:`alive` reopens it."""
        with self._lock:
            client, self._client = self._client, None
        if client is None:
            return
        try:
            client.close()
        except Exception:
            _logger.debug("heartbeat connection close failed", exc_info=True)

    def _connection(self) -> httpx.Client:
        import httpx

        with self._lock:
            if self._client is None:
                self._client = httpx.Client(trust_env=False)
            return self._client


async def await_ready(
    url: str, deadline_seconds: float, *, client_name: str = READINESS_CLIENT
) -> bool:
    """Poll ``url`` until it answers an ``initialize`` 200, or the deadline.

    Also ends, False and at once, when the backend THIS process launched for the
    URL's port has exited (T-14185): no later poll can succeed, and the cause is
    logged here, once, at ERROR. A backend we did not launch gets the deadline.
    """
    from urllib.parse import urlsplit

    import anyio
    import httpx

    from stealth_chrome_devtools_mcp.embedded import backend_exit

    port = urlsplit(url).port
    deadline = time.monotonic() + deadline_seconds
    interval = _POLL_START_SECONDS
    refused_since: float | None = None
    attempted = False
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(_POLL_ATTEMPT_SECONDS), trust_env=False
    ) as client:
        while (left := deadline - time.monotonic()) > 0:
            if attempted and left < _POLL_MIN_ATTEMPT_SECONDS:
                # Too little left for a proof: the wait ends on what it saw, but
                # at its deadline, not up to that much before it.
                await anyio.sleep(left)
                break
            attempted = True
            refused = False
            attempt = min(_POLL_ATTEMPT_SECONDS, left)  # never past the deadline
            try:
                proved = (
                    None
                    if _WITHHOLD.get()
                    else await backend_trust.avouch(
                        url,
                        budget_seconds=attempt,
                        cut_short=attempt < backend_token.PROOF_SECONDS,
                    )
                )
                if isinstance(proved, str):
                    # The token is not sent, but the wait goes on: the listener may
                    # be a backend that is still writing its registry record or
                    # replacing an old one, and a stranger is told after the grace.
                    refused_since = refused_since or time.monotonic()
                    if time.monotonic() - refused_since > _REFUSAL_GRACE_SECONDS:
                        _logger.error("%s", backend_trust.refusal_for(url))
                        return False
                    # Not ``_launched_backend_is_gone``: that forgets the launch record
                    # when something ANSWERED, and what answered is a listener that has
                    # not proved itself, which may yet be our child's replacement or may
                    # leave the port to a dead child we should still hear about.
                    await anyio.sleep(interval)
                    interval = min(interval * 1.5, _POLL_MAX_SECONDS)
                    continue
                refused_since = None
                resp = await client.post(
                    url,
                    json=_request(client_name),
                    headers=_headers(url, proved),
                    timeout=attempt,
                )
                verdict = _verdict_of(resp)
                _note(url, verdict)
                if verdict == VERDICT_ALIVE:
                    await _discard_session_async(
                        client.delete,
                        url,
                        resp.headers.get("mcp-session-id"),
                        # its own request, proved on its own
                        functools.partial(_aproved_headers, url, attempt),
                    )
                    backend_exit.ready(port)
                    return True
            except Exception as exc:
                _logger.debug("backend readiness probe attempt failed", exc_info=True)
                _note(url, VERDICT_DEAD)
                refused = isinstance(exc, httpx.ConnectError)
                if isinstance(
                    exc, (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError)
                ):
                    # The listener took the connection and dropped it before any
                    # answer: nothing was refused and nobody answered, so this says
                    # nothing about whose backend it was. Keep the launch record (a
                    # dying child of ours ends exactly this way) and poll again.
                    await anyio.sleep(interval)
                    interval = min(interval * 1.5, _POLL_MAX_SECONDS)
                    continue
            if _launched_backend_is_gone(port, refused=refused):
                return False
            await anyio.sleep(interval)
            interval = min(interval * 1.5, _POLL_MAX_SECONDS)
    if sentence := backend_trust.seen_for(url):
        # The wait ended on a listener that never proved itself (a refusal inside the
        # grace, one too slow to prove, or one that kept dropping us): say that, not
        # only that time ran out. Only this ending names a drop (it is no refusal).
        _logger.error("%s", sentence)
    return False


def _launched_backend_is_gone(port: int | None, *, refused: bool) -> bool:
    """T-14185: after a failed poll, is the backend THIS process launched for ``port``
    gone for good? Logs the cause once if so.

    Decisive only when nothing is listening (``refused``): our dead child cannot be,
    so a poll that was ANSWERED (any status) or connected and then timed out met
    someone else's backend, and the stale record is dropped (``backend_exit.forget``)
    rather than allowed to abort a wait on it. A ``ConnectTimeout`` is a connect that
    never completed: nothing answered and nothing was refused, so it is not a
    refusal either, and takes the same path (the record dropped, the full deadline
    kept), which is fail-safe because the wait is only ever longer. Two cases cost
    one retry at most: a sibling backend still importing (nothing listens yet, so it
    reads as our child's refusal) and, on Windows, a full listen backlog (a refusal
    that is not one)."""
    from stealth_chrome_devtools_mcp.embedded import backend_exit

    if not refused:
        backend_exit.forget(port)
        return False
    gone = backend_exit.check(port)
    if gone is None:
        return False
    _logger.error("%s", gone.describe())
    return True


def _discard_session(
    delete: Callable[..., object],
    url: str,
    session_id: str | None,
    headers: Callable[[], dict[str, str]],
) -> None:
    """Terminate the throwaway session the probe just minted.

    ``headers`` builds the headers of the ``DELETE`` (:func:`_proved_headers`): it is a
    request of its own and carries its own proof, so it is called here and a failure
    to prove is the same non-event as a failure to delete.

    Best-effort and never fatal: the probe has ALREADY succeeded by the time
    this runs, so a failure here must not turn a ready backend into a not-ready
    answer. Without it every probe leaks one MCP session on the backend, which
    is the accumulation F-862's sweep exists to clean up after.
    """
    if not session_id:
        return
    try:
        delete(url, headers={**headers(), "mcp-session-id": session_id})
    except Exception:
        _logger.debug("probe session cleanup failed", exc_info=True)


async def _discard_session_async(
    delete: Callable[..., Awaitable[object]],
    url: str,
    session_id: str | None,
    headers: Callable[[], Awaitable[dict[str, str]]],
) -> None:
    """:func:`_discard_session`, awaited — same contract, same reasons."""
    if not session_id:
        return
    try:
        await delete(url, headers={**await headers(), "mcp-session-id": session_id})
    except Exception:
        _logger.debug("probe session cleanup failed", exc_info=True)
