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
    # T23694_OS_MODE=machine|all runs this whole file as on macOS for an account that
    # is not root: the machine's table raises AccessDenied (``machine``), and the
    # per-process query does as well (``all``). Whatever else, nothing may fail open,
    # and no backend that proves itself may be refused.
    mode = _OS_MODE
    if mode in ("machine", "all"):
        _os_cannot_say(monkeypatch, machine=True, process=mode == "all")
    yield
    _forget_every_listener()


def _the_host_denies(ask) -> bool:
    """Whether the REAL OS refuses ``ask`` (the call the product makes), as macOS
    refuses the machine's table to an account that is not root. Asked once at import,
    before any test patches psutil, so a host that really denies behaves like the
    simulated modes below and no test needs a second spelling of the same fact."""
    try:
        ask()
    except (psutil.Error, OSError):
        return True
    return False


# The simulated mode, or what this host really answers: either one means "the table
# (or the process) says nothing", so the tests that need it say so in ONE place.
_OS_MODE = os.environ.get("T23694_OS_MODE", "")
_TABLE_DENIED = bool(_OS_MODE) or _the_host_denies(
    lambda: psutil.net_connections(kind="tcp")
)
_PROCESS_DENIED = _OS_MODE == "all" or _the_host_denies(
    lambda: psutil.Process().net_connections(kind="tcp")
)
needs_the_table = pytest.mark.skipif(
    _TABLE_DENIED,
    reason="reads the machine's table, which this mode or host denies",
)
needs_a_process_to_remember = pytest.mark.skipif(
    _PROCESS_DENIED,
    reason="the OS names no process, so every use is proved again",
)


def _forget_every_listener() -> None:
    try:
        from stealth_chrome_devtools_mcp.embedded import backend_trust
    except ImportError:  # the code before T-23694: nothing is remembered
        return
    backend_trust._vouched.clear()
    backend_trust._refused.clear()
    backend_trust._dropped.clear()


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
    bind_port: int = 0  # 0: any free port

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

        self.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", self.bind_port), Handler
        )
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
    ``port``: ``(status, headers, body)``."""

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
    headers = {k.decode(): v.decode() for k, v in sent[0]["headers"]}
    return sent[0]["status"], headers, sent[1]["body"]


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

    def __init__(self, *, pid: object = True) -> None:
        """``pid``: ``True`` for the real middleware's own pid in the proof (a backend
        of this release), ``False`` for none (one from before 2.1.72), or a number the
        backend claims to be, signed with the real secret."""
        self.tool_calls = 0
        self.pid = pid

    def __call__(self, method, path, body, port, authorization):
        if path.startswith(bt.PROOF_PATH):
            status, headers, proof = _proof_from_the_real_middleware(path, port)
            headers = {"Content-Type": "text/plain", **headers}
            nonce = path.split("nonce=", 1)[1]
            if self.pid is False:
                headers.pop(bt.PID_HEADER, None)
                headers.pop(bt.PID_PROOF_HEADER, None)
            elif self.pid is not True:
                headers[bt.PID_HEADER] = str(self.pid)
                headers[bt.PID_PROOF_HEADER] = bt.pid_proof_of(
                    SECRET, port, nonce, self.pid
                )
            return status, headers, proof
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
import http.server, socket, sys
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
host = sys.argv[4] if len(sys.argv) > 4 else "127.0.0.1"
class S(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
srv = S((host, int(sys.argv[1])), H)
open(sys.argv[3], "w").write("up")
srv.serve_forever()
"""


