"""T-23694 - the bearer token goes to a listener that has proved itself, and to no other.

The vault key and passwords were already sent only after the listener proof
(``backend_token.prove``). The bearer token was not: the readiness probes, the
heartbeat, the stdio proxy, ``stealthy call`` and the later calls and polls of
``stealthy login try`` sent it to a RECORDED port before anything had shown who answers
there, so a local process that bound a dead recorded port collected a token that grants
full MCP and vault-route access to the live backend.

What is pinned, each against a real loopback listener that records the ``Authorization``
header of every request it is sent (the squatter) and, for the other half, one that
answers the proof with the real ``BearerTokenMiddleware`` (the backend):

* for EACH of the five paths a squatter is sent no token and the caller is told why, in
  the proof's own sentence, which names ``stealthy restart``;
* a backend that proves itself is sent the token, and is proved ONCE across calls, and
  again when the port or the process behind it changes;
* a backend of an older release (no proof route, 404) is sent the token only when the
  operating system says the recorded pid owns the port and runs this package, with one
  warning; otherwise it is refused with a sentence naming the port, the pid and the cure;
* the stdio proxy answers a call with that sentence instead of waiting.

``backend_trust`` is imported inside the tests that name it, so that against the code
before this change they FAIL on the missing behaviour instead of all erroring at import.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import http.server
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

import anyio
import httpx
import psutil
import pytest
from psutil._ntuples import addr, pconn

from stealth_chrome_devtools_mcp import (
    cli_call,
    cli_login,
    cli_login_fleet,
    cli_login_try,
)
from stealth_chrome_devtools_mcp.embedded import (
    backend_client,
    backend_probe,
    backend_registry,
    proxy_selfheal,
    singleton,
)
from stealth_chrome_devtools_mcp.embedded import backend_token as bt

TOKEN, SECRET = "t" * 43, "s" * 43
PACKAGE_CMDLINE = ["python", "-m", "stealth_chrome_devtools_mcp", "--transport", "http"]
BEARER = f"Bearer {TOKEN}"


@pytest.fixture(autouse=True)
def _world(monkeypatch, tmp_path):
    """The secrets, an empty backend registry under ``tmp_path`` and no remembered
    listener, so no node reads ``~/.stealth-mcp`` or another node's proof."""
    monkeypatch.setattr(bt, "read", lambda path=None: TOKEN)
    monkeypatch.setattr(bt, "read_proof", lambda path=None: SECRET)
    monkeypatch.setattr(backend_registry, "SERVER_STATE_FILE", tmp_path / "server.json")
    _forget_every_listener()
    yield
    _forget_every_listener()


def _forget_every_listener() -> None:
    try:
        from stealth_chrome_devtools_mcp.embedded import backend_trust
    except ImportError:  # the code before T-23694: nothing is remembered
        return
    backend_trust._vouched.clear()
    backend_trust._refused.clear()


# --------------------------------------------------------------------------- listeners


@dataclass
class Seen:
    method: str
    path: str
    authorization: str | None


@dataclass
class Listener:
    """A real loopback listener that records every request and answers by ``answer``
    (``(method, path, body, port, authorization) -> (status, headers, body)``)."""

    answer: object
    seen: list[Seen] = field(default_factory=list)

    def __post_init__(self) -> None:
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _handle(self):
                size = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(size) if size else b""
                auth = self.headers.get("Authorization")
                outer.seen.append(Seen(self.command, self.path, auth))
                status, headers, payload = outer.answer(
                    self.command, self.path, body, outer.port, auth
                )
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):  # noqa: N802  stdlib override, PERMANENT(interface)
                self._handle()

            def do_POST(self):  # noqa: N802  stdlib override, PERMANENT(interface)
                self._handle()

            def do_DELETE(self):  # noqa: N802  stdlib override, PERMANENT(interface)
                self._handle()

            def log_message(self, *args):
                return

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp/"

    @property
    def tokens(self) -> list[Seen]:
        """The requests that carried a bearer token."""
        return [s for s in self.seen if s.authorization]

    @property
    def proofs(self) -> list[Seen]:
        return [s for s in self.seen if s.path.startswith(bt.PROOF_PATH)]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def listeners():
    made: list[Listener] = []

    def make(answer) -> Listener:
        made.append(Listener(answer))
        return made[-1]

    yield make
    for one in made:
        one.close()


