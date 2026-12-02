"""The stdio proxy must answer `initialize` locally and instantly.

This is the fix for the recurring "MCP server disconnected / connection timed
out after 30000ms" failure: under load (or a cold file cache) the backend's
heavy import can exceed Claude Code's 30s connection timeout. By answering the
`initialize` handshake in the proxy — without waiting for the backend — the
connection is always established immediately, and only later requests
(tools/list, tool calls) wait for the backend to finish starting.

These are pure in-memory tests: no browser, no backend, no real stdio.
"""

import socket

import anyio
import pytest
from mcp.shared.message import SessionMessage
from mcp.types import JSONRPCMessage, JSONRPCRequest, JSONRPCResponse

from release_gate_harness import _isolated_env, use_isolated_token
from stealth_chrome_devtools_mcp.embedded.singleton import _proxy_streams


def _isolated_subprocess_env(tmp_path) -> dict[str, str]:
    """F-885: a subprocess spawned by these tests is a SEPARATE process, so a
    monkeypatch in this pytest process never reaches it — only HOME/USERPROFILE
    (which drive `Path.home()`, and therefore `backend_registry.STATE_DIR`) do.
    Without this, the child's own singleton machinery reads/writes the
    developer's live ``~/.stealth-mcp`` record, which other Claude Code
    sessions may be sharing right now. Same isolated-env idiom
    ``release_gate_harness.gate_workspace`` uses for the real-launcher gate."""
    home_dir = tmp_path / "home"
    session_root = tmp_path / "sessions"
    log_dir = tmp_path / "logs"
    clone_dir = tmp_path / "clone-output"
    for directory in (home_dir, session_root, log_dir, clone_dir):
        directory.mkdir(parents=True, exist_ok=True)
    return _isolated_env(
        home_dir=home_dir,
        session_root=session_root,
        log_dir=log_dir,
        clone_dir=clone_dir,
    )


@pytest.fixture(autouse=True)
def _fence_is_in_place():
    """F-903: these nodes REQUIRE the suite-wide state-dir fence, so assert it.

    The four hermetic nodes in this file carried no isolation of their own, and
    two of them — ``TestFastHandshake``'s pair — are structurally able to reach
    the real startup path: ``_drive_initialize`` runs the REAL ``_proxy_streams``
    against a dead port, and ``_proxy_streams`` hands the real
    ``ensure_server_running`` to ``proxy_selfheal.drive`` as ``ensure_running``.
    Whether a backend is actually spawned before ``tg.cancel_scope.cancel()``
    lands is a question about the scheduler, not about the test — which is
    exactly what "unfenced" means. On 2026-09-21 that path DID reach it in a
    sibling worktree and cold-started a real backend into the operator's record.

    The fence is ``tests/conftest.py``'s and this is deliberately an ASSERTION
    rather than another per-file ``isolated_state`` copy: a local fixture would
    fence this file and leave the next one written without one exposed, which is
    the shape F-903 is about. What this adds is a loud failure if the suite-wide
    fence is ever removed, at the file that needs it most.
    """
    import operator_fence
    from stealth_chrome_devtools_mcp.embedded import singleton

    real = operator_fence.REAL_STATE_DIR
    assert singleton.SERVER_STATE_FILE.parent != real, (
        "the suite-wide state-dir fence (tests/conftest.py) is not installed; "
        "these nodes drive the real proxy startup path and would cold-start a "
        "backend into the operator's ~/.stealth-mcp"
    )