@contextlib.contextmanager
def _squatter_process(port: int, tmp_path, host: str = "127.0.0.1"):
    """ANOTHER process that binds ``port`` (call it after the listener there is closed)
    and records the ``Authorization`` of every request, answering 200 to all of them.
    Yields a function returning the tokens it was sent."""
    script, log, ready = tmp_path / "squat.py", tmp_path / "seen.log", tmp_path / "up"
    script.write_text(SQUATTER_SCRIPT)
    log.write_text("")
    child = subprocess.Popen(
        [sys.executable, "-I", str(script), str(port), str(log), str(ready), host],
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


@needs_a_process_to_remember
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


@needs_a_process_to_remember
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


@needs_a_process_to_remember
def test_a_pid_that_is_not_the_proven_process_is_not_trusted(listeners, monkeypatch):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    backend, _ = _backend(listeners)
    assert backend_probe.ready(backend.url, 2.0)
    assert backend_trust.token_headers(backend.url)
    started = psutil.Process.create_time
    # the number is the same and the process that started at that time is not
    monkeypatch.setattr(psutil.Process, "create_time", lambda self: started(self) + 99)
    assert backend_trust.token_headers(backend.url) == {}


def _a_port_nobody_listens_on() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_a_port_nobody_listens_on_is_a_connection_that_cannot_be_made(monkeypatch):
    """The CI red on ecfce31d: a cold start polls a port that nothing has bound yet,
    and in a state directory that has no ``backend.proof`` yet. The proof's "no
    secret" answer is made BEFORE any network, so that dead port was reported as a
    refusal (a stranger) and ended the readiness wait at once. Nobody listening is not
    a stranger: it is ``ConnectError``, which the wait retries."""
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    monkeypatch.setattr(bt, "read_proof", lambda path=None: None)
    url = f"http://127.0.0.1:{_a_port_nobody_listens_on()}/mcp/"
    with pytest.raises(httpx.ConnectError):
        backend_trust.vouch_url(url)
    assert backend_trust.refusal_for(url) is None


def test_the_cold_start_poll_waits_for_a_backend_that_binds_late(
    listeners, monkeypatch
):
    """Real sockets, in the order a real start has: the port is dead and the proof
    secret does not exist, then the backend writes it and binds. The poll must get
    through to a ready backend, and the token must go only after the proof."""
    backend = Backend()
    port = _a_port_nobody_listens_on()
    up = threading.Event()
    monkeypatch.setattr(
        bt, "read_proof", lambda path=None: SECRET if up.is_set() else None
    )
    made: list[Listener] = []

    def bind_later() -> None:
        time.sleep(0.6)
        up.set()  # the backend writes backend.proof, THEN binds
        made.append(Listener(backend, bind_port=port))

    threading.Thread(target=bind_later, daemon=True).start()
    try:
        ready = asyncio.run(
            backend_probe.await_ready(f"http://127.0.0.1:{port}/mcp/", 20.0)
        )
    finally:
        for one in made:
            one.close()
    assert ready is True
    seen = made[0].seen
    assert seen and seen[0].path.startswith(bt.PROOF_PATH) and not seen[0].authorization
    first_token = next(i for i, s in enumerate(seen) if s.authorization)
    assert any(s.path.startswith(bt.PROOF_PATH) for s in seen[:first_token])


def test_a_refusal_that_clears_inside_the_grace_does_not_end_the_cold_start_wait(
    listeners,
):
    """A backend being replaced answers the proof with its predecessor's secret for a
    moment. That is a refusal now and a ready backend a second later, so the wait
    goes on (and sends no token meanwhile); only one that persists is given up on."""
    backend = Backend()
    replaced_at = time.monotonic() + 1.5

    def answer(method, path, body, port, authorization):
        if time.monotonic() < replaced_at:
            return 404, {}, b"not here yet"
        return backend(method, path, body, port, authorization)

    seat = listeners(answer)
    assert asyncio.run(backend_probe.await_ready(seat.url, 20.0)) is True
    first_token = next(i for i, s in enumerate(seat.seen) if s.authorization)
    assert all(not s.authorization for s in seat.seen[:first_token])
    assert any(s.path.startswith(bt.PROOF_PATH) for s in seat.seen[:first_token])


def _os_cannot_say(monkeypatch, *, machine: bool = True, process: bool = True) -> None:
    """The OS refusing to answer, as macOS does an account that is not root (the
    machine's table) and as any OS may a process it will not describe."""

    def denied(*_a, **_k):
        raise psutil.AccessDenied(0)

    if machine:
        monkeypatch.setattr(psutil, "net_connections", denied)
    if process:
        monkeypatch.setattr(psutil.Process, "net_connections", denied)


def test_when_the_os_cannot_say_a_proving_backend_is_proved_again_at_every_use(
    listeners, monkeypatch
):
    """The OS silent, for the machine and for the process: nothing can be remembered, so
    each use is proved first, is sent the token for that use only, and is never refused
    for the OS's silence (macOS, an account that is not root)."""
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    backend, _ = _backend(listeners)
    assert backend_probe.ready(backend.url, 2.0)
    _os_cannot_say(monkeypatch)
    assert backend_trust.token_headers(backend.url) == {}  # the old entry is no good
    start = len(backend.seen)
    for _ in range(3):
        assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_ALIVE
    # every REQUEST is its own proof, then the token for that request (T-24164: the
    # ``initialize`` and the cleanup ``DELETE`` are two)
    kinds = [
        "proof" if s.path.startswith(bt.PROOF_PATH) else s.method
        for s in backend.seen[start:]
    ]
    assert kinds == ["proof", "POST", "proof", "DELETE"] * 3
    assert all(s.authorization for s in backend.seen[start:] if s.method != "GET")
    assert backend_trust.refusal_for(backend.url) is None
    assert backend_trust.token_headers(backend.url) == {}  # nothing is left over


def test_when_the_os_cannot_say_a_listener_that_does_not_prove_gets_nothing(
    listeners, monkeypatch, tmp_path
):
    """The same silence is no way past the proof: a stranger is still refused."""
    backend, _ = _backend(listeners)
    backend.close()
    _os_cannot_say(monkeypatch)
    with _squatter_process(backend.port, tmp_path) as tokens:
        backend_probe.probe(backend.url, 2.0)
        _clients(backend.url)
        assert tokens() == []


@needs_the_table
def test_a_backend_from_before_the_pid_in_the_proof_is_named_by_the_table(
    listeners,
):
    """No pid in the proof (2.1.71): the machine's table names the one listener, and it
    is remembered like any other."""
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    old = listeners(Backend(pid=False))
    assert backend_probe.ready(old.url, 2.0)
    assert backend_trust.vouched(old.url)
    proofs = len(old.proofs)
    backend_probe.probe(old.url, 2.0)
    assert len(old.proofs) == proofs  # remembered: not proved again


@needs_a_process_to_remember
def test_the_pid_the_backend_signs_is_the_process_that_is_remembered(listeners):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    backend, _ = _backend(listeners)
    assert backend_probe.ready(backend.url, 2.0)
    pin = backend_trust._vouched[("127.0.0.1", backend.port)]
    assert pin.pid == psutil.Process().pid  # the listener lives in this process


@needs_a_process_to_remember
def test_a_pid_that_does_not_listen_is_refused_though_the_proof_holds(
    listeners, tmp_path
):
    """A listener that holds the secret but names another process (here, one that
    is alive and listens nowhere) is not shown to be the listener: refused, no token."""
    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"],
        stdin=subprocess.DEVNULL,
    )
    try:
        liar = listeners(Backend(pid=sleeper.pid))
        assert backend_probe.probe(liar.url, 2.0) == backend_probe.VERDICT_UNAUTHORIZED
        assert liar.tokens == []
    finally:
        sleeper.kill()
        sleeper.wait(10)