def _proof_from_the_real_middleware(path: str, port: int):
    """What ``BearerTokenMiddleware`` answers ``GET <proof path>`` on a socket bound to
    ``port``: ``(status, body)``."""

    async def never(scope, receive, send):
        raise AssertionError("the proof route is answered by the middleware")

    scope = {
        "type": "http",
        "method": "GET",
        "path": bt.PROOF_PATH,
        "query_string": path.split("?", 1)[1].encode("ascii"),
        "headers": [],
        "server": ("127.0.0.1", port),
    }
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request"}

    asyncio.run(
        bt.BearerTokenMiddleware(never, token=TOKEN, proof=SECRET)(scope, receive, send)
    )
    return sent[0]["status"], sent[1]["body"]


def _json(payload: object) -> bytes:
    return json.dumps(payload).encode()


class Backend:
    """The answer function of a backend of THIS release: it proves itself with the real
    middleware, enforces the bearer token, and speaks enough MCP for the real SDK
    client to call a tool. ``tool_calls`` counts the calls it ran."""

    UNAUTHORIZED = (
        401,
        {"Content-Type": "application/json", "WWW-Authenticate": bt.SCHEME},
        bt.UNAUTHORIZED_BODY,
    )

    def __init__(self) -> None:
        self.tool_calls = 0
        self.legacy = (
            False  # True: no proof route (404), as a backend of an old release
        )

    def __call__(self, method, path, body, port, authorization):
        if path.startswith(bt.PROOF_PATH):
            if self.legacy:
                return 404, {}, b""
            status, proof = _proof_from_the_real_middleware(path, port)
            return status, {"Content-Type": "text/plain"}, proof
        if not self.legacy and authorization != BEARER:
            return (
                self.UNAUTHORIZED
            )  # an old release enforces nothing: it answers anyone
        return self._serve(method, path, body)

    def _serve(self, method, path, body):
        if method == "DELETE":
            return 200, {}, b""
        if method == "GET" and path.startswith("/_stealth/health"):
            return 200, {"Content-Type": "application/json"}, b"{}"
        if method == "GET" and "/vault/trace" in path:
            return 200, {"Content-Type": "application/json"}, _json({"steps": []})
        if method == "GET":
            return 405, {}, b""
        message = json.loads(body or b"{}")
        if "id" not in message:
            return 202, {}, b""
        reply: dict = {"jsonrpc": "2.0", "id": message["id"]}
        if message["method"] == "initialize":
            reply["result"] = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "backend-under-test", "version": "0"},
            }
        elif message["method"] == "tools/list":
            reply["result"] = {"tools": []}
        else:
            self.tool_calls += 1
            reply["result"] = {
                "content": [{"type": "text", "text": "[]"}],
                "structuredContent": {"result": []},
                "isError": False,
            }
        headers = {"Content-Type": "application/json", "mcp-session-id": "s-1"}
        return 200, headers, _json(reply)


def _backend(listeners, *, legacy=False):
    """``(listener, backend)``: a listener answering as :class:`Backend`."""
    backend = Backend()
    backend.legacy = legacy
    return listeners(backend), backend


def _squatter(listeners, kind: str):
    """A listener that is not our backend, however it fails the proof. ``initialize``
    is answered 200 whatever it carries, which is what makes it worth connecting to."""

    def answer(method, path, body, port, authorization):
        if path.startswith(bt.PROOF_PATH):
            return {
                "no route": (404, {}, b""),
                "a proof that is not ours": (200, {}, b"f" * 64),
                "an encoded body": (
                    200,
                    {"Content-Encoding": "gzip"},
                    gzip.compress(b"0" * 64),
                ),
                "an oversized body": (200, {}, b"0" * 4096),
                "an older preview's 401": (
                    401,
                    {"WWW-Authenticate": bt.SCHEME},
                    bt.UNAUTHORIZED_BODY,
                ),
            }[kind]
        if method == "POST" and path.startswith("/mcp"):
            message = json.loads(body or b"{}")
            reply = {"jsonrpc": "2.0", "id": message.get("id", 0), "result": {}}
            return 200, {"Content-Type": "application/json"}, _json(reply)
        return 200, {}, b"{}"

    return listeners(answer)


