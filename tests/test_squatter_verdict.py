"""T-24097 - a program that is not this user's backend, on a backend's port, is named.

Since T-23694 a client sends the bearer token only to a listener that has proved itself,
but the probes IGNORED a refusal of that proof and went on asking the listener, without
the token, whether it was ready. So a program on the recorded port that answered 200 to
everything was reported ALIVE (the proxy then settled into refuse-and-back-off on that
port instead of moving to a new one), and one that spoke garbage or reset the connection
made the readiness wait run its whole deadline and end with the generic "did not become
ready", which says nothing of who was there.

What is pinned, each against a REAL loopback listener from ``fakes_listeners``:

* the verdict a probe and a heartbeat reach for each kind of listener (the table):
  a listener that ANSWERED the proof with something that is not this user's proof and is
  not our backend refusing us is a ``stranger``; a listener that is slow, silent, drops
  the connection, or is a backend from before the proof route, keeps the verdict it had;
* a slow backend of ours is never called a stranger, however short the budget, and a
  backend that holds another secret than this shell's (a token rotated under it) is the
  alive-and-refusing-us it was (T-6550);
* the readiness wait names a listener that is not a backend of ours, and ends on one
  that spoke garbage after its grace instead of at its deadline;
* the reuse gate and the port picker move the proxy off that port, and nothing is ever
  terminated for it (a stranger keeps serving);
* eviction says what it did.

No token is sent to any of them, in any test.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time

import psutil
import pytest

from fakes import (
    RawListener,
    answers_200_to_everything,
    backend_like,
    never_answers,
    older_backend,
    resets_the_connection,
    speaks_garbage,
)
from stealth_chrome_devtools_mcp.embedded import (
    backend_eviction,
    backend_probe,
    backend_trust,
    singleton,
)
from stealth_chrome_devtools_mcp.embedded import backend_token as bt

TOKEN, SECRET = "t" * 43, "s" * 43


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    monkeypatch.setattr(bt, "read", lambda path=None: TOKEN)
    monkeypatch.setattr(bt, "read_proof", lambda path=None: SECRET)
    for module_state in (
        backend_trust._vouched,
        backend_trust._refused,
        backend_trust._dropped,
    ):
        module_state.clear()
    backend_probe._unauthorized_since.clear()
    yield
    backend_trust._vouched.clear()
    backend_trust._refused.clear()
    backend_trust._dropped.clear()
    backend_probe._unauthorized_since.clear()


@pytest.fixture
def listen():
    made: list[RawListener] = []

    def make(behave) -> RawListener:
        made.append(RawListener(behave))
        return made[-1]

    yield make
    for one in made:
        one.close()


# kind -> (how it answers, the verdict a probe reaches, the verdict a heartbeat reaches)
KINDS = {
    "a stranger that answers 200 to everything": (
        answers_200_to_everything,
        "stranger",
        "stranger",
    ),
    "a listener that speaks garbage": (speaks_garbage, "dead", "dead"),
    "a listener that resets the connection": (resets_the_connection, "dead", "dead"),
    "a listener that accepts and never answers": (never_answers, "dead", "dead"),
    "a backend of this release": (backend_like(SECRET, TOKEN), "alive", "alive"),
    "a backend holding another secret than this shell's": (
        backend_like("x" * 43, TOKEN),
        "unauthorized",
        "unauthorized",
    ),
    "a backend from before the token (2.1.39)": (
        older_backend(enforces_token=False),
        "alive",
        "alive",
    ),
    "a backend from before the proof (2.1.40 to 2.1.70)": (
        older_backend(enforces_token=True, token=TOKEN),
        "unauthorized",
        "unauthorized",
    ),
}


@pytest.mark.parametrize("kind", KINDS)
def test_the_verdict_a_probe_reaches_for_each_kind_of_listener(listen, kind):
    behave, verdict, _ = KINDS[kind]
    seat = listen(behave)
    started = time.monotonic()
    assert backend_probe.probe(seat.url, 1.5) == verdict
    assert time.monotonic() - started < 6.0  # every wait is bounded
    if "backend of this release" not in kind:
        assert seat.tokens == []  # no listener but one that proved itself is sent it


@pytest.mark.parametrize("kind", KINDS)
def test_the_verdict_a_heartbeat_reaches_for_each_kind_of_listener(listen, kind):
    behave, _, verdict = KINDS[kind]
    seat = listen(behave)
    beat = backend_probe.Heartbeat(seat.url)
    try:
        assert beat.verdict(1.5) == verdict
        assert beat.alive(1.5) == (verdict in ("alive", "unauthorized"))
    finally:
        beat.close()
    if "backend of this release" not in kind:
        assert seat.tokens == []


def test_a_stranger_is_not_ready_whatever_it_answers_the_initialize(listen):
    seat = listen(answers_200_to_everything)
    assert backend_probe.ready(seat.url, 1.5) is False
    assert backend_probe.refused(seat.url, 1.5) is False
    assert seat.tokens == []


def test_the_reuse_gate_is_told_a_stranger_will_not_become_a_backend(listen):
    """``refusal`` is what the gate does with the answer its probe just got: for a
    stranger, stop waiting for it (``False``) at once; for our backend refusing us, as
    before, reuse it."""
    stranger = listen(answers_200_to_everything)
    assert backend_probe.probe(stranger.url, 1.5) == "stranger"
    assert backend_probe.refusal(stranger.url, ours=lambda: True) is False
    refusing = listen(backend_like("x" * 43, TOKEN))
    assert backend_probe.probe(refusing.url, 1.5) == "unauthorized"
    assert backend_probe.refusal(refusing.url, ours=lambda: True) is True


# ------------------------------------------------ a slow backend of ours is never a stranger


def test_a_backend_that_is_only_slow_to_prove_itself_is_never_a_stranger(listen):
    """The hard case (a healthy backend at 100% CPU answers slowly, and was once
    condemned for it): a proof that does not finish in the budget is a timeout, not an
    answer, so it is no verdict about whose listener this is. With a budget that
    allows the answer it is alive."""
    seat = listen(backend_like(SECRET, TOKEN, proof_delay=1.2))
    assert backend_probe.probe(seat.url, 0.4) == "dead"  # the budget ran out
    sentence = backend_trust.refusal_for(seat.url)
    assert sentence and "too slowly" in sentence
    assert not backend_trust.is_stranger(sentence)
    beat = backend_probe.Heartbeat(seat.url)
    try:
        assert beat.verdict(0.4) == "dead"
        assert beat.verdict(5.0) == "alive"
    finally:
        beat.close()
    assert backend_probe.probe(seat.url, 5.0) == "alive"
    assert backend_trust.refusal_for(seat.url) is None  # it proved itself in the end
    # and the token went only after a proof each time
    first_token = next(i for i, r in enumerate(seat.seen) if r.authorization)
    assert any(r.path.startswith(bt.PROOF_PATH) for r in seat.seen[:first_token])


def test_the_readiness_wait_keeps_waiting_for_a_slow_backend_of_ours(listen, caplog):
    caplog.set_level(logging.INFO)
    seat = listen(backend_like(SECRET, TOKEN, proof_delay=1.0))
    assert asyncio.run(backend_probe.await_ready(seat.url, 20.0)) is True
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


# ------------------------------------------------ the readiness wait names who answered


def _errors(caplog) -> str:
    return "\n".join(r.getMessage() for r in caplog.records if r.levelno >= 40)


def test_the_readiness_wait_names_a_stranger_that_answers_200(listen, caplog):
    seat = listen(answers_200_to_everything)
    started = time.monotonic()
    assert asyncio.run(backend_probe.await_ready(seat.url, 30.0)) is False
    assert time.monotonic() - started < 12.0  # after its grace, not at its deadline
    said = _errors(caplog)
    assert f"port {seat.port}" in said and "not this user's" in said
    assert "`stealthy restart`" in said
    assert seat.tokens == []


def test_the_readiness_wait_names_a_listener_that_speaks_garbage_and_stops(
    listen, caplog
):
    seat = listen(speaks_garbage)
    started = time.monotonic()
    assert asyncio.run(backend_probe.await_ready(seat.url, 40.0)) is False
    assert time.monotonic() - started < 15.0  # its grace, not the 40 s deadline
    said = _errors(caplog)
    assert f"port {seat.port}" in said and "not HTTP" in said
    assert "`stealthy restart`" in said


def test_the_readiness_wait_names_a_listener_that_resets_the_connection(listen, caplog):
    """A reset may be a backend dying, so it is no verdict and the wait runs its
    deadline; but it ends by saying what was seen and not with a bare timeout."""
    seat = listen(resets_the_connection)
    started = time.monotonic()
    assert asyncio.run(backend_probe.await_ready(seat.url, 3.0)) is False
    assert 2.5 < time.monotonic() - started < 8.0
    said = _errors(caplog)
    assert f"port {seat.port}" in said
    assert "dropped the connection" in said and "`stealthy restart`" in said
    assert seat.tokens == []


def test_the_readiness_wait_names_a_listener_that_never_answers(listen, caplog):
    """T-26254: a 3 s wait gives its one proof 3 s, less than the proof is entitled to,
    so what it ends naming is that the proof did not finish in the time left (not "too
    slowly", which is the listener's and is pinned below with a budget nothing cut)."""
    seat = listen(never_answers)
    started = time.monotonic()
    assert asyncio.run(backend_probe.await_ready(seat.url, 3.0)) is False
    assert time.monotonic() - started < 8.0
    said = _errors(caplog)
    assert f"port {seat.port}" in said and "did not finish proving itself" in said


def test_a_listener_that_dropped_us_and_then_proves_itself_is_not_refused(listen):
    """What a dropped connection leaves is the sentence ``seen_for`` gives, not a
    standing refusal: the same port, once it holds a backend that proves itself, clears
    it (a backend that was dying, or one that has just been replaced)."""
    ours = backend_like(SECRET, TOKEN)
    state = {"ours": False}

    def behave(conn, request, listener):
        (ours if state["ours"] else resets_the_connection)(conn, request, listener)

    seat = listen(behave)
    assert backend_probe.probe(seat.url, 1.5) == "dead"
    assert "dropped the connection" in (backend_trust.seen_for(seat.url) or "")
    state["ours"] = True
    assert backend_probe.probe(seat.url, 1.5) == "alive"
    assert backend_trust.seen_for(seat.url) is None
    assert backend_trust.refusal_for(seat.url) is None


def test_a_dropped_connection_is_no_refusal_and_leaves_an_older_one_as_it_was(listen):
    """A dying or restarting backend of ours resets the proof too, so a reset is no
    evidence and ``refusal_for``, which the stdio proxy answers queued calls with, does
    not give its sentence (T-24097 review: it did, for a whole retry delay). What an
    earlier check refused with is left alone, and a later refusal replaces the drop."""
    seat = listen(resets_the_connection)
    assert backend_probe.probe(seat.url, 1.5) == "dead"
    assert backend_trust.refusal_for(seat.url) is None
    assert "dropped the connection" in (backend_trust.seen_for(seat.url) or "")

    slow = backend_like(SECRET, TOKEN, proof_delay=1.2)
    state = {"behave": slow}

    def behave(conn, request, listener):
        state["behave"](conn, request, listener)

    other = listen(behave)
    assert backend_probe.probe(other.url, 0.4) == "dead"  # too slow to prove itself
    too_slow = backend_trust.refusal_for(other.url)
    assert too_slow and "too slowly" in too_slow
    state["behave"] = resets_the_connection
    assert backend_probe.probe(other.url, 1.5) == "dead"  # and now a reset
    assert backend_trust.refusal_for(other.url) == too_slow  # left exactly as it was
    assert "dropped the connection" in (backend_trust.seen_for(other.url) or "")
    state["behave"] = slow
    assert backend_probe.probe(other.url, 0.4) == "dead"  # a refusal replaces the drop
    assert backend_trust.seen_for(other.url) == backend_trust.refusal_for(other.url)


# ------------------------------------------------ the proxy moves off the port


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setattr(singleton, "STATE_DIR", tmp_path)
    monkeypatch.setattr(singleton, "PORT_FILE", tmp_path / "server.port")
    monkeypatch.setattr(singleton, "SERVER_STATE_FILE", tmp_path / "server.json")
    monkeypatch.setattr(singleton, "_server_version", lambda: "1.2.1")
    monkeypatch.setattr(singleton, "_source_fingerprint", lambda: "fp-match")
    return tmp_path


def _record(state, port: int) -> None:
    (state / "server.json").write_text(
        json.dumps(
            {
                "port": port,
                "version": "1.2.1",
                "pid": os.getpid(),  # a process that is not one of our backends
                "source_fingerprint": "fp-match",
            }
        )
    )


def test_a_recorded_port_held_by_a_stranger_is_not_reused_and_the_proxy_moves(
    listen, isolated_state, monkeypatch
):
    """The registry names a backend of our identity on a port that a program that
    answers 200 to everything now holds. It used to be reused (and refused when the
    client came to prove it, for ever); now the gate says no, the picker chooses
    another port, and nothing is terminated: the stranger is left serving."""
    stranger = listen(answers_200_to_everything)
    _record(isolated_state, stranger.port)
    assert singleton._same_identity_backend_ready(stranger.port, patience=0.0) is False
    assert singleton._find_running_server() is None
    assert singleton._select_backend_port(stranger.port) != stranger.port
    # nothing is terminated, even by the kill site itself: no process is signalled
    signalled: list[object] = []
    for name in ("terminate", "kill"):
        monkeypatch.setattr(
            psutil.Process, name, lambda self, _n=name: signalled.append((_n, self.pid))
        )
    assert singleton._clear_stale_backend(stranger.port) == []
    assert singleton._terminate_backend(stranger.port) is False
    assert signalled == []
    assert backend_probe.probe(stranger.url, 1.5) == "stranger"  # it still serves
    assert stranger.tokens == []


def test_a_recorded_port_held_by_a_backend_of_ours_that_is_slow_is_kept(
    listen, isolated_state
):
    seat = listen(backend_like(SECRET, TOKEN, proof_delay=3.0))
    _record(isolated_state, seat.port)
    assert singleton._same_identity_backend_ready(seat.port, patience=0.0) is False
    assert backend_trust.is_stranger(backend_trust.refusal_for(seat.url)) is False
    # given the patience the gate has, the same backend is reused
    assert singleton._same_identity_backend_ready(seat.port, patience=15.0) is True


# ------------------------------------------------ eviction says what happened


def test_eviction_says_nothing_was_evicted_when_nothing_of_ours_was_there(caplog):
    caplog.set_level(logging.INFO, logger="stealth.proxy")
    spared = backend_eviction.clear_stale(
        19321,
        reusable=lambda: False,
        protecting=list,
        terminate_backend=lambda: False,
    )
    assert spared == []
    lines = [r for r in caplog.records if r.name == "stealth.proxy"]
    assert not any("evict" in r.getMessage() and r.levelno >= 30 for r in lines)
    said = " ".join(r.getMessage() for r in lines)
    assert "nothing to evict on port 19321" in said
    assert "nothing was terminated" in said


def test_eviction_says_a_backend_was_asked_to_stop_when_one_was_found(caplog):
    caplog.set_level(logging.INFO, logger="stealth.proxy")
    backend_eviction.clear_stale(
        19322,
        reusable=lambda: False,
        protecting=list,
        terminate_backend=lambda: True,
    )
    warned = [
        r.getMessage()
        for r in caplog.records
        if r.name == "stealth.proxy" and r.levelno == logging.WARNING
    ]
    assert any("asked the backend on port 19322 to stop" in m for m in warned)
    assert not any("evicted" in m for m in warned)  # what it did, not how it ended


# ------------------------------------------------ queued calls wait through a reset


def _request_message(request_id: int, method: str, params: dict | None = None):
    from mcp.shared.message import SessionMessage
    from mcp.types import JSONRPCMessage, JSONRPCRequest

    return SessionMessage(
        message=JSONRPCMessage(
            JSONRPCRequest(
                jsonrpc="2.0", id=request_id, method=method, params=params or {}
            )
        )
    )


def test_the_proxy_keeps_a_queued_call_waiting_when_the_listener_resets(
    listen, isolated_state, monkeypatch
):
    """Our own backend, dying or restarting, resets the proof connection too, and a
    reset is no evidence of anything, so the heal that fails on it does not answer the
    client's queued call with a refusal ("could not be shown to be this user's
    backend"): the call waits for the next heal, as it did before T-24097 (whose
    review found the sentence going out for the whole retry delay). Only the readiness
    wait's own ending names the drop."""
    import anyio

    from stealth_chrome_devtools_mcp import observability
    from stealth_chrome_devtools_mcp.embedded import proxy_selfheal

    seat = listen(resets_the_connection)

    async def never_returns(_port, **_kw):
        await anyio.sleep_forever()

    async def short_wait(url, deadline_seconds=1.5):
        return await backend_probe.await_ready(url, 1.5)

    monkeypatch.setattr(observability, "capture_lifecycle", lambda *a, **k: True)
    monkeypatch.setattr(singleton, "ensure_server_running", lambda *a, **k: seat.port)
    monkeypatch.setattr(singleton, "_same_identity_backend_ready", lambda _p: False)
    monkeypatch.setattr(singleton, "_watch_backend_liveness", never_returns)
    monkeypatch.setattr(singleton, "_await_backend_http", short_wait)
    monkeypatch.setattr(proxy_selfheal, "HEAL_BACKOFF_SECONDS", 0.01)
    monkeypatch.setattr(proxy_selfheal, "RETRY_BASE_SECONDS", 0.5)
    monkeypatch.setattr(proxy_selfheal, "RETRY_MAX_SECONDS", 0.5)

    async def run() -> list[str]:
        """Every error the client is sent in the window, as text."""
        c2p_tx, c2p_rx = anyio.create_memory_object_stream(50)
        p2c_tx, p2c_rx = anyio.create_memory_object_stream(50)
        errors: list[str] = []
        async with anyio.create_task_group() as tg:
            tg.start_soon(singleton._proxy_streams, c2p_rx, p2c_tx, seat.port)
            await c2p_tx.send(
                _request_message(
                    1,
                    "initialize",
                    {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "t", "version": "1"},
                    },
                )
            )
            await c2p_tx.send(
                _request_message(2, "tools/call", {"name": "list_instances"})
            )
            with anyio.move_on_after(9):  # several heals' worth, bounded
                while True:
                    inner = (await p2c_rx.receive()).message.root
                    error = getattr(inner, "error", None)
                    if error is not None:
                        errors.append(error.message)
            tg.cancel_scope.cancel()
        return errors

    errors = asyncio.run(run())
    assert not [e for e in errors if "could not be shown" in e], errors
    assert not [e for e in errors if "too slowly" in e], errors
    assert seat.tokens == []
    assert "dropped the connection" in (backend_trust.seen_for(seat.url) or "")