@needs_the_table
def test_a_pid_with_a_forged_signature_is_no_pid(listeners):
    """The pid has to be signed under the secret: an unsigned or mis-signed one is
    ignored, and the machine's table decides as for a backend that gave none."""
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    class Forger(Backend):
        def __call__(self, method, path, body, port, authorization):
            status, headers, payload = super().__call__(
                method, path, body, port, authorization
            )
            if path.startswith(bt.PROOF_PATH):
                headers[bt.PID_HEADER] = "1"
                headers[bt.PID_PROOF_HEADER] = "0" * 64
            return status, headers, payload

    seat = listeners(Forger())
    assert backend_probe.ready(seat.url, 2.0)
    assert backend_trust._vouched[("127.0.0.1", seat.port)].pid == os.getpid()


@needs_the_table
def test_a_listener_that_changes_hands_during_the_proof_is_refused(
    listeners, monkeypatch, tmp_path
):
    """Another process starts listening on the dialled address while the proof runs
    (the table shows two): refused, and nothing is sent."""
    backend, _ = _backend(listeners)
    real = psutil.net_connections
    calls: list[int] = []

    def with_a_second_listener(kind="inet"):
        calls.append(1)
        rows = real(kind=kind)
        if len(calls) == 1:
            return rows
        extra = [
            c._replace(pid=os.getpid() + 1)
            for c in rows
            if c.status == psutil.CONN_LISTEN and c.laddr.port == backend.port
        ]
        return rows + extra

    monkeypatch.setattr(psutil, "net_connections", with_a_second_listener)
    assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_UNAUTHORIZED
    assert backend.tokens == []
    assert "also listens" in (backend_trust_refusal(backend.url) or "")