def _free_port() -> int:
    """A port with nothing listening — so the proxy's backend never answers."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _initialize_msg(req_id, protocol_version=None):
    params = {"capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    if protocol_version is not None:
        params["protocolVersion"] = protocol_version
    req = JSONRPCRequest(jsonrpc="2.0", id=req_id, method="initialize", params=params)
    return SessionMessage(message=JSONRPCMessage(req))


async def _drive_initialize(protocol_version):
    """Run the proxy against a dead port, send initialize, return its response."""
    client_to_proxy_tx, client_to_proxy_rx = anyio.create_memory_object_stream(10)
    proxy_to_client_tx, proxy_to_client_rx = anyio.create_memory_object_stream(10)
    port = _free_port()  # nothing is listening here

    async with anyio.create_task_group() as tg:
        tg.start_soon(_proxy_streams, client_to_proxy_rx, proxy_to_client_tx, port)

        await client_to_proxy_tx.send(_initialize_msg(1, protocol_version))

        # The whole point: a reply arrives fast despite no backend being up.
        with anyio.fail_after(5):
            reply = await proxy_to_client_rx.receive()

        tg.cancel_scope.cancel()  # stop the background backend-retry loop

    return reply.message.root


class TestFastHandshake:
    @pytest.mark.asyncio
    async def test_initialize_answered_without_backend(self):
        inner = await _drive_initialize("2025-03-26")

        assert isinstance(inner, JSONRPCResponse)
        assert inner.id == 1
        # echoes the client's requested protocol version
        assert inner.result["protocolVersion"] == "2025-03-26"
        # advertises tools (the real list is fetched later from the backend)
        assert "tools" in inner.result["capabilities"]
        assert inner.result["serverInfo"]["name"] == "stealth-chrome-devtools-mcp"

    @pytest.mark.asyncio
    async def test_initialize_falls_back_to_default_version(self):
        from mcp.types import DEFAULT_NEGOTIATED_VERSION

        inner = await _drive_initialize(None)  # client omits protocolVersion

        assert isinstance(inner, JSONRPCResponse)
        assert inner.result["protocolVersion"] == DEFAULT_NEGOTIATED_VERSION


class TestEnsureServerRunningNonBlocking:
    """ensure_server_running must NOT block on the backend cold start — that
    blocking wait was what let Claude Code's 30s connection timeout fire."""

    def test_returns_existing_without_starting(self):
        from unittest.mock import patch

        from stealth_chrome_devtools_mcp.embedded import singleton

        with patch.object(singleton, "_find_running_server", return_value=12345):
            with patch.object(singleton.threading, "Thread") as thread_cls:
                port = singleton.ensure_server_running(port=19222)

        assert port == 12345
        thread_cls.assert_not_called()  # already up → no startup thread

    def test_does_not_block_on_cold_start(self, monkeypatch):
        import time
        from unittest.mock import patch

        from stealth_chrome_devtools_mcp.embedded import singleton

        # Simulate a backend that takes "forever" to come up. The old code
        # blocked here for up to 30s; the new code must return immediately.
        def slow_start(port):
            time.sleep(5)

        # A1's port selection reads recorded state; this test is
        # deliberately non-hermetic about STATE_DIR, and on a machine with a
        # live backend the recorded port (not 19222) would be preferred -
        # selection behavior itself is pinned hermetically in
        # test_singleton_port_fallback.py, so stubbing it here loses no
        # coverage (pre-authorized migration, plan_M8 SSA1.6).
        monkeypatch.setattr(
            singleton, "_select_backend_port", lambda p=singleton.DEFAULT_PORT: 19222
        )

        with patch.object(singleton, "_find_running_server", return_value=None):
            with patch.object(singleton, "_start_backend_holding_lock", slow_start):
                t0 = time.monotonic()
                port = singleton.ensure_server_running(port=19222)
                elapsed = time.monotonic() - t0

        assert port == 19222
        assert elapsed < 0.5, f"ensure_server_running blocked {elapsed:.2f}s on startup"

    def test_mcp_types_is_imported_before_the_cold_start_thread_starts(
        self, monkeypatch
    ):
        """T-22955: the thread's readiness probe imports `mcp.types` lazily while
        the caller goes on to import `mcp.server.stdio`; on Python 3.13 in a
        container the two imports deadlocked (3 of 3 cold starts). The caller
        must finish that import BEFORE the thread exists."""
        from unittest.mock import patch

        from stealth_chrome_devtools_mcp.embedded import backend_probe, singleton

        events: list[str] = []
        real_version = backend_probe._negotiated_version

        def recording_version():
            events.append("import mcp.types")
            return real_version()

        class RecordingThread:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                events.append("thread start")

        monkeypatch.setattr(
            singleton, "_select_backend_port", lambda p=singleton.DEFAULT_PORT: 19222
        )
        monkeypatch.setattr(backend_probe, "_negotiated_version", recording_version)
        monkeypatch.setattr(singleton.threading, "Thread", RecordingThread)
        with patch.object(singleton, "_find_running_server", return_value=None):
            singleton.ensure_server_running(port=19222)

        assert events == ["import mcp.types", "thread start"]
        # and the probe really does reach that import: one home, not a copy
        assert backend_probe._request("x")["params"]["protocolVersion"] == (
            real_version()
        )