# ------------------------------------- the last sliver of the wait is not an attempt


def _wait_on_a_clock_that_only_the_wait_moves(
    monkeypatch, deadline: float, cost: float
) -> tuple[bool, list[float], float]:
    """``await_ready(deadline)`` over a listener whose every proof is dropped without
    an answer and costs ``cost`` s: the clock, the sleeps and the proof budget it is
    given are all the test's, so what the wait does with the end of its deadline does
    not depend on how loaded the machine is. Returns the verdict, each proof's
    budget and the clock's reading when the wait returned."""
    import anyio

    now = [0.0]

    class _Clock:
        @staticmethod
        def monotonic() -> float:
            return now[0]

    async def sleep(seconds: float) -> None:
        now[0] += seconds

    budgets: list[float] = []

    async def dropped(
        _url, _who=None, budget_seconds=bt.PROOF_SECONDS, cut_short=False
    ):
        import httpx

        budgets.append(budget_seconds)
        assert cut_short == (budget_seconds < bt.PROOF_SECONDS)
        now[0] += cost
        raise httpx.ReadError("dropped without an answer")

    monkeypatch.setattr(backend_probe, "time", _Clock)
    monkeypatch.setattr(anyio, "sleep", sleep)
    monkeypatch.setattr(backend_trust, "avouch", dropped)
    ready = asyncio.run(backend_probe.await_ready("http://127.0.0.1:1/mcp/", deadline))
    return ready, budgets, now[0]