def backend_trust_refusal(url: str) -> str | None:
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    return backend_trust.refusal_for(url)


@needs_the_table
def test_a_listener_the_os_will_not_name_on_the_dialled_address_is_not_trusted(
    listeners, monkeypatch
):
    """Linux names the owner of a socket only for an account that may look; a LISTEN
    row with no pid on the address we dial is not attributable, and fails closed."""
    backend, _ = _backend(listeners)
    real = psutil.net_connections

    def unnamed(kind="inet"):
        return [
            c._replace(pid=None) if c.laddr and c.laddr.port == backend.port else c
            for c in real(kind=kind)
        ]

    monkeypatch.setattr(psutil, "net_connections", unnamed)
    assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_UNAUTHORIZED
    assert backend.tokens == []


@needs_the_table
def test_a_listener_that_appears_between_the_looks_is_not_refused(
    listeners, monkeypatch
):
    """The table is read before the backend is in it and the proof reaches it after:
    the looks disagree because the backend came up, not because a stranger took the
    port (the six "operating system did not name one process" lines of the CI run)."""
    backend, _ = _backend(listeners)
    real = psutil.net_connections
    calls: list[int] = []

    def late(kind="inet"):
        calls.append(1)
        return [] if len(calls) == 1 else real(kind=kind)

    monkeypatch.setattr(psutil, "net_connections", late)
    assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_DEAD
    assert backend.tokens == [] and backend_trust_refusal(backend.url) is None
    assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_ALIVE
    assert backend.tokens  # waited for, and proved on the next look


