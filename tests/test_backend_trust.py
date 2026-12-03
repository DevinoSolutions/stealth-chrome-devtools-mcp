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
  again for another port;
* what is remembered is the PROCESS that was listening, checked at every use: a
  squatter that binds the port while that process is still alive (a backend closes its
  socket well before it exits) is sent nothing, as is a recycled pid, and the OS being
  unable to say fails closed, all against real sockets;
* a listener with no proof route (404: from before 2.1.71, or not ours) is refused, never
  sent the token, with a sentence naming the port, what it answered and the cure;
* the proof exchange has one total deadline, against a listener that dribbles bytes;
* no backend client reads a proxy from the environment;
* the stdio proxy answers a call with that sentence instead of waiting.

``backend_trust`` is imported inside the tests that name it, so that against the code
before this change they FAIL on the missing behaviour instead of all erroring at import.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import gzip
import http.server
import json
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

    def __call__(self, method, path, body, port, authorization):
        if path.startswith(bt.PROOF_PATH):
            status, proof = _proof_from_the_real_middleware(path, port)
            return status, {"Content-Type": "text/plain"}, proof
        if authorization != BEARER:
            return self.UNAUTHORIZED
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


def _backend(listeners):
    """``(listener, backend)``: a listener answering as :class:`Backend`."""
    backend = Backend()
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


SQUATTER_SCRIPT = """
import http.server, sys
log = sys.argv[2]
class H(http.server.BaseHTTPRequestHandler):
    def _go(self):
        n = int(self.headers.get("Content-Length", "0"))
        if n:
            self.rfile.read(n)
        with open(log, "a") as f:
            f.write((self.headers.get("Authorization") or "-") + "\\n")
        body = b"f" * 64 if self.path.startswith("/_stealth/backend/proof") else b"{}"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    do_GET = do_POST = do_DELETE = _go
    def log_message(self, *a):
        pass
class S(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
srv = S(("127.0.0.1", int(sys.argv[1])), H)
open(sys.argv[3], "w").write("up")
srv.serve_forever()
"""


