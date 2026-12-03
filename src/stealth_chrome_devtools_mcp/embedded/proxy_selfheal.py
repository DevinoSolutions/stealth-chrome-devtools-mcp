"""THE one home for "the backend under this stdio proxy died — heal in place
instead of exiting" (F-838).

Until this module existed, the proxy's only reaction to the liveness watchdog's
CONFIRMED-dead verdict (``singleton._watch_backend_liveness``: F-820's three
strikes plus the identity+readiness confirmation) was to log "backend became
unreachable; tearing down for reconnect" and return. That rested on a premise
that does not hold — MCP clients do not reliably respawn a stdio server
mid-session — so every real backend death became a dead MCP server until the
user reconnected by hand (2026-08-30: an OOM crash at 15:46; a console
CTRL_BREAK at 18:43, on a backend born console-attached via the foreground
``serve --http`` path that never gets the DETACHED spawn flags). F-839 (ignore
SIGBREAK) and F-829 (an unreadable fingerprint is not an edit) each remove one
CAUSE; this is the backstop that must hold for ANY cause, including the ones
nobody has diagnosed yet.

**It heals through the startup path, never beside it.** ``heal_backend`` calls
the ``ensure_running`` it is handed — in production
``singleton.ensure_server_running``, the very function ``run_stdio_proxy`` calls
at boot — so recovery inherits the one identity+readiness reuse gate, the F-808
adoption order and the cold-start lock without restating a line of any of them.
Nothing here decides what a reusable backend is, which port to spawn on, or who
may spawn: those questions already have homes.

**That is also the whole answer to the thundering herd.** When a shared backend
dies, every proxy bridged to it confirms the death inside the same second and
lands here at once. They all ask for the SAME preferred port (the dead one), so
the cold-start lock does what it already does for a 40-session startup herd:
exactly one wins and spawns, the rest find the lock held, return immediately and
adopt what the winner brings up.

**Bounded, then patient** (F-889 (c)). ``HEAL_ATTEMPTS`` tries, each with a
``HEAL_ATTEMPT_SECONDS`` readiness budget and a fixed backoff between them, is
one recovery's allowance. What happens when that allowance is gone USED to be a
return, which ``singleton._proxy_streams`` read as "tear down for reconnect" —
so the proxy process exited and Claude Code rendered it as "Connection closed".
The premise under that exit has been false since this module's first line: *MCP
clients do not reliably respawn a stdio server mid-session*. F-838 removed the
exit for a backend death it could heal and left it for a heal that failed; on
2026-09-18 a RAM-starved machine took that door 114 times in one window, for a
backend that was answering ``initialize`` in 227 ms.

So the exit is DELETED, not lengthened. A proxy with no backend backs off
(``RETRY_BASE_SECONDS`` doubling to ``RETRY_MAX_SECONDS``, jittered so a fleet
orphaned by one death does not re-enter the startup path in the same second) and
keeps trying for as long as its stdio pipe is open. ``MAX_CONSECUTIVE_HEALS``
becomes the trigger for that backoff rather than for an exit: three deaths in a
row still mean "stop hammering", but "stop hammering" is a 60 s wait, not the
end of the session. A generation that never became READY is an incident to
retry too — that was the last door the exit still had. The client keeps its MCP
server; calls issued while no backend exists are answered by ``PendingCalls`` as
they always were, and the very next call after a backend returns works. The one
lifetime this process ever legitimately had is the CLIENT's: ``pump_client``'s
EOF cancels the task group from outside, and :func:`drive` simply never returns
on its own.

**In-flight calls are failed, never replayed.** ``PendingCalls`` reports the
requests the dead backend was actually holding as JSON-RPC errors, so the client
sees one failed call instead of an eternal wait — and so a non-idempotent
``tools/call`` is never silently re-run against the replacement.

**Both legs may notice the death; only one of them used to count** (F-843).
The watchdog is the SLOW witness: three strikes plus a confirmation, ~12s at
best. The bridge is the FAST one — a backend that dies while a client call is in
flight breaks the HTTP leg in milliseconds, and ``bridge``'s ``finally`` cancels
the generation before ``monitor`` has finished its first strike. So the
discriminator "did the WATCHDOG condemn it" answered no to the very deaths users
felt: an idle session healed (the bridge stays quiet, the watchdog runs its
course) while a session with a call in flight tore down ~1s after the kill,
every time. The discriminator is now "did the backend LEG end for a reason
recovery answers", and the dead-vs-busy question is settled the same way in both
cases — by ``confirm_alive``, the identity+readiness gate the watchdog's own
confirmation phase already trusts. What the verdict changes is the reported
``cause``, never the recovery: one heal path, no second policy.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Protocol

from stealth_chrome_devtools_mcp.embedded import backend_probe, backend_trust

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from anyio import CancelScope, Event
    from anyio.streams.memory import MemoryObjectReceiveStream

# One stream: the heal is part of the proxy's story, so it writes to the proxy
# log configure_logging("proxy") already owns (same logger name as singleton).
_logger = logging.getLogger("stealth.proxy")

# Two tries, because the first can legitimately lose a race it should not pay
# for twice: a proxy that wins the cold-start lock while the OS has not yet
# released the dead backend's port, or one that adopts a replacement that dies
# again during its own boot. Beyond that the machine, not the backend, is the
# problem, and the caller's teardown is the honest answer.
HEAL_ATTEMPTS = 2
# Per-attempt readiness budget. Generous against a cold start (STARTUP_TIMEOUT
# is 30s for the socket alone, and a herd's adopters wait behind the winner),
# but far short of the proxy's 120s BACKEND_READY_TIMEOUT: two attempts must
# stay inside the window in which a user would still call this "one slow call".
HEAL_ATTEMPT_SECONDS = 45.0
HEAL_BACKOFF_SECONDS = 1.0
# Flap guard on the OTHER axis. ``heal_backend`` bounds one recovery; this
# bounds recoveries. A replacement that is itself confirmed dead shortly after
# it came up means the machine — not this backend — is the problem, and a proxy
# that kept re-healing it would be the tight retry loop in slow motion. A
# generation that lived at least ``HEAL_STREAK_RESET_SECONDS`` was a real
# working session, so it earns the budget back.
MAX_CONSECUTIVE_HEALS = 3
HEAL_STREAK_RESET_SECONDS = 300.0

# F-889 (c). The wait between retries once a recovery has exhausted its own
# allowance. Exponential so a machine that is genuinely down is not hammered,
# CAPPED so a backend that comes back is picked up within a minute rather than
# hours, and JITTERED because the population this exists for is a FLEET: 114
# proxies orphaned by one death would otherwise re-enter ``ensure_running`` in
# the same second, which is the herd the cold-start lock already has to absorb.
RETRY_BASE_SECONDS = 2.0
RETRY_MAX_SECONDS = 60.0
RETRY_JITTER = 0.25

# How long one refusal may take to reach a stalled client before it is dropped.
_REFUSAL_SEND_SECONDS = 5.0

# JSON-RPC "Internal error" — the only reserved code that fits "the server this
# call was sent to stopped existing".
_BACKEND_DIED_CODE = -32603

# F-959. What the SDK's client hands back for a request the backend answered
# with 404 — "I do not know this mcp-session-id" — built by
# ``mcp.client.streamable_http._send_session_terminated_error``. The code is the
# SDK's own (a positive 32600) and both halves are matched exactly, so nothing a
# TOOL returns can be mistaken for it. A 404 proves the backend never ran the
# call, which is what makes resending it safe even for a non-idempotent one.
SESSION_TERMINATED_CODE = 32600
SESSION_TERMINATED_MESSAGE = "Session terminated"
# How long a generation whose session is gone keeps listening for the replies
# still owed on it before it ends anyway. Every other call on a terminated
# session is refused just as fast, so this only bounds a call that was running
# when the session was terminated, whose reply may never come.
SESSION_LOST_GRACE_SECONDS = 2.0

# The proxy's reported vocabulary (F-827). Three of the four disconnect-relevant
# transitions happen here, so their names live here; the fourth (an eviction for
# a genuine source change) is reported from its own site in ``singleton``. Named
# constants rather than inline literals because a report whose message drifts is
# a report nobody can search for.
CONDEMNED_EVENT = "proxy: backend condemned"
HEALED_EVENT = "proxy: backend healed"
# F-889 (c) RENAMES the third. ``TEARDOWN_EVENT`` ("proxy: teardown after failed
# heal") described a thing that no longer happens — the proxy does not tear down
# — and a report whose name outlives its meaning is worse than no report. Its
# successor answers the same question a search for "how often does stealth still
# disconnect" was asking: how often a proxy enters retry, with the same two
# ``reason`` values it always carried.
UNREACHABLE_EVENT = "proxy: backend unreachable, retrying"
# F-889 review M2: the OTHER end of the same episode. An opening event with no
# closing one cannot distinguish an outage that lasted four seconds from one that
# is still running, so every ``UNREACHABLE_EVENT`` is answered by exactly one of
# these — carrying what the series cost (``attempts``) and how long the client
# went unserved (``outage_seconds``). INFO, because coming back is not an error.
REACHABLE_EVENT = "proxy: backend reachable again"

# Why a backend generation ended, for the generations recovery answers (F-843).
# One vocabulary, carried on every report the recovery emits, because "the
# proxy healed" and "the proxy gave up" are unreadable without which WITNESS saw
# the death: the watchdog's ~12s verdict and the bridge's millisecond one are
# different incidents on the same backend.
WATCHDOG_CAUSE = "watchdog"  # F-820's strikes + confirmation concluded
CONNECTION_LOST_CAUSE = "connection_lost"  # the leg broke; the backend is gone
CONNECTION_RESET_CAUSE = "connection_reset"  # the leg broke; the backend is not
# F-889 (c): readiness never came, so nothing was ever there to lose. It used to
# be the one ending that was not an incident, which made it the last door the
# proxy's exit still had. It is an incident to RETRY now, and it is named rather
# than folded into a neighbour because what a reader must not conclude from it
# is that a backend died.
NEVER_READY_CAUSE = "never_ready"
# F-959: the backend is answering but no longer knows this proxy's MCP session
# (reaped, or a different backend now owns the port), so every call gets a 404.
# Nothing died; the remedy is a fresh session, which is a re-bridge.
SESSION_LOST_CAUSE = "session_lost"
# Internal sentinel: the bridge leg ended while armed, verdict not yet asked.
_BRIDGE_ENDED = "bridge_ended"


def _report(message: str, *, level: str = "warning", **fields: object) -> None:
    """Ship one lifecycle transition, or don't — but never disturb the caller.

    ``observability.capture_lifecycle`` already promises never to raise; this
    wrapper exists because the promise is not the point. A module whose whole
    job is to be the backstop when everything else has failed cannot have its
    control flow depend on a telemetry call being well-behaved, so the guard is
    local and unconditional. Imported lazily and by module attribute: the leaf
    stays importable without the reporting stack, and a test can spy the one
    seam. This is the only place under ``embedded/`` that talks to Sentry
    besides the backend's own ``sentry_init`` — reporting stays single-homed in
    ``observability``; nothing here decides what an event looks like.
    """
    try:
        from stealth_chrome_devtools_mcp.observability import capture_lifecycle

        capture_lifecycle(message, level=level, **fields)
    except Exception:
        _logger.debug("could not report a lifecycle transition", exc_info=True)


def _retry_delay(attempt: int) -> float:
    """The wait before retry number ``attempt`` (1-based), jittered.

    ``random`` is the right tool and not a security question: the jitter exists
    to de-synchronise a fleet of proxies, and predicting it buys an attacker who
    is already inside the process nothing.
    """
    import random

    base = min(RETRY_BASE_SECONDS * 2.0 ** (attempt - 1), RETRY_MAX_SECONDS)
    return base * (1.0 + random.uniform(-RETRY_JITTER, RETRY_JITTER))  # noqa: S311  PERMANENT(de-synchronising a fleet is not cryptography)


def _unreachable(  # noqa: PLR0913  PERMANENT(function interface)
    *,
    port: int,
    generation: int,
    reason: str,
    streak: int,
    delay: float,
    hint: str | None = None,
) -> None:
    """The one report for "this proxy has no backend and is going to wait".

    ``drive`` runs out of allowance on two axes — this recovery failed
    (``unhealable``) and recoveries keep failing (``flapping``) — but what the
    operator wants counted is a single thing: how long this session has been
    without a server. One event with a ``reason``, not two event names, so the
    question is one query. ERROR level, kept from its ``TEARDOWN_EVENT``
    predecessor: the client is not being served right now, which is the one
    thing a user still feels.

    **Once per EPISODE — the first entry into backoff — and never per retry**
    (F-889 review M2). The backoff climbs to a 60 s cap and then keeps going for
    as long as the client is attached, so a report inside the loop has no bound:
    one proxy left overnight is ~1400 ERROR events, and the population this
    exists for is 114 proxies orphaned by a single backend death. That is not a
    louder signal, it is the quota spent by the machine least able to say
    anything new. ``delay`` is the FIRST wait, which is how a reader can tell an
    episode that opened from one that has been parked at the cap — and how long
    it actually ran is :data:`REACHABLE_EVENT`'s to say.

    ``hint`` is the cure when the backend is up and refusing OUR token
    (``backend_probe.cure_for``): the report says so, because nothing the retry
    loop does can change that answer.
    """
    extra = {} if hint is None else {"hint": hint}
    _report(
        UNREACHABLE_EVENT,
        level="error",
        port=port,
        generation=generation,
        reason=reason,
        consecutive_heals=streak,
        delay=round(delay, 1),
        **extra,
    )


class _MessageSink(Protocol):
    """The client-facing half of the proxy: anything we can hand a message to."""

    async def send(self, item: object) -> None: ...


class PendingCalls:
    """The client requests already WRITTEN to a backend that never answered.

    Tracked at the write to the backend, not at the read from the client, and
    that distinction is the contract: messages still buffered when the backend
    died were never seen by it, so forwarding them to the replacement is
    correct rather than a retry, while the ones genuinely in flight are failed
    explicitly. An unanswered id is an unbounded wait for whatever is driving
    the client; replaying a non-idempotent ``tools/call`` would be worse.

    The one call that IS resent is one the backend refused with 404 (F-959):
    the session it was sent on no longer exists there, so the backend never ran
    it. It is resent once, on the fresh session the next generation opens; a
    second 404 goes to the client as it is.

    ``queue`` is the stream the client's messages wait in until a backend reads
    them. It is read here only by :meth:`wait_refusing`, which runs while NO
    generation is bridged, so nothing else is reading it then.
    """

    def __init__(self, queue: MemoryObjectReceiveStream[object] | None = None) -> None:
        self._queue = queue
        self._inflight: dict[str | int, str] = {}
        self._messages: dict[str | int, object] = {}
        self._retried: set[str | int] = set()
        self._retry: list[object] = []
        self._lost: Event | None = None  # this generation's, once armed

    def track(self, inner: object, message: object = None) -> None:
        """Record a request being handed to the backend (ignores notifications,
        which have no id and therefore no answer to owe). ``message`` is the
        whole frame, kept so a call the backend refused can be resent."""
        method = getattr(inner, "method", None)
        request_id = getattr(inner, "id", None)
        if method is not None and isinstance(request_id, str | int):
            self._inflight[request_id] = str(method)
            if message is not None:
                self._messages[request_id] = message

    def settle(self, inner: object) -> None:
        """Drop a request the backend has now answered (result or error)."""
        answered = getattr(inner, "id", None)
        if isinstance(answered, str | int):
            self._inflight.pop(answered, None)
            self._messages.pop(answered, None)
            self._retried.discard(answered)

    def idle(self) -> bool:
        """Nothing is waiting for a reply from the current backend session."""
        return not self._inflight

    def session_lost(self, inner: object) -> bool:
        """Is ``inner`` the SDK's "Session terminated" answer to a call that has
        not been resent yet? If so it is held for the next session, and the
        client does not see this answer (F-959)."""
        error = getattr(inner, "error", None)
        request_id = getattr(inner, "id", None)
        if (
            getattr(error, "code", None) != SESSION_TERMINATED_CODE
            or getattr(error, "message", None) != SESSION_TERMINATED_MESSAGE
            or not isinstance(request_id, str | int)
            or request_id in self._retried
            or request_id not in self._messages
        ):
            return False
        self._inflight.pop(request_id, None)
        self._retry.append(self._messages.pop(request_id))
        self._retried.add(request_id)
        if self._lost is not None:
            self._lost.set()
        return True

    @property
    def session_was_lost(self) -> bool:
        """A call is waiting to be resent on a fresh session."""
        return bool(self._retry)

    def generation_is_done(self) -> bool:
        """The session is gone and no other reply is owed on it, so the bridge
        can end now rather than when the grace runs out."""
        return self.session_was_lost and self.idle()

    async def end_when_session_lost(self, cancel_scope: CancelScope) -> None:
        """Arm for ONE generation, started with its bridge. Once a call is
        refused, the replies still owed on the old session get
        ``SESSION_LOST_GRACE_SECONDS``, then the generation ends anyway: a call
        that was running when the session was terminated may never be answered."""
        import anyio

        self._lost = lost = anyio.Event()
        await lost.wait()
        await anyio.sleep(SESSION_LOST_GRACE_SECONDS)
        cancel_scope.cancel()

    def take_retries(self) -> list[object]:
        """The calls to resend, oldest first, handed over exactly once."""
        retries, self._retry = self._retry, []
        return retries

    async def wait_refusing(
        self, client_write: _MessageSink, seconds: float, failure: str | None
    ) -> None:
        """Wait ``seconds`` while no backend exists, answering the client's calls.

        With no ``failure`` that is a plain sleep: calls wait in the queue for the
        backend to return, as they always did. With one (T-14185: the backend this
        proxy launched exited, and ``backend_exit`` knows why) every request that
        arrives is answered at once with that cause, because the retry may be a
        minute off and a call that hangs that long says nothing. The client's
        ``initialize`` is already answered and replayed by ``drive``, and
        notifications owe no answer, so both are dropped.

        The refusal stands for the whole wait, so while a verdict stands calls are
        refused for up to ``RETRY_MAX_SECONDS`` even if another proxy or the CLI has
        brought a backend up meanwhile; the next retry finds it and re-bridges.
        """
        import anyio

        if failure is None or self._queue is None:
            await anyio.sleep(seconds)
            return
        deadline = anyio.current_time() + seconds
        with anyio.move_on_after(seconds):
            async for message in self._queue:
                await self._refuse(message, client_write, failure)
        await anyio.sleep(max(0.0, deadline - anyio.current_time()))

    async def _refuse(
        self, message: object, client_write: _MessageSink, failure: str
    ) -> None:
        """Answer one queued request with ``failure``; shielded, so a request taken
        off the queue is always answered even if the wait ends meanwhile."""
        import anyio
        from mcp.shared.message import SessionMessage
        from mcp.types import ErrorData, JSONRPCError, JSONRPCMessage, JSONRPCRequest

        inner = getattr(getattr(message, "message", None), "root", None)
        if not isinstance(inner, JSONRPCRequest) or inner.method == "initialize":
            return
        error = JSONRPCError(
            jsonrpc="2.0",
            id=inner.id,
            error=ErrorData(
                code=_BACKEND_DIED_CODE,
                message=(
                    f"'{inner.method}' was not run: {failure}. The proxy keeps "
                    "retrying the backend; reissue the call once it is fixed"
                ),
            ),
        )
        with anyio.CancelScope(shield=True), anyio.move_on_after(_REFUSAL_SEND_SECONDS):
            try:
                await client_write.send(SessionMessage(message=JSONRPCMessage(error)))
            except Exception:
                _logger.debug("could not refuse a queued call", exc_info=True)

    async def fail_all(
        self, client_write: _MessageSink, port: int, cause: str | None
    ) -> None:
        """Answer everything still in flight with a clear error, once.

        The words say only what ``cause`` already knows (F-944). This runs
        BEFORE ``_confirm_bridge_verdict`` asks whether the backend survived,
        so a bridge that merely ended may be a backend that is still serving —
        the error used to say "died" either way, and an operator reading it
        went looking for a crash that never happened.
        """
        from mcp.shared.message import SessionMessage
        from mcp.types import ErrorData, JSONRPCError, JSONRPCMessage

        if cause == WATCHDOG_CAUSE:
            what = f"the backend on port {port} stopped answering and was condemned"
        else:
            what = f"the connection to the backend on port {port} broke"
        inflight, self._inflight = self._inflight, {}
        for request_id in inflight:
            self._messages.pop(request_id, None)
            self._retried.discard(request_id)
        for request_id, method in inflight.items():
            error = JSONRPCError(
                jsonrpc="2.0",
                id=request_id,
                error=ErrorData(
                    code=_BACKEND_DIED_CODE,
                    message=(
                        f"{what} while '{method}' was in flight; the call was "
                        "NOT retried — reissue it if it is safe to repeat"
                    ),
                ),
            )
            try:
                await client_write.send(SessionMessage(message=JSONRPCMessage(error)))
            except Exception:
                _logger.debug("could not report an in-flight failure", exc_info=True)


async def heal_backend(
    dead_port: int,
    *,
    ensure_running: Callable[[int], int | None],
    await_ready: Callable[..., Awaitable[bool]],
    url_for: Callable[[int], str],
    on_port: Callable[[int | None], None] | None = None,
) -> int | None:
    """Get this proxy a live backend again, or ``None`` when it cannot.

    ``dead_port`` is passed on as the PREFERRED port, which is what makes the
    herd converge: every proxy orphaned by the same death asks for the same
    port, so the cold-start lock's winner spawns there and everyone else adopts
    it. ``ensure_running`` blocks (socket probes, and the reuse gate's
    ``initialize``), so it is driven off-thread — run inline it would freeze the
    stdio pump this whole module exists to keep alive.

    ``on_port`` is told ``None`` at the start and then the port ``ensure_running``
    chose before each wait on it, so a caller can tell which port the last attempt
    actually waited on (``drive``'s refusal is scoped to it).
    """
    import anyio

    if on_port is not None:
        on_port(None)
    for attempt in range(1, HEAL_ATTEMPTS + 1):
        try:
            port = await anyio.to_thread.run_sync(ensure_running, dead_port)
            if on_port is not None:
                on_port(port)
            if port is not None and await await_ready(
                url_for(port), HEAL_ATTEMPT_SECONDS
            ):
                _logger.warning(
                    "backend healed: re-bridging to port %d (attempt %d/%d)",
                    port,
                    attempt,
                    HEAL_ATTEMPTS,
                )
                return port
            _logger.warning(
                "heal attempt %d/%d produced no ready backend", attempt, HEAL_ATTEMPTS
            )
        except Exception:
            _logger.warning("heal attempt %d/%d failed", attempt, HEAL_ATTEMPTS)
            _logger.debug("heal attempt detail", exc_info=True)
        if attempt < HEAL_ATTEMPTS:
            await anyio.sleep(HEAL_BACKOFF_SECONDS)
    _logger.error("backend unhealable after %d attempts", HEAL_ATTEMPTS)
    return None


async def _confirm_bridge_verdict(
    port: int, *, confirm_alive: Callable[[int], bool]
) -> str:
    """Ask the ONE gate why the bridge leg to ``port`` ended (F-843).

    The bridge breaking says the TCP/HTTP leg is gone; it says nothing about the
    backend, and the two are not the same question — F-820 exists because a
    healthy backend under fleet load looks dead to a hasty probe. So the answer
    comes from ``_same_identity_backend_ready``, the same identity+readiness gate
    the watchdog's confirmation phase and the cold-start lock consult: a genuinely
    dead backend fails it in milliseconds (no socket, no process of ours), a busy
    one survives its patience window.

    Driven off-thread because that gate blocks (socket probes and a real
    ``initialize``); run inline it would freeze the stdio pump this module exists
    to keep alive — the same reason ``heal_backend`` treats ``ensure_running``
    that way. A confirmation that cannot answer at all reads as DEAD: recovery is
    the safe direction (it re-enters the startup path, which re-asks the same
    gate), where trusting a broken probe's silence would strand the client.
    """
    import anyio

    try:
        alive = await anyio.to_thread.run_sync(confirm_alive, port)
    except Exception:
        _logger.warning("could not confirm the backend after a lost connection")
        _logger.debug("confirmation detail", exc_info=True)
        alive = False
    if alive:
        _logger.warning(
            "connection to port %d broke but the backend is alive; re-bridging", port
        )
        return CONNECTION_RESET_CAUSE
    _report(CONDEMNED_EVENT, port=port, cause=CONNECTION_LOST_CAUSE)
    _logger.warning("backend on port %d confirmed gone after a lost connection", port)
    return CONNECTION_LOST_CAUSE


async def _one_generation(  # noqa: PLR0913  PERMANENT(function interface)
    *,
    url: str,
    replay_msg: object,
    port: int,
    connect: Callable[..., Awaitable[None]],
    watch: Callable[..., Awaitable[None]],
    confirm_alive: Callable[[int], bool],
    pending: PendingCalls,
    client_write: _MessageSink,
) -> str | None:
    """Bridge to ONE backend until it ends; the CAUSE, or None if unrecoverable.

    ``connect`` sets the ``armed`` event it is handed once the backend has
    genuinely answered an ``initialize``; ``watch`` (the F-820 watchdog) is held
    back until then, so a replacement's own cold start can never be condemned by
    the monitor that was watching its predecessor.

    ``armed`` is also what separates the two ways the bridge leg can end. Ended
    while armed, this backend was demonstrably serving us a moment ago, so its
    leg breaking is an incident to confirm (F-843). Ended BEFORE it — readiness
    never came — nothing was ever there to lose, and this answers ``None``.

    **``None`` is no longer "fail honestly and stop"** (F-889 (c)). It used to
    be: a proxy whose backend never booted returned, and the process exited. That
    was the last door the exit had, and an ordinary one — a backend slower than
    ``BACKEND_READY_TIMEOUT`` under herd load is the outage reached by the other
    route. ``drive`` maps it to :data:`NEVER_READY_CAUSE` and retries like every
    other ending; what this function still owes is the DISTINCTION, so the report
    can say a backend was never there rather than implying one died.

    The client's exit passes through here only by never being reached: a client
    that goes away cancels this task group from OUTSIDE, and that cancellation
    unwinds through the ``async with`` below rather than producing a verdict.
    """
    import anyio

    armed = anyio.Event()
    verdict: dict[str, str | None] = {"cause": None}
    async with anyio.create_task_group() as generation:

        async def bridge() -> None:
            try:
                await connect(url, replay_msg, armed)
            except Exception:
                _logger.warning("backend connection lost", exc_info=True)
            finally:
                # F-843: the fast witness. Claim the verdict only if the monitor
                # has not already reached its own — when the watchdog condemns,
                # THIS is the cancellation it just fired, not an independent
                # death — and only once the backend had genuinely served us.
                if verdict["cause"] is None and armed.is_set():
                    verdict["cause"] = _BRIDGE_ENDED
                generation.cancel_scope.cancel()

        async def monitor() -> None:
            await armed.wait()
            live_since = time.monotonic()
            await watch(port)
            # ``watch`` returns for exactly one reason (F-820's strikes plus the
            # identity+readiness confirmation), so this IS the condemnation. The
            # elapsed time dates the verdict against the backend's own logs: how
            # long it had been serving this proxy before the strikes concluded.
            _report(
                CONDEMNED_EVENT,
                port=port,
                cause=WATCHDOG_CAUSE,
                strike_seconds=round(time.monotonic() - live_since, 1),
            )
            verdict["cause"] = WATCHDOG_CAUSE
            generation.cancel_scope.cancel()

        generation.start_soon(bridge)
        generation.start_soon(monitor)

    # Unconditional and FIRST: whatever the verdict turns out to be, the calls
    # this backend was holding are already unanswerable, and the client is owed
    # its errors before anything slower than that runs.
    await pending.fail_all(client_write, port, verdict["cause"])
    if verdict["cause"] == _BRIDGE_ENDED:
        if pending.session_was_lost:
            # F-959: the bridge ended itself because the backend refused this
            # session. It answered, so there is no death to confirm.
            _logger.warning(
                "backend on port %d no longer knows this session; "
                "re-initializing and resending the refused call(s) once",
                port,
            )
            return SESSION_LOST_CAUSE
        return await _confirm_bridge_verdict(port, confirm_alive=confirm_alive)
    return verdict["cause"]


async def drive(  # noqa: PLR0913  PERMANENT(function interface)
    *,
    port: int,
    url_for: Callable[[int], str],
    connect: Callable[..., Awaitable[None]],
    watch: Callable[..., Awaitable[None]],
    confirm_alive: Callable[[int], bool],
    replay: Callable[[], object],
    pending: PendingCalls,
    client_write: _MessageSink,
    ensure_running: Callable[[int], int | None],
    await_ready: Callable[..., Awaitable[bool]],
) -> None:
    """Own the proxy's backend leg across backend GENERATIONS — forever.

    One iteration per backend. EVERY ending is an incident with a ``cause``, and
    every cause heals; ``replay()`` yields the client's original ``initialize``
    AND its ``notifications/initialized`` (F-959) so the next generation opens
    with a real handshake and its own fresh ``mcp-session-id``. Without the
    second message, the SDK client never opened that session's standing event
    stream. F-862's sweep reaps a session that has none and has been quiet for
    five minutes, and from then on every call answered "Session terminated".
    :data:`SESSION_LOST_CAUSE` is that answer, and it heals like any other
    cause: ``ensure_running`` hands back the live backend and the next
    generation re-initializes.

    **It does not return** (F-889 (c)). When a recovery runs out of allowance —
    ``heal_backend`` gave up, or ``MAX_CONSECUTIVE_HEALS`` deaths came back to
    back — this backs off and tries again, for as long as the client's stdio
    pipe is open. It used to return, and ``singleton._proxy_streams`` read that
    as "tear down for reconnect": the proxy process exited and every Claude Code
    session on the machine saw "Connection closed", for a backend that was
    answering in 227 ms. The ONE exit is the client's own: ``pump_client``'s EOF
    cancels this task group from OUTSIDE, and that cancellation unwinds through
    ``_one_generation``'s ``async with`` rather than producing a verdict here.

    The cause never branches the recovery, and that is deliberate: healing IS
    ``ensure_running``, which reuses a live same-identity backend and spawns only
    when there is none, so "the backend is gone" and "only our connection to it
    is gone" already have one correct answer between them. The cause is carried
    so the reports can tell the two incidents apart (F-827), and it is counted
    against the SAME flap budget, because a connection that keeps breaking is a
    proxy pretending to be alive exactly as much as a backend that keeps dying.

    ``generation`` exists only to be reported (F-827): a heal is far easier to
    read as "the 3rd backend under this proxy" than as a port number, and the
    backoff reports carry it too, so an unreachable line says how much recovery
    preceded it. Nothing in the loop's decisions reads it.
    """
    from stealth_chrome_devtools_mcp.embedded import backend_exit

    waited_on: dict[str, int | None] = {"port": None}

    def note_port(port: int | None) -> None:
        """``heal_backend`` reports each port it is about to wait on (None: none)."""
        waited_on["port"] = port

    current: int = port
    resend: object = None
    streak = 0
    generation = 1
    attempt = 0
    while True:
        started = time.monotonic()
        # A generation that never became READY answers None. That used to be the
        # one ending that was not an incident, and so the last door the exit had.
        cause = (
            await _one_generation(
                url=url_for(current),
                replay_msg=resend,
                port=current,
                connect=connect,
                watch=watch,
                confirm_alive=confirm_alive,
                pending=pending,
                client_write=client_write,
            )
            or NEVER_READY_CAUSE
        )
        if time.monotonic() - started >= HEAL_STREAK_RESET_SECONDS:
            streak = 0  # that generation was a real working session
        streak += 1
        healed = None
        if streak > MAX_CONSECUTIVE_HEALS:
            _logger.error(
                "backend lost %d times in a row (%s); backing off", streak, cause
            )
        else:
            healed = await heal_backend(
                current,
                ensure_running=ensure_running,
                await_ready=await_ready,
                url_for=url_for,
                on_port=note_port,
            )
        episode_started = time.monotonic()
        while healed is None:
            # The one wait. Whichever allowance ran out, the remedy is the same
            # — stop hammering, stay connected, ask again — so there is one loop
            # and a ``reason``, not two shapes of giving up.
            attempt += 1
            delay = _retry_delay(attempt)
            # The durable log keeps EVERY attempt — it is a local file nobody
            # pays for, and a retry series climbing toward the cap is exactly
            # what a post-mortem reads. Sentry gets the episode, not the series.
            _logger.error(
                "no backend for port %d; retrying in %.1fs (attempt %d)",
                current,
                delay,
                attempt,
            )
            hint = backend_probe.cure_for(url_for(current))
            if hint is not None and attempt == 1:
                _logger.error("the backend on port %d is up: %s", current, hint)
            if attempt == 1:
                _unreachable(
                    port=current,
                    generation=generation,
                    reason=(
                        "flapping" if streak > MAX_CONSECUTIVE_HEALS else "unhealable"
                    ),
                    streak=streak,
                    delay=delay,
                    hint=hint,
                )
            # Only an exit of the port the last heal actually waited on: a verdict
            # naming P while the heal moved to P2 says nothing about what P2 is doing.
            exited = backend_exit.latest()
            refusal = None
            if (
                exited is not None
                and exited.port is not None
                and exited.port == waited_on["port"]
            ):
                refusal = exited.describe()
            if refusal is None:
                # T-23694: a listener that could not prove itself on the port the
                # last heal waited on is answered with its own sentence, which names
                # the cure; the token was never sent to it.
                refusal = backend_trust.refusal_for(
                    url_for(waited_on["port"] or current)
                )
            await pending.wait_refusing(client_write, delay, refusal)
            # The wait IS the flap remedy, so the streak has been served.
            streak = 0
            healed = await heal_backend(
                current,
                ensure_running=ensure_running,
                await_ready=await_ready,
                url_for=url_for,
                on_port=note_port,
            )
        if attempt:
            # The episode closed. Without this point every outage that recovered
            # is indistinguishable in the data from one still running.
            _report(
                REACHABLE_EVENT,
                level="info",
                port=healed,
                generation=generation,
                attempts=attempt,
                outage_seconds=round(time.monotonic() - episode_started, 1),
            )
        attempt = 0
        generation += 1
        # The recovery the user never saw. Reported at INFO because it is the
        # denominator: a teardown means little without how often healing WORKED.
        _report(
            HEALED_EVENT,
            level="info",
            old_port=current,
            new_port=healed,
            generation=generation,
            consecutive_heals=streak,
            cause=cause,
        )
        current, resend = healed, replay()