def _ipv6_loopback_works() -> bool:
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _ipv6_loopback_works(), reason="no IPv6 loopback")
def test_a_listener_on_an_address_we_do_not_dial_does_not_refuse_the_backend(
    listeners, tmp_path, monkeypatch
):
    """Any local account can bind ``[::1]:P`` beside the backend's ``127.0.0.1:P``. It
    can never receive a connection we make, and counting it refused a healthy backend
    for good (and, 120 s later, the 401 rule evicted it)."""
    backend, _ = _backend(listeners)
    ready = tmp_path / "up"
    log = tmp_path / "seen.log"
    script = tmp_path / "squat.py"
    script.write_text(SQUATTER_SCRIPT)
    log.write_text("")
    child = subprocess.Popen(
        [
            sys.executable,
            "-I",
            str(script),
            str(backend.port),
            str(log),
            str(ready),
            "::1",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30
        while not ready.exists():
            assert child.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        assert backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_ALIVE
        _clients(backend.url)
        assert backend.tokens
        assert log.read_text() == ""  # the squatter was never connected to
        assert backend_trust_refusal(backend.url) is None
    finally:
        child.kill()
        child.wait(10)


@needs_the_table
def test_a_listener_on_the_dialled_address_beside_the_backend_refuses_it(
    listeners, tmp_path
):
    """The other side of the same rule: a second process on the WILDCARD of the same
    family can receive our connection, so the backend is not shown to be the only
    listener and nothing is sent (where the OS lets it bind beside the backend)."""
    backend, _ = _backend(listeners)
    ready = tmp_path / "up"
    log = tmp_path / "seen.log"
    script = tmp_path / "squat.py"
    script.write_text(SQUATTER_SCRIPT)
    log.write_text("")
    child = subprocess.Popen(
        [
            sys.executable,
            "-I",
            str(script),
            str(backend.port),
            str(log),
            str(ready),
            "0.0.0.0",
        ],  # noqa: S104  PERMANENT(a test squatter on the wildcard)
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 15
        while not ready.exists():
            if child.poll() is not None or time.monotonic() > deadline:
                pytest.skip("this OS does not let a wildcard bind beside the backend")
            time.sleep(0.05)
        assert (
            backend_probe.probe(backend.url, 2.0) == backend_probe.VERDICT_UNAUTHORIZED
        )
        assert backend.tokens == []
    finally:
        child.kill()
        child.wait(10)


def test_the_cold_start_poll_is_capped_at_its_deadline_and_says_why_it_failed(
    dribbler,
):
    """One proof is given what is LEFT of the wait, not the poll's 10 s, and a listener
    too slow to prove itself ends the wait with that said (not a bare timeout)."""
    one = dribbler(0.3)
    started = time.monotonic()
    assert asyncio.run(backend_probe.await_ready(one.url, 3.0)) is False
    assert time.monotonic() - started < 4.5
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    # T-26254: 3 s is less than a proof is given, so a listener that did not finish in it
    # is seen (the wait ends naming it) and is not refused: it may only be late.
    assert backend_trust.refusal_for(one.url) is None
    sentence = backend_trust.seen_for(one.url)
    assert sentence and "did not finish proving itself" in sentence
    assert f"port {one.port}" in sentence and "too slowly" not in sentence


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


@needs_a_process_to_remember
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


@needs_a_process_to_remember
def test_the_bridge_transport_sends_the_token_to_a_proved_listener_only(listeners):

    backend, _ = _backend(listeners)

    async def go():
        async with backend_client.http_client(None) as client:
            await client.get(backend.url)  # proves the listener itself first
            await client.get(backend.url)

    asyncio.run(go())
    asked = [s for s in backend.seen if not s.path.startswith(bt.PROOF_PATH)]
    assert [s.authorization for s in asked] == [BEARER, BEARER]
    assert backend.seen[0].path.startswith(bt.PROOF_PATH)  # the proof came first
    assert len(backend.proofs) == 1  # and once: the process is what is remembered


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
    assert isinstance(backend_trust.vouch_url(backend.url), backend_trust.Ticket)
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


# ------------------------------ a grant belongs to the request that proved the listener


def _an_old_backend_the_os_cannot_name(listeners, monkeypatch):
    """A 2.1.71 backend (no pid in its proof) on a machine that answers nothing (macOS,
    an account that is not root): the one case where the proof is good for one use."""
    _os_cannot_say(monkeypatch)
    return listeners(Backend(pid=False))


def test_a_grant_that_is_not_spent_does_not_go_to_the_next_listener(
    listeners, monkeypatch, tmp_path
):
    """The proof made for one use, never used (the request that asked was dropped), and
    the backend gone: a stranger that binds the port next must not collect the token on
    the strength of it. The reviewer's run: 11 requests, 1 carrying the token."""
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    old = _an_old_backend_the_os_cannot_name(listeners, monkeypatch)
    assert not isinstance(backend_trust.vouch_url(old.url), str)  # it proved itself
    old.close()
    with _squatter_process(old.port, tmp_path) as tokens:
        assert backend_trust.token_headers(old.url) == {}
        _clients(old.url)
        assert tokens() == []


def test_a_proof_cancelled_before_its_request_leaves_no_grant(
    listeners, monkeypatch, tmp_path
):
    """A cancellation that lands between the proof and the request it was for, on the
    async client: the ticket is dropped with the cancelled call, so the next request on
    that port (a stranger's by now) is proved again and gets no token."""
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    old = _an_old_backend_the_os_cannot_name(listeners, monkeypatch)
    real = backend_trust.avouch

    async def cancelled_right_after_the_proof(*args, **kwargs):
        await real(*args, **kwargs)
        raise asyncio.CancelledError

    monkeypatch.setattr(backend_trust, "avouch", cancelled_right_after_the_proof)

    async def cancelled_request() -> None:
        flow = backend_trust.bearer_auth().async_auth_flow(
            httpx.Request("POST", old.url)
        )
        with pytest.raises(asyncio.CancelledError):
            await flow.__anext__()

    asyncio.run(cancelled_request())
    monkeypatch.setattr(
        backend_trust, "avouch", real
    )  # only that one call was cancelled
    old.close()
    with _squatter_process(old.port, tmp_path) as tokens:
        assert backend_trust.token_headers(old.url) == {}
        _clients(old.url)
        assert tokens() == []


def test_a_ticket_carries_the_token_once_and_only_for_its_own_caller(
    listeners, monkeypatch
):
    from stealth_chrome_devtools_mcp.embedded import backend_trust

    old = _an_old_backend_the_os_cannot_name(listeners, monkeypatch)
    ticket = backend_trust.vouch_url(old.url)
    assert isinstance(ticket, backend_trust.Ticket)
    assert backend_trust.token_headers(old.url) == {}  # not handed out to anyone else
    assert backend_trust.token_headers(old.url, ticket)  # the request it was for
    assert backend_trust.token_headers(old.url, ticket) == {}  # spent
    assert backend_trust.token_headers(old.url, "a sentence") == {}


# ------------------------- the refusal grace neither sends a token nor hides a squatter


def test_a_persistent_squatter_is_named_to_the_user_after_the_grace_and_got_no_token(
    listeners, caplog
):
    """The grace waits for a backend that is still replacing its predecessor; it must
    not swallow a real squatter's sentence. After the grace the poll ends False, the
    proof's own sentence (with the port and the cure) is logged at ERROR, and no
    request the squatter saw, during the grace or after it, carried the token."""
    import logging

    squatter = _squatter(listeners, "a proof that is not ours")
    started = time.monotonic()
    with caplog.at_level(logging.ERROR, logger=backend_probe._logger.name):
        ready = asyncio.run(backend_probe.await_ready(squatter.url, 30.0))
    assert ready is False
    assert (
        time.monotonic() - started < 15.0
    )  # given up on after the grace, not the deadline
    named = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any(
        "could not be shown to be this user's backend" in m
        and f"port {squatter.port}" in m
        and "`stealthy restart`" in m
        for m in named
    ), named
    assert squatter.tokens == []
    assert squatter.seen and not any(s.authorization for s in squatter.seen)


def test_a_refusal_inside_the_grace_keeps_the_record_of_the_backend_we_launched(
    listeners, monkeypatch
):
    """The listener that refused goes away and our own launched child is dead: the wait
    must hear that at once. Treating the refusal as "someone else's backend answered"
    dropped the launch record, and the wait then ran to its deadline."""
    from stealth_chrome_devtools_mcp.embedded import backend_exit

    stranger = listeners(lambda *_a: (404, {}, b""))
    monkeypatch.setitem(
        backend_exit._watched, stranger.port, backend_exit._Launch(None, None, 0)
    )
    monkeypatch.setitem(backend_exit._verdict, "failure", None)

    async def wait() -> tuple[bool, float]:
        started = time.monotonic()
        poll = asyncio.ensure_future(backend_probe.await_ready(stranger.url, 60.0))
        await asyncio.sleep(1.5)  # a few polls are refused (and the grace is 5 s)
        await asyncio.to_thread(stranger.close)  # now nothing listens
        return await asyncio.wait_for(poll, 12.0), time.monotonic() - started

    ready, took = asyncio.run(wait())
    assert ready is False
    assert took < 8.0
    assert backend_exit.latest() is not None  # and the client can say why


def test_a_connection_dropped_mid_request_keeps_the_record_of_the_backend_we_launched(
    monkeypatch,
):
    """A listener that takes the connection and resets it before any answer said
    nothing about whose backend it was (our own dying child ends exactly so). Reading
    that as "someone else's backend answered" dropped the launch record, and the wait
    then ran to its deadline: found as a one-in-two failure of the pin above, whenever
    the stranger's close landed inside a request."""
    import socket
    import struct
    import threading

    from stealth_chrome_devtools_mcp.embedded import backend_exit

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    port = server.getsockname()[1]
    resets: list[int] = []
    # l_onoff=1, l_linger=0: close() sends a reset. Two shorts on Windows, two ints
    # on POSIX (the wrong width is EINVAL there, and the thread died holding the
    # connection open).
    linger = struct.pack("hh" if os.name == "nt" else "ii", 1, 0)

    def reset_twice_then_leave() -> None:
        for _ in range(2):
            conn, _addr = server.accept()
            conn.recv(1)  # the request has started; now break it without an answer
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            conn.close()
            resets.append(1)
        server.close()  # now nothing listens

    threading.Thread(target=reset_twice_then_leave, daemon=True).start()
    monkeypatch.setitem(
        backend_exit._watched, port, backend_exit._Launch(None, None, 0)
    )
    monkeypatch.setitem(backend_exit._verdict, "failure", None)

    async def wait() -> tuple[bool, float]:
        started = time.monotonic()
        ready = await asyncio.wait_for(
            backend_probe.await_ready(f"http://127.0.0.1:{port}/mcp/", 60.0), 15.0
        )
        return ready, time.monotonic() - started

    ready, took = asyncio.run(wait())
    assert len(resets) == 2
    assert ready is False
    assert took < 10.0
    assert backend_exit.latest() is not None