def _initialized_notification():
    from mcp.types import JSONRPCNotification

    note = JSONRPCNotification(
        jsonrpc="2.0", method="notifications/initialized", params={}
    )
    return SessionMessage(message=JSONRPCMessage(note))


def _tools_list_msg(req_id):
    req = JSONRPCRequest(jsonrpc="2.0", id=req_id, method="tools/list", params={})
    return SessionMessage(message=JSONRPCMessage(req))


@pytest.mark.integration
class TestFastHandshakeEndToEnd:
    """End-to-end against a real backend: local initialize, then a forwarded
    tools/list that returns the real tool catalog — and the backend's duplicate
    initialize response must be swallowed (client sees exactly one)."""

    @pytest.mark.asyncio
    async def test_initialize_local_then_tools_list_forwarded(
        self, tmp_path, monkeypatch
    ):
        import subprocess
        import sys

        port = _free_port()
        env = _isolated_subprocess_env(tmp_path)
        env["STEALTH_BROWSER_DEBUG"] = "false"
        # F-1018: `_proxy_streams` runs in THIS process and sends this home's
        # token; the backend below checks the one it wrote under the isolated home.
        use_isolated_token(monkeypatch, tmp_path / "home")

        backend = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "stealth_chrome_devtools_mcp",
                "--transport",
                "http",
                "--port",
                str(port),
                "--host",
                "127.0.0.1",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        try:
            c2p_tx, c2p_rx = anyio.create_memory_object_stream(50)
            p2c_tx, p2c_rx = anyio.create_memory_object_stream(50)

            replies = []
            async with anyio.create_task_group() as tg:
                tg.start_soon(_proxy_streams, c2p_rx, p2c_tx, port)

                # Full client handshake + first real request.
                await c2p_tx.send(_initialize_msg(1, "2025-03-26"))
                await c2p_tx.send(_initialized_notification())
                await c2p_tx.send(_tools_list_msg(2))

                # initialize answers locally & instantly (no backend wait).
                with anyio.fail_after(5):
                    first = await p2c_rx.receive()
                replies.append(first.message.root)

                # tools/list waits for the backend cold start, then returns.
                with anyio.fail_after(90):
                    second = await p2c_rx.receive()
                replies.append(second.message.root)

                tg.cancel_scope.cancel()

            init_reply, tools_reply = replies
            # exactly one initialize response (id=1) — backend's dup swallowed
            assert isinstance(init_reply, JSONRPCResponse)
            assert init_reply.id == 1
            assert (
                init_reply.result["serverInfo"]["name"] == "stealth-chrome-devtools-mcp"
            )
            # tools/list (id=2) came from the real backend with real tools
            assert isinstance(tools_reply, JSONRPCResponse)
            assert tools_reply.id == 2
            assert len(tools_reply.result["tools"]) > 0
            tool_names = {t["name"] for t in tools_reply.result["tools"]}
            assert "spawn_browser" in tool_names
        finally:
            backend.terminate()
            try:
                backend.wait(timeout=10)
            except subprocess.TimeoutExpired:
                backend.kill()