@pytest.mark.parametrize(
    "cost",
    [
        0.03,
        # each attempt costing this much leaves the last one 0.0118611 s of the
        # deadline, the budget in the CI failure of 2026-12-08: a proof that cannot
        # finish, timing out as "answered too slowly" over the drop it had seen
        (0.18125 - 0.0118611) / 5,
    ],
)
def test_no_proof_is_started_with_a_sliver_of_the_deadline_to_finish_in(
    monkeypatch, cost
):
    """T-26229: ``await_ready`` gave every attempt ``min(10 s, what is left)``, so the
    attempt that happened to start just before the deadline got a few milliseconds, less
    than a loopback exchange takes on a loaded machine. It then timed out on a listener
    that had only been dropping the connection, ``vouch`` recorded "answered too slowly
    to prove itself (the proof did not finish in 0.0118611 s)" in place of the drop
    (``seen_for``), and the wait ended naming that."""
    ready, budgets, ended = _wait_on_a_clock_that_only_the_wait_moves(
        monkeypatch, deadline=1.5, cost=cost
    )
    assert ready is False
    assert len(budgets) > 3, budgets  # it polled; it did not give up at once
    assert min(budgets) >= backend_probe._POLL_MIN_ATTEMPT_SECONDS, budgets
    # ...and starting no last proof is not returning early: a wait is its deadline
    # (Linux CI, PR #479: 1.37 s of a 1.5 s wait on a port nothing listened on)
    assert ended >= 1.5, ended