SQUATTERS = [
    "no route",
    "a proof that is not ours",
    "an encoded body",
    "an oversized body",
    "an older preview's 401",
]


def _record(port: int, pid: int, tmp_path) -> None:
    backend_registry.record_backend(
        backend_registry.SERVER_STATE_FILE,
        port=port,
        version="2.1.27",
        pid=pid,
        source_fingerprint=None,
        display_context="desktop",
    )


@pytest.fixture
def alive_pid():
    """A process started here, so a test can name its exact pid and end it."""
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    yield child
    if child.poll() is None:
        child.kill()
    child.wait(10)


def _what_the_os_says(
    monkeypatch, *, listening: dict[int, int], cmdline=None, denied=False
):
    """Fake ``psutil`` only at its narrowest seam: what the OS reports about one pid's
    sockets and command line. ``listening`` maps a pid to the port it listens on."""

    def net_connections(self, kind="inet"):
        if denied:
            raise psutil.AccessDenied(self.pid)
        port = listening.get(self.pid)
        if port is None:
            return []
        return [
            pconn(
                fd=-1,
                family=socket.AF_INET,
                type=socket.SOCK_STREAM,
                laddr=addr("127.0.0.1", port),
                raddr=(),
                status=psutil.CONN_LISTEN,
            )
        ]

    monkeypatch.setattr(psutil.Process, "net_connections", net_connections)
    monkeypatch.setattr(
        psutil.Process, "cmdline", lambda self: list(cmdline or PACKAGE_CMDLINE)
    )


def _args(**kw) -> argparse.Namespace:
    base = {
        "tool": "list_instances",
        "arg": [],
        "json": None,
        "no_start": True,
        "timeout": 10.0,
        "traceback": False,
    }
    return argparse.Namespace(**{**base, **kw})


def _stealthy_call(monkeypatch, url: str) -> int:
    monkeypatch.setattr(cli_call, "backend_url", lambda *, start: (url, False))
    return cli_call.cmd_call(_args())


# ---------------------------------------------------- a squatter is sent no token, per path


@pytest.mark.parametrize("kind", SQUATTERS)
def test_path_1_a_readiness_probe_sends_a_squatter_no_token(listeners, kind):
    squatter = _squatter(listeners, kind)
    backend_probe.probe(squatter.url, 2.0)
    backend_probe.ready(squatter.url, 2.0)
    assert squatter.tokens == []
    assert squatter.seen  # it was asked, so the check below is not about nothing


@pytest.mark.parametrize("kind", SQUATTERS)
def test_path_1_the_cold_start_poll_sends_a_squatter_no_token_and_stops(
    listeners, kind
):
    squatter = _squatter(listeners, kind)
    started = time.monotonic()
    ready = asyncio.run(backend_probe.await_ready(squatter.url, 20.0))
    assert ready is False
    assert time.monotonic() - started < 10.0  # a stranger is not waited for
    assert squatter.tokens == []


@pytest.mark.parametrize("kind", SQUATTERS)
def test_path_2_the_heartbeat_sends_a_squatter_no_token(listeners, kind):
    squatter = _squatter(listeners, kind)
    beat = backend_probe.Heartbeat(squatter.url)
    try:
        for _ in range(3):
            beat.verdict(2.0)
    finally:
        beat.close()
    assert squatter.tokens == []
    assert squatter.seen


@pytest.mark.parametrize("kind", SQUATTERS)
def test_path_3_the_bridge_transport_sends_a_squatter_no_token(listeners, kind):
    squatter = _squatter(listeners, kind)

    async def go():
        async with backend_client.http_client(backend_client.BRIDGE_READ_TIMEOUT) as c:
            await c.post(squatter.url, json={"jsonrpc": "2.0", "id": 1, "method": "x"})

    asyncio.run(go())
    assert squatter.seen and squatter.tokens == []


@pytest.mark.parametrize("kind", SQUATTERS)
def test_path_4_stealthy_call_refuses_a_squatter_with_a_sentence_that_names_the_cure(
    listeners, kind, monkeypatch, capsys
):
    squatter = _squatter(listeners, kind)
    code = _stealthy_call(monkeypatch, squatter.url)
    said = capsys.readouterr().err
    assert code == cli_call.EXIT_NO_BACKEND
    assert f"port {squatter.port}" in said and "`stealthy restart`" in said
    assert "nothing was sent to it" in said
    if kind != "no route":  # the proof's own sentence, not a second phrasing
        with httpx.Client(trust_env=False) as client:
            who = f"the backend on port {squatter.port}"
            assert bt.prove(client, squatter.url, who) in said
    assert squatter.tokens == []


