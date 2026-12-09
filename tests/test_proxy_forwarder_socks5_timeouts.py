"""T-24790: the forwarder's SOCKS5 path is bounded and refuses a "no acceptable method".

The SOCKS5 path used to wait for the client and for the upstream with no timeout at all:
against an upstream that accepted the connection and then said nothing, the client gave
up first and the handler task was still pending when the forwarder closed ("Task was
destroyed but it is pending"), while the HTTP path answered 504 after 5 s. And an
upstream that answered the greeting with ``0xFF`` (no acceptable method) was sent the
CONNECT request anyway.

Every test reads what a REAL loopback upstream received (``fakes_proxy``), never what the
forwarder says it sent. The waits are made short by patching the module's three timeout
constants; each test is wrapped in its own bound because the suite has no global timeout.
All credentials are fake.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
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

#: A runaway fails by name, fast and small. The thread method is the one that fires
#: when the event loop is starved (a loop that never awaits blocks every asyncio
#: timeout), and the only one Windows has.
pytestmark = pytest.mark.timeout(20, method="thread")

_SHORT = 0.3
#: The connect reply's bound in the tests: well above `_SHORT`, so a failure that comes
#: after ~2 s was governed by it and not by the read bound, and a failure at `_SHORT`
#: has 1.5 s of headroom before it could be mistaken for it on a loaded runner.
_TUNNEL = 2.0
#: The most any test may wait on the forwarder, however the bound it checks is set.
_BUDGET = 5.0
#: RFC 1928 reply: version 5, REP 1 (general SOCKS server failure), RSV 0, ATYP IPv4,
#: BND.ADDR 0.0.0.0, BND.PORT 0.
_FAILURE_REPLY = b"\x05\x01\x00\x01" + bytes(6)
_GREETING = b"\x05\x01\x00"
_REQUEST = b"\x05\x01\x00\x03\x0cexample.test\x01\xbb"


@pytest.fixture
def short_waits(monkeypatch):
    """The three constants the forwarder bounds its waits with, made short."""
    monkeypatch.setattr(proxy_forwarder, "REQUEST_TIMEOUT_SECONDS", _SHORT)
    monkeypatch.setattr(proxy_forwarder, "UPSTREAM_CONNECT_TIMEOUT_SECONDS", _SHORT)
    monkeypatch.setattr(proxy_forwarder, "UPSTREAM_TUNNEL_TIMEOUT_SECONDS", _TUNNEL)


@pytest.fixture(autouse=True)
def empty_logger():
    """An empty debug ring and dedup table per test, and one left behind: the debug
    logger is a process-wide singleton that drops a repeat of an error it has seen
    (``test_cookie_handoff`` does the same)."""

    def _reset() -> None:
        debug_logger.clear_debug_view()
        debug_logger._seen_errors.clear()  # noqa: SLF001  PERMANENT(the dedup table is what the test must empty)

    _reset()
    yield
    _reset()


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
    request: bytes | None = _REQUEST,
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
            if request is not None:
                writer.write(request)
            answer = await reader.read()
        return answer, time.monotonic() - started
    finally:
        writer.close()


async def _answer_to(
    forwarder: AuthenticatedProxyForwarder, request: bytes, size: int
) -> bytes:
    """Greet, send `request`, and read the first `size` bytes of what comes back
    (a tunnel that is up stays open, so the answer cannot be read to its end)."""
    reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
    try:
        async with asyncio.timeout(_BUDGET):
            writer.write(_GREETING)
            assert await reader.readexactly(2) == b"\x05\x00"
            writer.write(request)
            return await reader.readexactly(size)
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


def _logged_warnings() -> str:
    return str(debug_logger._warnings)  # noqa: SLF001  PERMANENT(the debug logger's own memory is what the test reads)


# --- Every read is bounded, and the client is told ------------------------------------


@pytest.mark.parametrize("stage", ["greeting", "auth"])
@pytest.mark.asyncio
async def test_socks5_a_silent_upstream_is_bounded_and_the_client_gets_a_failure_reply(
    short_waits, stage
):
    with FakeSocks5Upstream(silent_at=stage) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder)
        assert upstream.wait_served()
    assert answer == _FAILURE_REPLY
    # The read bound (0.3 s), not the connect-reply bound (1 s).
    assert _SHORT - 0.05 <= elapsed < _TUNNEL - 0.5, elapsed
    # It had said what the stage before it called for, so the silence is the upstream's.
    assert (upstream.username, upstream.password) == (
        (b"user", b"pass") if stage != "greeting" else (b"", b"")
    )
    assert upstream.target is None


@pytest.mark.asyncio
async def test_socks5_the_connect_reply_is_bounded_by_its_own_longer_constant(
    short_waits,
):
    # The proxy answers the CONNECT only after it has reached the site, which is not
    # a read the 5 s bound is about: it waits UPSTREAM_TUNNEL_TIMEOUT_SECONDS.
    with FakeSocks5Upstream(silent_at="connect") as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder)
        assert upstream.wait_served()
    assert answer == _FAILURE_REPLY
    assert _TUNNEL - 0.1 <= elapsed < _BUDGET - 0.5, elapsed
    assert upstream.target == ("example.test", 443)  # the request had been sent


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
    assert _SHORT - 0.05 <= elapsed < _TUNNEL - 0.5, elapsed
    assert upstream.connections == 0
    # A timeout is a warning, and it names the step (T-24790 review).
    assert "SOCKS5 connect to upstream: nothing within" in _logged_warnings()
    assert "connect to upstream" not in _logged_errors()


@pytest.mark.asyncio
async def test_socks5_a_client_that_never_sends_its_request_is_bounded_and_closed(
    short_waits,
):
    # No request exists to fail, so there is nothing to answer: the connection ends.
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder, request=None)
    assert answer == b""
    assert _SHORT - 0.05 <= elapsed < _BUDGET - 1, elapsed
    assert upstream.connections == 0
    # The client's own silence is a debug line (T-26241), not a warning.
    assert "request from the client" not in _logged_warnings()
    assert "request from the client" not in _logged_errors()


@pytest.mark.asyncio
async def test_socks5_a_client_that_never_greets_is_bounded_and_closed_without_a_reply(
    short_waits,
):
    # Before the method reply SOCKS5 has nothing to say, so the connection just ends.
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder, greeting=False, request=None)
    assert answer == b""
    assert _SHORT - 0.05 <= elapsed < _BUDGET - 1, elapsed
    assert upstream.connections == 0


@pytest.mark.asyncio
async def test_socks5_a_timeout_is_a_warning_that_names_the_stage_not_an_error(
    short_waits,
):
    with FakeSocks5Upstream(silent_at="auth") as upstream:
        async with _forwarding_to(upstream) as forwarder:
            await _client(forwarder)
    assert "authentication reply" in _logged_warnings()
    assert "authentication reply" not in _logged_errors()


# --- Every other way the upstream ends the handshake is answered the same way ---------


@pytest.mark.asyncio
async def test_socks5_an_upstream_that_refuses_the_credentials_gets_a_failure_reply():
    with FakeSocks5Upstream(auth_status=1) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, _elapsed = await _client(forwarder)
    assert answer == _FAILURE_REPLY
    assert upstream.target is None  # no CONNECT request followed the refusal
    assert "authentication failed" in _logged_errors()


@pytest.mark.asyncio
async def test_socks5_an_upstream_that_refuses_the_connection_gets_a_failure_reply():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    closed_port = probe.getsockname()[1]
    probe.close()  # nothing listens here now
    forwarder = AuthenticatedProxyForwarder(
        f"socks5://user:pass@127.0.0.1:{closed_port}"
    )
    await forwarder.start()
    try:
        answer, _elapsed = await _client(forwarder)
    finally:
        await forwarder.close()
    assert answer == _FAILURE_REPLY


@pytest.mark.parametrize("stage", SILENT_STAGES)
@pytest.mark.asyncio
async def test_socks5_an_upstream_that_hangs_up_mid_handshake_gets_a_failure_reply(
    stage,
):
    with FakeSocks5Upstream(silent_at=stage, hang_up=True) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder)
    assert answer == _FAILURE_REPLY
    assert elapsed < _BUDGET - 1, elapsed  # at once, not after a bound


@pytest.mark.asyncio
async def test_socks5_an_unknown_address_type_in_the_upstreams_reply_is_a_failure_reply():
    with FakeSocks5Upstream(connect_tail=b"\x09" + bytes(6)) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, _elapsed = await _client(forwarder)
    assert answer == _FAILURE_REPLY


# --- No acceptable method, or one we did not offer, ends the connection ---------------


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
async def test_socks5_a_method_we_did_not_offer_is_refused_and_no_connect_request_is_sent():
    # 0x01 is GSSAPI: the greeting offered only 0x02, so this answer is not one a
    # proxy may give, and acting on it would send the request unauthenticated.
    with FakeSocks5Upstream(method=1) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, _elapsed = await _client(forwarder)
        assert upstream.wait_served()
    assert bytes(upstream.received) == b"\x05\x01\x02"
    assert upstream.target is None
    assert answer == _FAILURE_REPLY
    assert "not offered" in _logged_errors()


@pytest.mark.asyncio
async def test_socks5_an_upstream_that_needs_no_authentication_is_still_accepted():
    # Not what the greeting offered, but a proxy that answers 0x00 asks for no
    # credentials and gets none: this is how the forwarder has always behaved.
    with FakeSocks5Upstream(method=0) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer = await _answer_to(forwarder, _REQUEST, 4)
    assert answer == b"\x05\x00\x00\x01"
    assert upstream.username == b""
    assert upstream.target == ("example.test", 443)


@pytest.mark.asyncio
async def test_socks5_the_upstreams_own_connect_failure_reaches_the_client():
    refused = b"\x05\x05\x00\x01" + bytes(6)  # REP 5: connection refused
    with FakeSocks5Upstream(connect_status=5) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, _elapsed = await _client(forwarder)
    assert answer == refused


# --- The connect reply reaches the client as the upstream sent it ---------------------

_IPV6 = bytes(range(1, 17))
_ADDRESSES = {
    "ipv4": (
        b"\x05\x01\x00\x01\x0a\x00\x00\x07\x01\xbb",
        b"\x01\x7f\x00\x00\x01\x30\x39",
    ),
    "domain": (_REQUEST, b"\x03\x0abound.test\x30\x39"),
    "ipv6": (b"\x05\x01\x00\x04" + _IPV6 + b"\x01\xbb", b"\x04" + _IPV6 + b"\x30\x39"),
}


@pytest.mark.parametrize("kind", list(_ADDRESSES))
@pytest.mark.asyncio
async def test_socks5_the_connect_reply_is_relayed_byte_for_byte_with_what_follows_it(
    kind,
):
    request, tail = _ADDRESSES[kind]
    reply = b"\x05\x00\x00" + tail
    behind_it = b"first-bytes-of-the-tunnel"
    with FakeSocks5Upstream(connect_tail=tail, after_reply=behind_it) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            received = await _answer_to(forwarder, request, len(reply) + len(behind_it))
    assert received == reply + behind_it
    # The request (an IPv6 one included) was read whole: the upstream parsed it in sync.
    assert bytes(upstream.received).endswith(request)
    assert upstream.target is not None
    assert upstream.target[1] == request[-2] * 256 + request[-1]


@pytest.mark.parametrize("kind", list(_ADDRESSES))
@pytest.mark.asyncio
async def test_socks5_a_failed_connect_reply_is_relayed_whole_and_nothing_after_it(
    kind,
):
    # With REP 0 the tunnel carries whatever the reply parser leaves unread, so a
    # parser that reads too far or too short cannot be told apart. After a failure
    # the forwarder returns, so the client must get exactly the reply: no byte of what
    # followed it (a short parse) and no wait for bytes that never come (a long one).
    request, tail = _ADDRESSES[kind]
    reply = b"\x05\x05\x00" + tail
    with FakeSocks5Upstream(
        connect_status=5, connect_tail=tail, after_reply=b"left-over-bytes"
    ) as upstream:
        async with _forwarding_to(upstream) as forwarder:
            answer, _elapsed = await _client(forwarder, request=request)
    assert answer == reply


@pytest.mark.asyncio
async def test_socks5_only_the_head_of_the_connect_reply_waits_for_the_tunnel_bound(
    short_waits,
):
    # The head says the proxy reached the site; the address that follows it is
    # already on its way, so a head that arrives and an address that does not is the
    # ordinary read bound, not the 30 s one.
    with FakeSocks5Upstream(connect_tail=b"\x01") as upstream:  # ATYP only
        async with _forwarding_to(upstream) as forwarder:
            answer, elapsed = await _client(forwarder)
    assert answer == _FAILURE_REPLY
    assert _SHORT - 0.05 <= elapsed < _TUNNEL - 0.5, elapsed
    assert "connect reply" in _logged_warnings()


@pytest.mark.asyncio
async def test_socks5_an_os_level_connect_timeout_keeps_its_text_and_is_an_error(
    short_waits, monkeypatch
):
    # WinError 10060 is also a TimeoutError, but the dial failed: it is not our wait
    # running out, so it is not relabelled "nothing within", and it is an error.
    with FakeSocks5Upstream() as upstream:
        real_open_connection = asyncio.open_connection

        async def os_timeout_for_the_upstream(host=None, port=None, **kwargs):
            if port == upstream.port:
                raise TimeoutError(10060, "the connection attempt failed")
            return await real_open_connection(host, port, **kwargs)

        monkeypatch.setattr(asyncio, "open_connection", os_timeout_for_the_upstream)
        async with _forwarding_to(upstream) as forwarder:
            answer, _elapsed = await _client(forwarder)
    assert answer == _FAILURE_REPLY
    logged = _logged_errors()
    assert "SOCKS5 connect to upstream: the connection attempt failed" in logged
    assert "nothing within" not in logged
    assert "nothing within" not in _logged_warnings()


@pytest.mark.asyncio
async def test_socks5_an_os_level_timeout_in_a_read_names_the_stage_and_is_an_error(
    short_waits, monkeypatch
):
    # The same OS timeout (ETIMEDOUT / WinError 10060) surfacing in a READ from the
    # proxy: it keeps its own text, gains the stage the dial path names too, and is an
    # error, not our wait running out.
    with FakeSocks5Upstream() as upstream:
        real_open_connection = asyncio.open_connection

        async def reading_times_out_at_the_os(host=None, port=None, **kwargs):
            reader, writer = await real_open_connection(host, port, **kwargs)
            if port == upstream.port:

                async def readexactly(_size):
                    raise TimeoutError(10060, "the connection timed out")

                reader.readexactly = readexactly
            return reader, writer

        monkeypatch.setattr(asyncio, "open_connection", reading_times_out_at_the_os)
        async with _forwarding_to(upstream) as forwarder:
            answer, _elapsed = await _client(forwarder)
    assert answer == _FAILURE_REPLY
    logged = _logged_errors()
    assert "SOCKS5 greeting reply: the connection timed out" in logged
    assert "nothing within" not in logged
    assert "greeting reply" not in _logged_warnings()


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


class _FakeWriter:
    """Records what is done to it; ``hang`` makes ``wait_closed`` never return."""

    def __init__(self, *, hang: bool = False) -> None:
        self.hang = hang
        self.closed = False
        self.waiting = asyncio.Event()

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        self.waiting.set()
        if self.hang:
            await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_a_connection_whose_handler_only_starts_after_close_is_ended_at_once():
    # A connection accepted just before `close` has a task that has not run yet when
    # `close` looks for handlers to end; when it does run, it must not serve.
    with FakeSocks5Upstream() as upstream:
        forwarder = AuthenticatedProxyForwarder(
            f"socks5://user:pass@127.0.0.1:{upstream.port}"
        )
        await forwarder.start()
        await forwarder.close()
        writer = _FakeWriter()
        async with asyncio.timeout(1):
            await forwarder.handle_request(asyncio.StreamReader(), writer)
    assert writer.closed
    assert upstream.connections == 0


@pytest.mark.asyncio
async def test_a_forwarder_that_was_closed_serves_again_once_started_again():
    with FakeSocks5Upstream() as upstream:
        forwarder = AuthenticatedProxyForwarder(
            f"socks5://user:pass@127.0.0.1:{upstream.port}"
        )
        await forwarder.start()
        await forwarder.close()
        await forwarder.start()
        try:
            answer = await _answer_to(forwarder, _REQUEST, 4)
        finally:
            await forwarder.close()
    assert answer == b"\x05\x00\x00\x01"


@pytest.mark.asyncio
async def test_two_writers_are_both_closed_before_either_is_waited_for():
    # If the wait for the first is cancelled (the close budget ran out), the second
    # must already be closed: it is the client's.
    remote, client = _FakeWriter(hang=True), _FakeWriter()
    task = asyncio.ensure_future(
        AuthenticatedProxyForwarder._close_writer(remote, client)
    )
    async with asyncio.timeout(1):
        await remote.waiting.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert remote.closed
    assert client.closed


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