def test_a_deadline_shorter_than_one_attempt_still_gets_its_one_attempt(monkeypatch):
    """The floor is for the attempts after the first: a caller that asks for a short wait
    gets the proof it asked for, with the whole of its budget (nothing about a short
    ``patience`` changes)."""
    ready, budgets, _ended = _wait_on_a_clock_that_only_the_wait_moves(
        monkeypatch, deadline=0.05, cost=0.0
    )
    assert ready is False
    assert budgets == [0.05]


def test_a_timeout_on_a_budget_cut_short_does_not_replace_the_drop_it_followed(listen):
    """T-26229: the readiness wait gives its last poll what is left of its deadline. A
    proof that cannot finish in that is no evidence about the listener, and recording
    "too slowly" for it replaced the drop the listener had been seen making and sent
    that to the client's queued calls (``refusal_for``) on every later heal. The same
    timeout of a budget nobody cut short is still the listener's."""
    import httpx

    state = {"behave": resets_the_connection}

    def behave(conn, request, listener):
        state["behave"](conn, request, listener)

    seat = listen(behave)
    assert backend_probe.probe(seat.url, 1.5) == "dead"
    dropped = backend_trust.seen_for(seat.url)
    assert "dropped the connection" in (dropped or "")
    state["behave"] = never_answers
    with pytest.raises(httpx.TimeoutException):
        backend_trust.vouch_url(seat.url, seconds=0.05, cut_short=True)
    assert backend_trust.seen_for(seat.url) == dropped
    assert backend_trust.refusal_for(seat.url) is None
    with pytest.raises(httpx.TimeoutException):
        backend_trust.vouch_url(seat.url, seconds=0.05)  # nobody cut it short
    assert "too slowly" in (backend_trust.refusal_for(seat.url) or "")