def test_path_5_login_try_sends_nothing_to_a_listener_that_cannot_prove_itself(
    listeners, monkeypatch, tmp_path
):
    squatter = _squatter(listeners, "no route")
    asked = _login_try_over(monkeypatch, tmp_path, squatter.port)
    with pytest.raises(cli_login._RefusedError) as refused:
        cli_login_try.cmd_try(asked)
    assert "nothing was sent to it" in str(refused.value)
    assert squatter.tokens == []


def test_path_5_the_call_and_the_poll_after_the_proof_send_nothing_to_a_replacement(
    listeners, monkeypatch, tmp_path, alive_pid
):
    """The proof at the start of ``login try`` is of the listener THEN. The call and the
    poll that follow open their own connections, and the backend may have gone and
    something else bound its port by then."""
    seat, backend = _backend(listeners)
    _record(seat.port, alive_pid.pid, tmp_path)
    outcome: dict[str, object] = {}

    async def steps(call, poll):
        before = len(seat.tokens)
        assert before == 0  # the proof carries no token
        alive_pid.kill()
        alive_pid.wait(10)
        backend.legacy = True  # a stranger now holds the port
        try:
            await call("list_instances", {})
        except Exception as exc:  # whichever way it fails, nothing may have gone
            outcome["call"] = exc
        outcome["poll"] = await poll()

    asked = _login_try_over(monkeypatch, tmp_path, seat.port, steps=steps)
    cli_login_try.cmd_try(asked)
    assert seat.tokens == []
    assert "call" in outcome and "nothing was sent to it" in str(outcome["call"])


def _login_try_over(monkeypatch, tmp_path, port: int, *, steps=None):
    """``stealthy login try shop`` against the listener on ``port``, its browser and
    narration replaced by ``steps`` (a coroutine taking the ``call`` and ``poll`` the
    verb built)."""
    monkeypatch.setattr(cli_login, "_require_terminal", lambda _verb: None)
    monkeypatch.setattr(cli_login_fleet, "unlocked_backend", lambda: {"port": port})
    monkeypatch.setattr(cli_login_try, "bundle_dir", lambda _label: tmp_path)

    async def try_it(call, poll, _out, _bundle):
        if steps is not None:
            await steps(call, poll)
        return {"outcome": "needs_user"}, None, []

    monkeypatch.setattr(cli_login_try, "try_it", try_it)
    return argparse.Namespace(label="shop", share=False)


# ----------------------------------------------- a listener that proves itself is sent it


def test_a_backend_that_proves_itself_is_sent_the_token_on_every_path(
    listeners, monkeypatch, capsys, tmp_path
):
    backend, _ = _backend(listeners)
    assert backend_probe.ready(backend.url, 2.0)
    beat = backend_probe.Heartbeat(backend.url)
    try:
        assert beat.verdict(2.0) == backend_probe.VERDICT_ALIVE
    finally:
        beat.close()
    assert asyncio.run(backend_probe.await_ready(backend.url, 5.0))
    assert _stealthy_call(monkeypatch, backend.url) == cli_call.EXIT_OK
    trace: list[object] = []

    async def steps(call, poll):
        await call("list_instances", {})
        trace.append(await poll())

    asked = _login_try_over(monkeypatch, tmp_path, backend.port, steps=steps)
    assert cli_login_try.cmd_try(asked) == 1  # "needs_user" is not a good outcome
    assert trace == [[]]
    assert {
        s.authorization for s in backend.seen if not s.path.startswith(bt.PROOF_PATH)
    } == {BEARER}
    assert [s for s in backend.seen if s.path.startswith("/mcp") and s.method == "POST"]


def test_the_backend_is_proved_once_across_probes_beats_and_calls(
    listeners, monkeypatch
):
    backend, _ = _backend(listeners)
    for _ in range(3):
        assert backend_probe.ready(backend.url, 2.0)
    beat = backend_probe.Heartbeat(backend.url)
    try:
        for _ in range(3):
            assert beat.alive(2.0)
    finally:
        beat.close()
    for _ in range(2):
        assert _stealthy_call(monkeypatch, backend.url) == cli_call.EXIT_OK
    assert len(backend.proofs) == 1


