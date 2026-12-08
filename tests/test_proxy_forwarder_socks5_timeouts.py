"""T-24790: the forwarder's SOCKS5 path is bounded and refuses a "no acceptable method".

The SOCKS5 path used to wait for the client and for the upstream with no timeout at all:
against an upstream that accepted the connection and then said nothing, the client gave
up first and the handler task was still pending when the forwarder closed ("Task was
destroyed but it is pending"), while the HTTP path answered 504 after 5 s. And an
upstream that answered the greeting with ``0xFF`` (no acceptable method) was sent the
CONNECT request anyway.

Every test reads what a REAL loopback upstream received (``fakes_proxy``), never what the
forwarder says it sent. The waits are made short by patching the module's two timeout
constants; each test is wrapped in its own bound because the suite has no global timeout.
All credentials are fake.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

import pytest

from fakes_proxy import (
    NO_ACCEPTABLE_METHOD,
    SILENT_STAGES,
    FakeHttpProxyUpstream,
    FakeSocks5Upstream,
)
from stealth_chrome_devtools_mcp.embedded import proxy_forwarder
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.proxy_forwarder import (
    AuthenticatedProxyForwarder,
)

_SHORT = 0.3
#: The most any test may wait on the forwarder, however the bound it checks is set.
_BUDGET = 5.0
#: RFC 1928 reply: version 5, REP 1 (general SOCKS server failure), RSV 0, ATYP IPv4,
#: BND.ADDR 0.0.0.0, BND.PORT 0.
_FAILURE_REPLY = b"\x05\x01\x00\x01" + bytes(6)
_GREETING = b"\x05\x01\x00"
_REQUEST = b"\x05\x01\x00\x03\x0cexample.test\x01\xbb"


@pytest.fixture
def short_waits(monkeypatch):
    """Both constants the forwarder bounds its waits with, made short."""
    monkeypatch.setattr(proxy_forwarder, "REQUEST_TIMEOUT_SECONDS", _SHORT)
    monkeypatch.setattr(proxy_forwarder, "UPSTREAM_CONNECT_TIMEOUT_SECONDS", _SHORT)


@contextlib.asynccontextmanager
async def _forwarding_to(upstream, scheme: str = "socks5"):
    forwarder = AuthenticatedProxyForwarder(
        f"{scheme}://user:pass@127.0.0.1:{upstream.port}"
    )
    await forwarder.start()
    try:
        yield forwarder
    finally:
        await forwarder.close()


async def _client(
    forwarder: AuthenticatedProxyForwarder,
    *,
    greeting: bool = True,
    request: bool = True,
) -> tuple[bytes, float]:
    """What Chrome does, up to the connect answer: the bytes the forwarder sent after
    its method reply (to the end of the connection), and how long that took."""
    reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
    started = time.monotonic()
    try:
        async with asyncio.timeout(_BUDGET):
            if greeting:
                writer.write(_GREETING)
                assert await reader.readexactly(2) == b"\x05\x00"
            if request:
                writer.write(_REQUEST)
            answer = await reader.read()
        return answer, time.monotonic() - started
    finally:
        writer.close()


def _pending_handlers() -> list[asyncio.Task]:
    return [
        task
        for task in asyncio.all_tasks()
        if not task.done() and task.get_coro().__qualname__.endswith(".handle_request")
    ]


def _logged_errors() -> str:
    return str(debug_logger._errors)  # noqa: SLF001  PERMANENT(the debug logger's own memory is what the test reads)


# --- Every read is bounded, and the client is told ------------------------------------


@pytest.mark.parametrize("stage", SILENT_STAGES)
@pytest.mark.asyncio
async def test_socks5_a_silent_upstream_is_bounded_and_the_client_gets_a_failure_reply(
    short_waits, stage
):
    with FakeSocks5Upstream(silent_at=stage) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder)
        assert upstream.wait_served()
    assert answer == _FAILURE_REPLY
    assert _SHORT - 0.05 <= elapsed < _BUDGET - 1, elapsed
    # It had said what the stage before it called for, so the silence is the upstream's.
    assert (upstream.username, upstream.password) == (
        (b"user", b"pass") if stage != "greeting" else (b"", b"")
    )
    assert (upstream.target is not None) == (stage == "connect")


@pytest.mark.asyncio
async def test_socks5_an_upstream_that_never_accepts_the_connection_is_bounded(
    short_waits, monkeypatch
):
    with FakeSocks5Upstream() as upstream:
        real_open_connection = asyncio.open_connection

        async def hang_for_the_upstream(host=None, port=None, **kwargs):
            if port == upstream.port:
                await asyncio.Event().wait()
            return await real_open_connection(host, port, **kwargs)

        monkeypatch.setattr(asyncio, "open_connection", hang_for_the_upstream)
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder)
    assert answer == _FAILURE_REPLY
    assert _SHORT - 0.05 <= elapsed < _BUDGET - 1, elapsed
    assert upstream.connections == 0


@pytest.mark.asyncio
async def test_socks5_a_client_that_never_sends_its_request_is_bounded_and_told(
    short_waits,
):
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder, request=False)
    assert answer == _FAILURE_REPLY
    assert _SHORT - 0.05 <= elapsed < _BUDGET - 1, elapsed
    assert upstream.connections == 0


@pytest.mark.asyncio
async def test_socks5_a_client_that_never_greets_is_bounded_and_closed_without_a_reply(
    short_waits,
):
    # Before the method reply SOCKS5 has nothing to say, so the connection just ends.
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder, greeting=False, request=False)
    assert answer == b""
    assert _SHORT - 0.05 <= elapsed < _BUDGET - 1, elapsed
    assert upstream.connections == 0


@pytest.mark.asyncio
async def test_socks5_the_logged_timeout_names_the_stage(short_waits):
    with FakeSocks5Upstream(silent_at="auth") as upstream:
        async with _forwarding_to(upstream) as forwarder:
            await _client(forwarder)
    assert "authentication reply" in _logged_errors()


# --- "No acceptable method" ends the connection ---------------------------------------


@pytest.mark.asyncio
async def test_socks5_no_acceptable_method_is_a_refusal_and_no_connect_request_is_sent():
    with FakeSocks5Upstream(method=NO_ACCEPTABLE_METHOD) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, _elapsed = await _client(forwarder)
        assert upstream.wait_served()
    # The one thing the upstream got is the greeting: version 5, ONE method, 2
    # (username/password). No credentials and no CONNECT request followed it.
    assert bytes(upstream.received) == b"\x05\x01\x02"
    assert upstream.target is None
    assert answer == _FAILURE_REPLY
    assert "acceptable" in _logged_errors()


@pytest.mark.asyncio
async def test_socks5_the_upstreams_own_connect_failure_reaches_the_client():
    refused = b"\x05\x05\x00\x01" + bytes(6)  # REP 5: connection refused
    with FakeSocks5Upstream(connect_status=5) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, _elapsed = await _client(forwarder)
    assert answer == refused


# --- Nothing is left pending when the forwarder closes --------------------------------


@pytest.mark.asyncio
async def test_socks5_closing_the_forwarder_leaves_no_handler_pending():
    # The default 5 s bound, NOT shortened: the client gives up and the forwarder is
    # closed while the handler is still inside its wait for the silent upstream.
    with FakeSocks5Upstream(silent_at="connect") as upstream:
        forwarder = AuthenticatedProxyForwarder(
            f"socks5://user:pass@127.0.0.1:{upstream.port}"
        )
        await forwarder.start()
        reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
        try:
            async with asyncio.timeout(_BUDGET):
                writer.write(_GREETING)
                assert await reader.readexactly(2) == b"\x05\x00"
                writer.write(_REQUEST)
                assert await asyncio.to_thread(upstream.wait_served, _BUDGET)
                with pytest.raises(TimeoutError):
                    async with asyncio.timeout(_SHORT):
                        await reader.read()  # the client gives up
            assert len(_pending_handlers()) == 1  # the handler is mid-wait
            writer.close()
            started = time.monotonic()
            await forwarder.close()
            elapsed = time.monotonic() - started
        finally:
            writer.close()
    assert _pending_handlers() == []
    assert elapsed < proxy_forwarder.CLOSE_BUDGET_SECONDS, elapsed


@pytest.mark.asyncio
async def test_http_closing_the_forwarder_leaves_no_handler_pending_with_a_tunnel_open():
    with FakeHttpProxyUpstream() as upstream:
        forwarder = AuthenticatedProxyForwarder(
            f"http://user:pass@127.0.0.1:{upstream.port}"
        )
        await forwarder.start()
        reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
        try:
            async with asyncio.timeout(_BUDGET):
                writer.write(b"CONNECT example.test:443 HTTP/1.1\r\n\r\n")
                assert b" 200 " in await reader.readline()
            assert len(_pending_handlers()) == 1  # the tunnel's handler
            await forwarder.close()
        finally:
            writer.close()
    assert _pending_handlers() == []


# --- One mechanism for both paths -----------------------------------------------------


@pytest.mark.asyncio
async def test_the_http_path_is_bounded_by_the_same_constant_as_the_socks5_path(
    short_waits,
):
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            reader, writer = await asyncio.open_connection(
                forwarder.host, forwarder.port
            )
            try:
                started = time.monotonic()
                async with asyncio.timeout(_BUDGET):
                    answer = await reader.read()  # a client that sends nothing
                elapsed = time.monotonic() - started
            finally:
                writer.close()
    assert answer.startswith(b"HTTP/1.1 504")
    assert _SHORT - 0.05 <= elapsed < _BUDGET - 1, elapsed