# --------------------------- a listener that is only LATE is not a listener that is slow


_LATE = "did not finish proving itself"


def test_a_timeout_on_a_budget_cut_short_is_logged_but_is_no_refusal_of_the_listener(
    listen,
):
    """T-26254 (found by reading, not reproduced under load): for most of a heal nothing
    listens, the backend binds in its last seconds, and its proof then runs on a budget
    the wait's deadline cut below ``PROOF_SECONDS``. That listener was LATE, not slow: it
    never had a whole proof budget. ``vouch`` recorded "answered too slowly" for it in
    ``refusal_for``, and the proxy answered the client's queued calls with that (and the
    CLI raised it), telling them to ``stealthy restart``. It is seen (``seen_for``, which
    the wait ends by naming) and it is not a refusal."""
    import httpx

    seat = listen(never_answers)
    with pytest.raises(httpx.TimeoutException):
        backend_trust.vouch_url(seat.url, seconds=0.05, cut_short=True)
    assert backend_trust.refusal_for(seat.url) is None
    seen = backend_trust.seen_for(seat.url) or ""
    assert _LATE in seen and f"port {seat.port}" in seen, seen
    assert "too slowly" not in seen and "`stealthy restart`" not in seen
    assert seat.tokens == []


def test_the_same_timeout_on_a_budget_nobody_cut_short_is_still_the_listeners(listen):
    """The unchanged half: ``probe(url, 0.4)`` (a heartbeat or watchdog that chose its own
    short budget) and a poll that had its whole budget record "too slowly" as before."""
    import httpx

    seat = listen(never_answers)
    with pytest.raises(httpx.TimeoutException):
        backend_trust.vouch_url(seat.url, seconds=0.05)
    assert "too slowly" in (backend_trust.refusal_for(seat.url) or "")
    assert backend_probe.probe(listen(never_answers).url, 0.4) == "dead"