def test_the_proof_is_made_again_for_another_port_and_when_the_process_behind_one_ends(
    listeners, alive_pid, tmp_path
):
    first, _ = _backend(listeners)
    second, _ = _backend(listeners)
    _record(first.port, alive_pid.pid, tmp_path)
    assert backend_probe.ready(first.url, 2.0) and backend_probe.ready(first.url, 2.0)
    assert backend_probe.ready(second.url, 2.0)
    assert (len(first.proofs), len(second.proofs)) == (1, 1)  # a port is its own proof

    alive_pid.kill()
    alive_pid.wait(10)  # the recorded process is gone: what answers there next is new
    assert backend_probe.ready(first.url, 2.0)
    assert len(first.proofs) == 2


def test_a_listener_that_replaces_a_proven_backend_gets_no_token(
    listeners, alive_pid, tmp_path
):
    """The backend dies and something else binds its port: the registry still records
    the dead pid, and the proof made for that process is not good for the newcomer."""
    seat, backend = _backend(listeners)
    _record(seat.port, alive_pid.pid, tmp_path)
    assert backend_probe.ready(seat.url, 2.0)
    tokens_before = len(seat.tokens)
    assert tokens_before >= 1

    alive_pid.kill()
    alive_pid.wait(10)
    backend.legacy = True  # the listener is now one with no proof route
    backend_probe.probe(seat.url, 2.0)
    beat = backend_probe.Heartbeat(seat.url)
    try:
        beat.verdict(2.0)
    finally:
        beat.close()
    assert len(seat.tokens) == tokens_before


def test_a_failed_heartbeat_makes_the_next_one_prove_the_listener_again(listeners):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    seat, _ = _backend(listeners)
    beat = backend_probe.Heartbeat(seat.url)
    try:
        assert beat.alive(2.0)
        assert backend_trust.vouched(seat.url)
        seat.close()
        assert not beat.alive(2.0)
        assert not backend_trust.vouched(seat.url)
    finally:
        beat.close()


def test_the_bridge_transport_sends_the_token_to_a_proved_listener_only(listeners):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    backend, _ = _backend(listeners)

    async def go():
        async with backend_client.http_client(None) as client:
            await client.get(backend.url)  # not proved yet: no token
            assert await backend_trust.avouch(backend.url) is None
            await client.get(backend.url)

    asyncio.run(go())
    asked = [s for s in backend.seen if not s.path.startswith(bt.PROOF_PATH)]
    assert [s.authorization for s in asked] == [None, BEARER]


# ------------------------------------------------- the same sentence as the proof's own


@pytest.mark.parametrize("kind", SQUATTERS[1:])
def test_a_refusal_is_the_sentence_the_proof_gives_so_there_is_no_second_phrasing(
    listeners, kind
):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    squatter = _squatter(listeners, kind)
    who = f"the backend on port {squatter.port}"
    with httpx.Client(trust_env=False) as client:
        assert backend_trust.vouch(client, squatter.url, who) == bt.prove(
            client, squatter.url, who
        )


# ------------------------------------------------------- a backend of an older release


def _legacy(listeners, monkeypatch, tmp_path, pid, *, owner, **os_says):
    seat, _ = _backend(listeners, legacy=True)
    if pid is not None:
        _record(seat.port, pid, tmp_path)
    _what_the_os_says(monkeypatch, listening={owner: seat.port}, **os_says)
    return seat


def test_an_older_backend_the_os_says_owns_its_port_is_sent_the_token_with_one_warning(
    listeners, monkeypatch, tmp_path, caplog
):
    seat = _legacy(listeners, monkeypatch, tmp_path, os.getpid(), owner=os.getpid())
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            assert backend_probe.ready(seat.url, 2.0)
        beat = backend_probe.Heartbeat(seat.url)
        try:
            assert beat.alive(2.0)
        finally:
            beat.close()
    assert {s.authorization for s in seat.tokens} == {BEARER}
    said = [r.getMessage() for r in caplog.records if "predates" in r.getMessage()]
    assert len(said) == 1
    assert "`stealthy restart`" in said[0] and str(seat.port) in said[0]