@pytest.mark.integration
class TestProxyExitsOnClientDisconnect:
    """The stdio proxy MUST exit when the client (Claude Code) disconnects.

    The leak that made the server unusable: when stdin hits EOF, ``pump_client``
    ends but ``run_backend``'s ``from_backend`` loop keeps reading the still-open
    backend stream forever, so the proxy process never returns. Over days of
    Claude Code restarts/reconnects these pile up (we measured 250 leaked stealth
    python processes on one machine) until handles/memory are exhausted and a
    fresh spawn wedges for hours. Closing the client stream must tear the proxy
    down and return promptly.
    """

    @pytest.mark.asyncio
    async def test_proxy_returns_when_client_stream_closes(self, tmp_path, monkeypatch):
        import subprocess
        import sys

        port = _free_port()
        env = _isolated_subprocess_env(tmp_path)
        env["STEALTH_BROWSER_DEBUG"] = "false"
        # F-1018: `_proxy_streams` runs in THIS process and sends this home's
        # token; the backend below checks the one it wrote under the isolated home.
        use_isolated_token(monkeypatch, tmp_path / "home")

        backend = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "stealth_chrome_devtools_mcp",
                "--transport",
                "http",
                "--port",
                str(port),
                "--host",
                "127.0.0.1",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        try:
            c2p_tx, c2p_rx = anyio.create_memory_object_stream(50)
            p2c_tx, p2c_rx = anyio.create_memory_object_stream(50)
            proxy_returned = anyio.Event()

            async with anyio.create_task_group() as tg:

                async def run_proxy():
                    await _proxy_streams(c2p_rx, p2c_tx, port)
                    proxy_returned.set()

                tg.start_soon(run_proxy)

                # A real handshake so the backend stream is genuinely live and
                # from_backend is parked on it (the exact leak condition).
                await c2p_tx.send(_initialize_msg(1, "2025-03-26"))
                await c2p_tx.send(_initialized_notification())
                await c2p_tx.send(_tools_list_msg(2))
                with anyio.fail_after(90):
                    await p2c_rx.receive()  # local initialize answer
                    await p2c_rx.receive()  # tools/list from the real backend

                # The client (Claude Code) disconnects: stdin closes -> EOF.
                await c2p_tx.aclose()

                # The proxy must notice the dead client and return. On the old
                # code it parks on the live backend stream forever and this times
                # out — that is the leaked process.
                with anyio.fail_after(10):
                    await proxy_returned.wait()

                tg.cancel_scope.cancel()
        finally:
            backend.terminate()
            try:
                backend.wait(timeout=10)
            except subprocess.TimeoutExpired:
                backend.kill()


@pytest.mark.integration
class TestEntrypointExitsOnDisconnect:
    """The REAL entrypoint process must exit when the client disconnects.

    This is the end-to-end guard the isolated ``_proxy_streams`` test above could
    not provide. The leak had TWO causes: ``_proxy_streams`` not tearing down the
    backend side, AND mcp's ``stdio_server`` holding its teardown open until the
    write stream is closed. The unit test only covered the first and passed while
    the real entrypoint still hung. This runs ``python -m
    stealth_chrome_devtools_mcp``, does the handshake, closes stdin, and asserts
    the process exits — the hang it guards against is not platform-specific.
    """

    def test_stdio_entrypoint_exits_when_stdin_closes(self, tmp_path):
        import json
        import queue
        import subprocess
        import sys
        import threading

        import psutil

        port = _free_port()
        # F-885: this runs the REAL entrypoint with no ``--transport`` flag, so
        # it goes through ``ensure_server_running`` for real. Without a
        # redirected HOME, `_select_backend_port` prefers the port already
        # recorded for THIS display context — the developer's live backend's
        # port, not `--singleton-port` — and a source-fingerprint mismatch
        # (this checkout vs. whatever is running there) makes
        # `_start_backend_holding_lock` evict and kill it before cold-starting
        # a replacement. Isolating HOME keeps this entrypoint's whole singleton
        # lifecycle inside a throwaway record it cannot collide with.
        env = _isolated_subprocess_env(tmp_path)
        env["STEALTH_MCP_NO_AUTO_RECOVERY"] = "1"

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "stealth_chrome_devtools_mcp",
                "--singleton-port",
                str(port),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            env=env,
        )
        spawned = []
        try:
            answers = queue.Queue()

            def _reader():
                try:
                    for line in proc.stdout:
                        answers.put(line)
                finally:
                    answers.put(None)

            threading.Thread(target=_reader, daemon=True).start()

            init = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "entrypoint-test", "version": "1"},
                },
            }
            proc.stdin.write(json.dumps(init) + "\n")
            proc.stdin.flush()

            # The proxy answers initialize locally and instantly.
            reply = answers.get(timeout=30)
            assert reply and "serverInfo" in reply, f"no initialize answer: {reply!r}"

            # Capture the singleton backend it started so we can reap it after.
            try:
                spawned = psutil.Process(proc.pid).children(recursive=True)
            except psutil.Error:
                spawned = []

            proc.stdin.close()  # client disconnects: stdin hits EOF

            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pytest.fail(
                    "stdio entrypoint did not exit within 15s of client disconnect "
                    "— the proxy process leak regressed"
                )
        finally:
            if proc.poll() is None:
                proc.kill()
            for child in spawned:
                try:
                    child.kill()
                except psutil.Error:
                    pass