def test_a_cut_short_timeout_leaves_a_full_budget_refusal_as_it_was(listen):
    """A proof that had its whole budget and did not finish is the listener's word; a
    later poll the deadline cut short, timing out too, is no better evidence and must
    not write its own number over it."""
    import httpx

    seat = listen(never_answers)
    with pytest.raises(httpx.TimeoutException):
        backend_trust.vouch_url(seat.url, seconds=0.05)
    too_slow = backend_trust.refusal_for(seat.url)
    assert too_slow and "too slowly" in too_slow
    with pytest.raises(httpx.TimeoutException):
        backend_trust.vouch_url(seat.url, seconds=0.02, cut_short=True)
    assert backend_trust.refusal_for(seat.url) == too_slow
    assert backend_trust.seen_for(seat.url) == too_slow


def test_a_cut_short_timeout_after_a_late_one_leaves_the_first_sentence(listen):
    import httpx

    seat = listen(never_answers)
    for seconds in (0.05, 0.02):
        with pytest.raises(httpx.TimeoutException):
            backend_trust.vouch_url(seat.url, seconds=seconds, cut_short=True)
        assert _LATE in (backend_trust.seen_for(seat.url) or "")
    assert "0.05" in (backend_trust.seen_for(seat.url) or "")
    assert backend_trust.refusal_for(seat.url) is None