@contextlib.contextmanager
def _squatter_process(port: int, tmp_path):
    """ANOTHER process that binds ``port`` (call it after the listener there is closed)
    and records the ``Authorization`` of every request, answering 200 to all of them.
    Yields a function returning the tokens it was sent."""
    script, log, ready = tmp_path / "squat.py", tmp_path / "seen.log", tmp_path / "up"
    script.write_text(SQUATTER_SCRIPT)
    log.write_text("")
    child = subprocess.Popen(
        [sys.executable, "-I", str(script), str(port), str(log), str(ready)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30
        while not ready.exists():
            assert child.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        yield lambda: [x for x in log.read_text().splitlines() if x != "-"]
    finally:
        child.kill()
        child.wait(10)


class Dribbler:
    """A listener that answers a proof request with a good status line and then sends
    its 64-byte body one byte at a time, ``gap`` seconds apart."""

    def __init__(self, gap: float = 0.3) -> None:
        self.gap = gap
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/mcp/"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 64\r\n\r\n")
                for _ in range(64):
                    time.sleep(self.gap)
                    conn.sendall(b"0")
            except OSError:
                return

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def dribbler():
    made: list[Dribbler] = []

    def make(gap: float = 0.3) -> Dribbler:
        made.append(Dribbler(gap))
        return made[-1]

    yield make
    for one in made:
        one.close()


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


def test_login_try_proves_the_listener_itself_though_one_is_remembered(
    listeners, monkeypatch, tmp_path
):
    """The vault-route client keeps the strict, uncached decision: a remembered
    listener is asked again before ITS requests, the bearer-token clients' cache is
    not its answer."""
    backend, _ = _backend(listeners)
    assert backend_probe.ready(backend.url, 2.0)  # proved and remembered
    before = len(backend.proofs)
    cli_login_try.cmd_try(_login_try_over(monkeypatch, tmp_path, backend.port))
    assert len(backend.proofs) == before + 1


def test_path_5_the_call_and_the_poll_after_the_proof_send_nothing_to_a_replacement(
    listeners, monkeypatch, tmp_path
):
    """The proof at the start of ``login try`` is of the listener THEN. The call and the
    poll that follow open their own connections, and the backend may have gone and
    something else bound its port by then."""
    seat, _ = _backend(listeners)
    outcome: dict[str, object] = {}
    stack = contextlib.ExitStack()

    async def steps(call, poll):
        seat.close()  # the backend is gone; another process binds its port
        outcome["tokens"] = stack.enter_context(_squatter_process(seat.port, tmp_path))
        for name, ask in (("call", lambda: call("list_instances", {})), ("poll", poll)):
            try:
                await asyncio.wait_for(ask(), 15)
            except Exception as exc:  # whichever way it fails, nothing may have gone
                outcome[name] = exc

    with stack:
        asked = _login_try_over(monkeypatch, tmp_path, seat.port, steps=steps)
        cli_login_try.cmd_try(asked)
        assert outcome["tokens"]() == []
    for name in ("call", "poll"):
        assert "nothing was sent to it" in str(outcome[name]), name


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


def test_each_port_is_its_own_proof(listeners):
    first, _ = _backend(listeners)
    second, _ = _backend(listeners)
    assert backend_probe.ready(first.url, 2.0) and backend_probe.ready(first.url, 2.0)
    assert backend_probe.ready(second.url, 2.0)
    assert (len(first.proofs), len(second.proofs)) == (1, 1)


def _clients(url: str) -> None:
    """Every client that sends the token but ``stealthy call``, once each, at ``url``."""
    backend_probe.probe(url, 2.0)
    backend_probe.ready(url, 2.0)
    beat = backend_probe.Heartbeat(url)
    try:
        beat.verdict(2.0)
    finally:
        beat.close()

    async def bridge():
        async with backend_client.http_client(backend_client.BRIDGE_READ_TIMEOUT) as c:
            await c.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "x"})

    asyncio.run(bridge())


def test_a_squatter_on_the_port_of_a_backend_whose_process_still_lives_gets_no_token(
    listeners, monkeypatch, tmp_path
):
    """A backend closes its listening socket well before its process exits (uvicorn
    waits for connections and the browsers are cleaned up first). In that gap the pid
    is alive and the port is free to bind. The proof was of the LISTENER, so it is
    not good for whatever binds the port next: here ANOTHER process does, while the
    proven one (this one) lives on."""
    backend, _ = _backend(listeners)
    _clients(backend.url)  # proved, and used
    assert _stealthy_call(monkeypatch, backend.url) == cli_call.EXIT_OK
    assert len(backend.tokens) >= 5
    backend.close()
    with _squatter_process(backend.port, tmp_path) as tokens:
        _clients(backend.url)
        assert tokens() == []
        assert _stealthy_call(monkeypatch, backend.url) == cli_call.EXIT_NO_BACKEND
        assert tokens() == []


def test_a_pid_that_is_not_the_proven_process_is_not_trusted(listeners, monkeypatch):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    backend, _ = _backend(listeners)
    assert backend_probe.ready(backend.url, 2.0)
    assert backend_trust.token_headers(backend.url)
    started = psutil.Process.create_time
    # the number is the same and the process that started at that time is not
    monkeypatch.setattr(psutil.Process, "create_time", lambda self: started(self) + 99)
    assert backend_trust.token_headers(backend.url) == {}


def test_when_the_os_cannot_say_nothing_is_trusted_and_nothing_is_sent(
    listeners, monkeypatch
):
    """Fails closed: no process named, so the proof is made and the token is still
    withheld, and the backend's own 401 follows (alive, refusing only us)."""
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    backend, _ = _backend(listeners)
    assert backend_probe.ready(backend.url, 2.0)
    sent = len(backend.tokens)

    def denied(*_a, **_k):
        raise psutil.AccessDenied(0)

    monkeypatch.setattr(psutil.Process, "net_connections", denied)
    monkeypatch.setattr(psutil, "net_connections", denied)
    assert backend_trust.token_headers(backend.url) == {}
    assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_UNAUTHORIZED
    refusal = backend_trust.refusal_for(backend.url)
    assert refusal and "`stealthy restart`" in refusal
    assert f"port {backend.port}" in refusal and "nothing was sent" in refusal
    assert len(backend.tokens) == sent