@pytest.mark.parametrize(
    "why, make",
    [
        ("the socket is owned by another pid", "other pid"),
        ("the OS will not say", "denied"),
        ("no pid is recorded", "unrecorded"),
        ("the recorded pid is gone", "gone"),
        ("it does not run this package", "not ours"),
    ],
)
def test_an_older_backend_the_os_cannot_tie_to_the_recorded_pid_is_refused(
    listeners, monkeypatch, tmp_path, alive_pid, capsys, why, make
):
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(30)
    recorded = {
        "other pid": alive_pid.pid,
        "denied": os.getpid(),
        "unrecorded": None,
        "gone": gone.pid,
        "not ours": os.getpid(),
    }[make]
    seat = _legacy(
        listeners,
        monkeypatch,
        tmp_path,
        recorded,
        owner=os.getpid(),  # the test process holds the socket, whoever is recorded
        denied=make == "denied",
        cmdline=["python", "-m", "http.server"] if make == "not ours" else None,
    )
    assert backend_probe.ready(
        seat.url, 2.0
    )  # tokenless: an old backend answers anyone
    assert seat.tokens == [], why
    code = _stealthy_call(monkeypatch, seat.url)
    said = capsys.readouterr().err
    assert code == cli_call.EXIT_NO_BACKEND
    assert f"port {seat.port}" in said and "`stealthy restart`" in said
    assert "nothing was sent to it" in said
    if recorded is not None:
        assert f"pid {recorded}" in said
    assert seat.tokens == [], why


# ------------------------------------------------------------------- the stdio proxy


def _message(request_id, method, params=None):
    from mcp.shared.message import SessionMessage
    from mcp.types import JSONRPCMessage, JSONRPCRequest

    return SessionMessage(
        message=JSONRPCMessage(
            JSONRPCRequest(
                jsonrpc="2.0", id=request_id, method=method, params=params or {}
            )
        )
    )


def test_the_stdio_proxy_answers_a_call_with_the_refusal_and_sends_no_token(
    listeners, monkeypatch, tmp_path
):
    """Nothing hangs and nothing is a bare exception: the call the client made is
    answered, as an MCP error, with the sentence that names the cure."""
    from stealth_chrome_devtools_mcp import observability

    squatter = _squatter(listeners, "no route")

    async def never_returns(_port, **_kw):
        await anyio.sleep_forever()

    monkeypatch.setattr(observability, "capture_lifecycle", lambda *a, **k: True)
    monkeypatch.setattr(
        singleton, "ensure_server_running", lambda *a, **k: squatter.port
    )
    monkeypatch.setattr(singleton, "_same_identity_backend_ready", lambda _p: False)
    monkeypatch.setattr(singleton, "_watch_backend_liveness", never_returns)
    monkeypatch.setattr(proxy_selfheal, "HEAL_BACKOFF_SECONDS", 0.01)
    monkeypatch.setattr(proxy_selfheal, "RETRY_BASE_SECONDS", 0.05)
    monkeypatch.setattr(proxy_selfheal, "RETRY_MAX_SECONDS", 0.05)
    monkeypatch.setattr(singleton, "STATE_DIR", tmp_path)
    monkeypatch.setattr(singleton, "SERVER_STATE_FILE", tmp_path / "server.json")
    monkeypatch.setattr(singleton, "PORT_FILE", tmp_path / "server.port")

    async def run():
        c2p_tx, c2p_rx = anyio.create_memory_object_stream(50)
        p2c_tx, p2c_rx = anyio.create_memory_object_stream(50)
        async with anyio.create_task_group() as tg:
            tg.start_soon(singleton._proxy_streams, c2p_rx, p2c_tx, squatter.port)
            await c2p_tx.send(
                _message(
                    1,
                    "initialize",
                    {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "t", "version": "1"},
                    },
                )
            )
            await c2p_tx.send(_message(2, "tools/call", {"name": "list_instances"}))
            answer = None
            with anyio.fail_after(30):
                while answer is None:
                    inner = (await p2c_rx.receive()).message.root
                    if getattr(inner, "id", None) == 2:
                        answer = inner
            tg.cancel_scope.cancel()
        return answer

    answer = asyncio.run(run())
    message = answer.error.message
    assert "nothing was sent to it" in message and "`stealthy restart`" in message
    assert f"port {squatter.port}" in message
    assert squatter.tokens == []