def test_a_late_listener_that_then_proves_itself_leaves_nothing_seen(listen):
    """It was late, it is up: the note goes with the first proof that holds."""
    import httpx

    state = {"behave": never_answers}

    def behave(conn, request, listener):
        state["behave"](conn, request, listener)

    seat = listen(behave)
    with pytest.raises(httpx.TimeoutException):
        backend_trust.vouch_url(seat.url, seconds=0.05, cut_short=True)
    assert _LATE in (backend_trust.seen_for(seat.url) or "")
    state["behave"] = backend_like(SECRET, TOKEN)
    assert backend_probe.probe(seat.url, 5.0) == "alive"
    assert backend_trust.seen_for(seat.url) is None
    assert backend_trust.refusal_for(seat.url) is None


def test_a_full_budget_poll_in_the_readiness_wait_still_ends_naming_too_slowly(
    listen, caplog, monkeypatch
):
    """The pin that ``test_the_readiness_wait_names_a_listener_that_never_answers`` was:
    with a proof budget that fits inside the wait (here 0.5 s, made the whole budget so
    the test is quick) nothing cut the poll short, so the listener is the slow one and
    the wait says so, as a refusal."""
    monkeypatch.setattr(bt, "PROOF_SECONDS", 0.5)
    monkeypatch.setattr(backend_probe, "_POLL_ATTEMPT_SECONDS", 0.5)
    seat = listen(never_answers)
    assert asyncio.run(backend_probe.await_ready(seat.url, 2.0)) is False
    said = _errors(caplog)
    assert f"port {seat.port}" in said and "too slowly" in said
    assert "too slowly" in (backend_trust.refusal_for(seat.url) or "")