def test_a_listener_that_changes_hands_during_the_proof_is_refused(
    listeners, monkeypatch
):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    backend, _ = _backend(listeners)
    named = iter([backend_trust._Pin(1, 1.0), backend_trust._Pin(2, 1.0)])
    monkeypatch.setattr(backend_trust, "_listener_of", lambda _port: next(named))
    assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_UNAUTHORIZED
    assert backend.tokens == []


def test_a_proof_that_cannot_be_made_leaves_the_chain_to_the_backends_own_401(
    listeners, monkeypatch
):
    """Unstubbed: this shell's proof secret is not the backend's, so the proof is
    refused, the request goes without a token, and the backend (alive) answers its
    own 401: reported as refusing us, not as dead."""
    backend, _ = _backend(listeners)
    monkeypatch.setattr(bt, "read_proof", lambda path=None: "x" * 43)
    assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_UNAUTHORIZED
    beat = backend_probe.Heartbeat(backend.url)
    try:
        assert beat.verdict(2.0) == backend_probe.VERDICT_UNAUTHORIZED
    finally:
        beat.close()
    assert backend.tokens == []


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


# ------------------------------------------------------- a listener with no proof route


def test_a_listener_with_no_proof_route_is_refused_with_the_facts_and_the_cure(
    listeners,
):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    squatter = _squatter(listeners, "no route")
    sentence = backend_trust.vouch_url(
        squatter.url, f"the backend on port {squatter.port}"
    )
    assert sentence and f"port {squatter.port}" in sentence
    assert "HTTP 404" in sentence and "before 2.1.71" in sentence
    assert "`stealthy restart`" in sentence and "nothing was sent to it" in sentence
    assert squatter.tokens == []


# ------------------------------------------------- one deadline over the whole proof


def test_a_listener_that_dribbles_its_proof_is_given_up_on_at_the_deadline(dribbler):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    one = dribbler(
        0.3
    )  # 64 bytes, a read every 0.3 s: 19 s if each read is timed alone
    started = time.monotonic()
    with pytest.raises(httpx.ReadTimeout):
        backend_trust.vouch_url(one.url, "the listener", 1.0)
    assert time.monotonic() - started < 4.0


def test_the_cold_start_poll_keeps_its_own_deadline_against_a_dribbler(
    dribbler, monkeypatch
):
    monkeypatch.setattr(backend_probe, "_POLL_ATTEMPT_SECONDS", 1.0)
    one = dribbler(0.3)
    started = time.monotonic()
    assert asyncio.run(backend_probe.await_ready(one.url, 3.0)) is False
    assert time.monotonic() - started < 9.0


# --------------------------------------------------- no client reads an environment proxy


def test_no_backend_client_sends_anything_through_an_environment_proxy(
    listeners, monkeypatch
):
    """These dial loopback, and the token must not be routed anywhere else (the proof
    request never was, so the token would have gone a different way than the proof)."""
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    proxy = listeners(lambda *_a: (502, {}, b""))
    backend, _ = _backend(listeners)
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.port}")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    assert backend_trust.vouch_url(backend.url) is None
    backend_probe.probe(backend.url, 2.0)
    beat = backend_probe.Heartbeat(backend.url)
    try:
        assert beat.alive(2.0)
    finally:
        beat.close()
    assert asyncio.run(backend_probe.await_ready(backend.url, 5.0))

    async def bridge():
        async with backend_client.http_client(None) as client:
            return (await client.get(backend.url)).status_code

    assert asyncio.run(bridge()) == 405
    assert proxy.seen == [] and backend.seen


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