def test_the_wait_a_late_bind_ends_names_it_and_refuses_nothing(listen, caplog):
    """The deadline cut the only poll short (3 s is less than a proof is given): the wait
    still ends by saying what it saw, in words that do not call the listener slow or ask
    for a restart, and nothing is left for the proxy or the CLI to answer with."""
    seat = listen(never_answers)
    assert asyncio.run(backend_probe.await_ready(seat.url, 3.0)) is False
    said = _errors(caplog)
    assert f"port {seat.port}" in said and _LATE in said
    assert "too slowly" not in said and "`stealthy restart`" not in said
    assert backend_trust.refusal_for(seat.url) is None


def test_the_cli_is_not_told_to_restart_a_backend_that_was_only_late(
    listen, monkeypatch
):
    """``cli_call.await_ready`` raises ``refusal_for``'s sentence when there is one. A
    late bind leaves none, so what it raises is its own plain "did not become ready"."""
    from stealth_chrome_devtools_mcp import cli_call

    seat = listen(never_answers)

    async def short_wait(url, deadline_seconds=1.0):
        return await backend_probe.await_ready(url, 1.0)

    monkeypatch.setattr(singleton, "_await_backend_http", short_wait)
    with pytest.raises(cli_call.NoBackendError) as raised:
        asyncio.run(cli_call.await_ready(seat.url))
    assert "did not become ready" in str(raised.value)
    assert "too slowly" not in str(raised.value)
    assert "stealthy restart" not in str(raised.value)


def test_the_proxy_does_not_refuse_a_queued_call_for_a_listener_that_was_only_late(
    listen, isolated_state, monkeypatch
):
    """The heal waits on a listener whose every proof the deadline cuts short; it ends,
    the proxy waits its retry delay and heals again, and the call that was queued is
    never answered with "answered too slowly ... `stealthy restart`". (Every heal here
    is 1 s, so none gets a full proof budget: this shows only that no refusal is sent.)"""
    import anyio

    from stealth_chrome_devtools_mcp import observability
    from stealth_chrome_devtools_mcp.embedded import proxy_selfheal

    seat = listen(never_answers)

    async def never_returns(_port, **_kw):
        await anyio.sleep_forever()

    async def short_wait(url, deadline_seconds=1.0):
        return await backend_probe.await_ready(url, 1.0)

    monkeypatch.setattr(observability, "capture_lifecycle", lambda *a, **k: True)
    monkeypatch.setattr(singleton, "ensure_server_running", lambda *a, **k: seat.port)
    monkeypatch.setattr(singleton, "_same_identity_backend_ready", lambda _p: False)
    monkeypatch.setattr(singleton, "_watch_backend_liveness", never_returns)
    monkeypatch.setattr(singleton, "_await_backend_http", short_wait)
    monkeypatch.setattr(proxy_selfheal, "HEAL_BACKOFF_SECONDS", 0.01)
    monkeypatch.setattr(proxy_selfheal, "RETRY_BASE_SECONDS", 0.5)
    monkeypatch.setattr(proxy_selfheal, "RETRY_MAX_SECONDS", 0.5)

    async def run() -> list[str]:
        c2p_tx, c2p_rx = anyio.create_memory_object_stream(50)
        p2c_tx, p2c_rx = anyio.create_memory_object_stream(50)
        errors: list[str] = []
        async with anyio.create_task_group() as tg:
            tg.start_soon(singleton._proxy_streams, c2p_rx, p2c_tx, seat.port)
            await c2p_tx.send(
                _request_message(
                    1,
                    "initialize",
                    {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "t", "version": "1"},
                    },
                )
            )
            await c2p_tx.send(
                _request_message(2, "tools/call", {"name": "list_instances"})
            )
            with anyio.move_on_after(6):  # several heals' worth, bounded
                while True:
                    inner = (await p2c_rx.receive()).message.root
                    error = getattr(inner, "error", None)
                    if error is not None:
                        errors.append(error.message)
            tg.cancel_scope.cancel()
        return errors

    errors = asyncio.run(run())
    assert not [e for e in errors if "too slowly" in e], errors
    assert not [e for e in errors if "stealthy restart" in e], errors
    assert backend_trust.refusal_for(seat.url) is None
    assert _LATE in (backend_trust.seen_for(seat.url) or "")
    assert seat.tokens == []
