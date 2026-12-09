"""T-26241: what the forwarder logs when the BROWSER hangs up, how long the HTTP path
waits for the upstream's CONNECT answer, and three SOCKS5 leftovers.

* A browser drops connections it opened ahead of use, before or in the middle of its
  request. That is not an error of ours or of the upstream's, and it reached the error
  log (and so Sentry) on every SOCKS5 proxy. It is a debug line now, on both listeners;
  an upstream that fails while the browser is gone stays an error.
* The HTTP path bounded the upstream's answer to CONNECT (which includes the proxy
  reaching the site) by the 5 s read bound and said nothing; the SOCKS5 path allows
  ``UPSTREAM_TUNNEL_TIMEOUT_SECONDS`` and logs a warning. Both now do the same.
* SOCKS5: an upstream whose greeting answer is not version 5 is a refusal, an address
  type RFC 1928 does not define is answered with REP 8, and a client whose version byte
  is not 5 is refused.

Every test reads what a REAL loopback stand-in received (``fakes_proxy``), or drives the
handler with fake streams where a platform error (a reset the OS reports as an
exception) cannot be produced on a loopback socket here. The waits are made short by
patching the module's constants; each test is bounded because the suite has no global
timeout. All credentials are fake.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import struct
import sys
import time

import pytest

from fakes_proxy import FakeHttpProxyUpstream, FakeSocks5Upstream
from stealth_chrome_devtools_mcp.embedded import proxy_forwarder
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.proxy_forwarder import (
    AuthenticatedProxyForwarder,
)

#: A runaway fails by name, and only that test. pytest-timeout's default method:
#: SIGALRM on POSIX (its handler raises inside a loop that never awaits, which no
#: asyncio timeout can), the thread method on Windows, which has no SIGALRM.
pytestmark = pytest.mark.timeout(20)

_SHORT = 0.3
_TUNNEL = 2.0
_BUDGET = 5.0
_GREETING = b"\x05\x01\x00"
_REQUEST = b"\x05\x01\x00\x03\x0cexample.test\x01\xbb"
_CONNECT_LINE = b"CONNECT example.test:443 HTTP/1.1\r\n"
_CONNECT = _CONNECT_LINE + b"Host: example.test:443\r\n\r\n"
#: RFC 1928 replies: version 5, REP 1 / REP 8, RSV 0, ATYP IPv4, 0.0.0.0:0.
_FAILURE_REPLY = b"\x05\x01\x00\x01" + bytes(6)
_ADDRESS_TYPE_REPLY = b"\x05\x08\x00\x01" + bytes(6)
_ESTABLISHED = b"HTTP/1.1 200 Connection Established\r\n"
_GATEWAY_TIMEOUT = b"HTTP/1.1 504 Gateway Timeout\r\n\r\n"


@pytest.fixture
def short_waits(monkeypatch):
    monkeypatch.setattr(proxy_forwarder, "REQUEST_TIMEOUT_SECONDS", _SHORT)
    monkeypatch.setattr(proxy_forwarder, "UPSTREAM_CONNECT_TIMEOUT_SECONDS", _SHORT)
    monkeypatch.setattr(proxy_forwarder, "UPSTREAM_TUNNEL_TIMEOUT_SECONDS", _TUNNEL)


@pytest.fixture(autouse=True)
def empty_logger():
    """An empty debug ring and dedup table per test, and one left behind."""

    def _reset() -> None:
        debug_logger.clear_debug_view()
        debug_logger._seen_errors.clear()  # noqa: SLF001  PERMANENT(the dedup table is what the test must empty)

    _reset()
    yield
    _reset()


@pytest.fixture
def forwarder_records():
    """Every record the forwarder wrote to the backend log, at any level (the debug
    level is dropped by default, so the test opens it up and puts it back)."""
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.getMessage().startswith("proxy_forwarder."):
                records.append(record)

    logger = logging.getLogger("stealth.backend")
    handler, prior_level = _Collect(), logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield records
    finally:
        logger.removeHandler(handler)
        logger.setLevel(prior_level)


def _hang_up_lines(records: list[logging.LogRecord]) -> list[str]:
    return [
        r.getMessage()
        for r in records
        if r.levelno == logging.DEBUG and "client_hung_up" in r.getMessage()
    ]


def _loud_lines(records: list[logging.LogRecord]) -> list[str]:
    """What a hang-up must not have written: a warning or an error."""
    return [r.getMessage() for r in records if r.levelno >= logging.WARNING]


def _logged_errors() -> str:
    return str(debug_logger._errors)  # noqa: SLF001  PERMANENT(the debug logger's own memory is what the test reads)


def _logged_warnings() -> str:
    return str(debug_logger._warnings)  # noqa: SLF001  PERMANENT(the debug logger's own memory is what the test reads)


@contextlib.asynccontextmanager
async def _forwarding_to(upstream, scheme: str):
    forwarder = AuthenticatedProxyForwarder(
        f"{scheme}://user:pass@127.0.0.1:{upstream.port}"
    )
    await forwarder.start()
    try:
        yield forwarder
    finally:
        await forwarder.close()


async def _settled(records: list[logging.LogRecord]) -> None:
    """Wait until the handler has logged how the connection ended: at most 250 looks,
    20 ms apart (a deadline of its own, and a count that does not depend on the
    clock or on the loop's timers)."""
    for _ in range(250):
        if any(
            ("client_hung_up" in m or "handle_request" in m or "failure" in m)
            for m in (r.getMessage() for r in records)
        ):
            return
        await asyncio.sleep(0.02)
    pytest.fail("the handler never logged how the connection ended")


async def _hang_up(
    forwarder: AuthenticatedProxyForwarder, steps: list, *, reset: bool
) -> None:
    """Connect, send `steps` (bytes are written; "reply" reads the method reply), and
    close: a FIN, or with `reset` the RST a browser's abort sends."""
    reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
    try:
        async with asyncio.timeout(_BUDGET):
            for step in steps:
                if step == "reply":
                    assert await reader.readexactly(2) == b"\x05\x00"
                else:
                    writer.write(step)
                    await writer.drain()
        if reset:
            writer.get_extra_info("socket").setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
    finally:
        writer.close()


# --- Item 1: a browser that hangs up is not an error ----------------------------------

_SOCKS_HANG_UPS = {
    "before_the_greeting": [],
    "in_the_greeting": [b"\x05"],
    "after_the_greeting": [_GREETING, "reply"],
    "in_the_request": [_GREETING, "reply", _REQUEST[:6]],
}
_HTTP_HANG_UPS = {
    "before_the_request": [],
    "in_the_request_line": [b"CONNECT exam"],
    "before_the_headers_end": [_CONNECT_LINE],
    "in_a_header": [_CONNECT_LINE + b"Host: exa"],
}


def _skip_reset_before_accept(stage: str, reset: bool) -> None:
    """BSD (macOS) may drop a connection that is reset before it is accepted, so the
    handler never runs; the cases where nothing was sent first are not portable."""
    if (
        reset
        and stage in {"before_the_greeting", "before_the_request"}
        and sys.platform == "darwin"
    ):
        pytest.skip("macOS can drop a connection reset before accept: no handler runs")


@pytest.mark.parametrize("reset", [False, True], ids=["fin", "rst"])
@pytest.mark.parametrize("stage", list(_SOCKS_HANG_UPS))
@pytest.mark.asyncio
async def test_socks5_a_client_that_hangs_up_is_a_debug_line_not_an_error(
    forwarder_records, stage, reset
):
    _skip_reset_before_accept(stage, reset)
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream, "socks5") as forwarder:
            await _hang_up(forwarder, _SOCKS_HANG_UPS[stage], reset=reset)
            await _settled(forwarder_records)
    assert len(_hang_up_lines(forwarder_records)) == 1
    assert _loud_lines(forwarder_records) == []
    assert _logged_errors() == "[]"
    assert _logged_warnings() == "[]"
    assert upstream.connections == 0  # nothing was dialled for a request never made


@pytest.mark.parametrize("reset", [False, True], ids=["fin", "rst"])
@pytest.mark.parametrize("stage", list(_HTTP_HANG_UPS))
@pytest.mark.asyncio
async def test_http_a_client_that_hangs_up_is_a_debug_line_and_nothing_is_forwarded(
    forwarder_records, stage, reset
):
    _skip_reset_before_accept(stage, reset)
    # A request that was cut off is not a request: it is not sent to the upstream.
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            await _hang_up(forwarder, _HTTP_HANG_UPS[stage], reset=reset)
            await _settled(forwarder_records)
    assert len(_hang_up_lines(forwarder_records)) == 1
    assert _loud_lines(forwarder_records) == []
    assert _logged_errors() == "[]"
    assert upstream.connections == 0


@pytest.mark.asyncio
async def test_http_a_whole_request_is_still_forwarded_when_the_client_then_half_closes(
    forwarder_records,
):
    # Guard: the end of a request is its blank line, not the client's silence.
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            reader, writer = await asyncio.open_connection(
                forwarder.host, forwarder.port
            )
            try:
                async with asyncio.timeout(_BUDGET):
                    writer.write(_CONNECT)
                    writer.write_eof()
                    answer = await reader.readline()
            finally:
                writer.close()
    assert answer == _ESTABLISHED
    assert upstream.request_line == _CONNECT_LINE.decode().strip()
    assert _hang_up_lines(forwarder_records) == []


@pytest.mark.asyncio
async def test_socks5_an_upstream_that_fails_while_the_client_is_gone_stays_an_error(
    forwarder_records,
):
    # A hang-up must not hide a real failure: the client sends its whole request and
    # half-closes, and the upstream refuses the credentials.
    with FakeSocks5Upstream(auth_status=1) as upstream:
        async with _forwarding_to(upstream, "socks5") as forwarder:
            reader, writer = await asyncio.open_connection(
                forwarder.host, forwarder.port
            )
            try:
                async with asyncio.timeout(_BUDGET):
                    writer.write(_GREETING + _REQUEST)
                    writer.write_eof()
                    answer = await reader.read()
            finally:
                writer.close()
    assert answer == b"\x05\x00" + _FAILURE_REPLY
    assert "authentication failed" in _logged_errors()
    assert _hang_up_lines(forwarder_records) == []


class _ResettingReader(asyncio.StreamReader):
    """What the loop hands the handler on a platform that reports an RST as an
    exception from the read (Linux, macOS) and not as an end of stream."""

    async def readline(self) -> bytes:
        raise ConnectionResetError(104, "Connection reset by peer")

    async def readexactly(self, n: int) -> bytes:
        raise ConnectionResetError(104, "Connection reset by peer")


class _GoneWriter:
    """A client writer whose peer is gone: `drain` raises after `answers_before` ones."""

    def __init__(self, answers_before: int = 0) -> None:
        self.answers_before = answers_before
        self.written = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        self.written += data

    async def drain(self) -> None:
        if self.answers_before <= 0:
            raise ConnectionResetError(104, "Connection reset by peer")
        self.answers_before -= 1

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


@pytest.mark.parametrize("scheme", ["socks5", "http"])
@pytest.mark.asyncio
async def test_a_reset_reported_by_the_read_is_a_hang_up_not_an_error(
    forwarder_records, scheme
):
    forwarder = AuthenticatedProxyForwarder(f"{scheme}://user:pass@127.0.0.1:9")
    writer = _GoneWriter()
    async with asyncio.timeout(_BUDGET):
        await forwarder.handle_request(_ResettingReader(), writer)
    assert len(_hang_up_lines(forwarder_records)) == 1
    assert _loud_lines(forwarder_records) == []
    assert _logged_errors() == "[]"
    assert writer.closed


@pytest.mark.asyncio
async def test_socks5_an_answer_to_a_client_that_is_gone_is_not_a_second_error(
    forwarder_records,
):
    # The upstream refuses the credentials (an error, logged), and the client has gone
    # by the time the failure reply is written: that write adds nothing but a debug line.
    with FakeSocks5Upstream(auth_status=1) as upstream:
        forwarder = AuthenticatedProxyForwarder(
            f"socks5://user:pass@127.0.0.1:{upstream.port}"
        )
        reader = asyncio.StreamReader()
        reader.feed_data(_GREETING + _REQUEST)
        reader.feed_eof()
        writer = _GoneWriter(
            answers_before=1
        )  # the method reply goes, the next does not
        async with asyncio.timeout(_BUDGET):
            await forwarder.handle_request(reader, writer)
    assert len(debug_logger._errors) == 1  # noqa: SLF001  PERMANENT(the debug logger's own memory is what the test reads)
    assert "authentication failed" in _logged_errors()
    assert len(_hang_up_lines(forwarder_records)) == 1


@pytest.mark.asyncio
async def test_http_a_tunnel_answer_to_a_client_that_is_gone_is_a_hang_up_not_an_error(
    forwarder_records,
):
    with FakeHttpProxyUpstream() as upstream:
        forwarder = AuthenticatedProxyForwarder(
            f"http://user:pass@127.0.0.1:{upstream.port}"
        )
        reader = asyncio.StreamReader()
        reader.feed_data(_CONNECT)
        reader.feed_eof()
        writer = _GoneWriter()
        async with asyncio.timeout(_BUDGET):
            await forwarder.handle_request(reader, writer)
        assert upstream.wait_served()
    assert len(_hang_up_lines(forwarder_records)) == 1
    assert _logged_errors() == "[]"


#: Silence BEFORE the client has said anything (its first read): a browser's idle
#: spare socket, a debug line. Later silence is a parser of ours waiting for bytes the
#: client never owed: a warning, as before.
_SOCKS_FIRST_READ_SILENCES = {
    "never_greets": ([], "greeting from the client"),
    "never_finishes_the_greeting": ([b"\x05"], "greeting from the client"),
}
_SOCKS_LATER_SILENCES = {
    "never_sends_its_request": ([_GREETING, "reply"], "request from the client"),
    "stops_inside_its_request": (
        [_GREETING, "reply", _REQUEST[:6]],
        "request from the client",
    ),
}


async def _socks_silence(steps: list) -> None:
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream, "socks5") as forwarder:
            reader, writer = await asyncio.open_connection(
                forwarder.host, forwarder.port
            )
            try:
                async with asyncio.timeout(_BUDGET):
                    for step in steps:
                        if step == "reply":
                            assert await reader.readexactly(2) == b"\x05\x00"
                        else:
                            writer.write(step)
                    await reader.read()  # until the forwarder gives up and closes
            finally:
                writer.close()
    assert upstream.connections == 0


@pytest.mark.parametrize("stage", list(_SOCKS_LATER_SILENCES))
@pytest.mark.asyncio
async def test_socks5_a_client_that_goes_silent_inside_its_request_is_a_warning(
    short_waits, forwarder_records, stage
):
    steps, named = _SOCKS_LATER_SILENCES[stage]
    await _socks_silence(steps)
    assert named in _logged_warnings()
    assert _hang_up_lines(forwarder_records) == []
    assert _logged_errors() == "[]"


@pytest.mark.asyncio
async def test_http_a_client_that_stops_inside_its_headers_is_a_warning(
    short_waits, forwarder_records
):
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            reader, writer = await asyncio.open_connection(
                forwarder.host, forwarder.port
            )
            try:
                async with asyncio.timeout(_BUDGET):
                    writer.write(_CONNECT_LINE + b"Host: example.test:443\r\n")
                    answer = await reader.read()
            finally:
                writer.close()
    assert answer == _GATEWAY_TIMEOUT
    assert "headers from the client: nothing within 0.3s" in _logged_warnings()
    assert _hang_up_lines(forwarder_records) == []
    assert upstream.connections == 0


@pytest.mark.parametrize("stage", list(_SOCKS_FIRST_READ_SILENCES))
@pytest.mark.asyncio
async def test_socks5_a_client_that_goes_silent_is_a_debug_line_not_a_warning(
    short_waits, forwarder_records, stage
):
    steps, named = _SOCKS_FIRST_READ_SILENCES[stage]
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream, "socks5") as forwarder:
            reader, writer = await asyncio.open_connection(
                forwarder.host, forwarder.port
            )
            try:
                async with asyncio.timeout(_BUDGET):
                    for step in steps:
                        writer.write(step)
                    await reader.read()  # until the forwarder gives up and closes
            finally:
                writer.close()
    assert any(named in line for line in _hang_up_lines(forwarder_records))
    assert _loud_lines(forwarder_records) == []
    assert _logged_warnings() == "[]"
    assert _logged_errors() == "[]"
    assert upstream.connections == 0


# --- The request head is bounded: a count of header lines and a total of bytes -------

_HEAD_LINES = proxy_forwarder._MAX_HEADER_LINES  # noqa: SLF001  PERMANENT(the cap under test)
_HEAD_BYTES = proxy_forwarder._MAX_HEAD_BYTES  # noqa: SLF001  PERMANENT(the cap under test)
_PAD_LINE = 4000


def _headers(count: int) -> bytes:
    """`count` small, well-formed header lines: a FINITE head, never a generator."""
    assert 0 <= count <= 1000
    return b"".join(f"X-{n}: v\r\n".encode() for n in range(count))


def _head_of_size(total: int) -> bytes:
    """A request line and header lines that are `total` bytes together, every line well
    under the per-line limit (a few, never more than `total` / 4000 + 2)."""
    assert 0 < total <= 2 * _HEAD_BYTES
    head, left = _CONNECT_LINE, total - len(_CONNECT_LINE)
    for number in range(total // _PAD_LINE + 2):
        if left <= 0:
            break
        size = min(_PAD_LINE, left)
        line = f"X-Pad-{number}: ".encode()
        head += line + b"a" * (size - len(line) - 2) + b"\r\n"
        left -= size
    assert len(head) == total, (len(head), total)
    return head


async def _answer_to_head(
    forwarder: AuthenticatedProxyForwarder, head: bytes, *, end: bool = True
) -> bytes:
    """Send `head` and, with `end`, the blank line that ends it; the first line the
    forwarder answers with (a 431's whole answer: it closes after it). A head that is
    refused is sent without its blank line: the forwarder refuses at the line that
    passes the cap, so nothing is left unread when it closes (a close with unread
    bytes may be a reset that takes the answer with it)."""
    reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
    try:
        async with asyncio.timeout(_BUDGET):
            writer.write(head + (b"\r\n" if end else b""))
            answer = await reader.readline()
            if answer.startswith(b"HTTP/1.1 431"):
                answer += await reader.read()
            return answer
    finally:
        writer.close()


_TOO_LARGE = b"HTTP/1.1 431 Request Header Fields Too Large\r\n\r\n"


@pytest.mark.asyncio
async def test_http_exactly_the_most_header_lines_is_still_forwarded():
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            answer = await _answer_to_head(
                forwarder, _CONNECT_LINE + _headers(_HEAD_LINES)
            )
    assert answer == _ESTABLISHED
    assert upstream.connections == 1
    assert len([n for n, _v in upstream.headers if n.startswith("x-")]) == _HEAD_LINES


@pytest.mark.asyncio
async def test_http_one_header_line_too_many_is_a_431_and_nothing_is_dialled():
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            answer = await _answer_to_head(
                forwarder, _CONNECT_LINE + _headers(_HEAD_LINES + 1), end=False
            )
    assert answer == _TOO_LARGE
    assert upstream.connections == 0


@pytest.mark.asyncio
async def test_http_a_head_of_exactly_the_most_bytes_is_still_forwarded():
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            answer = await _answer_to_head(forwarder, _head_of_size(_HEAD_BYTES))
    assert answer == _ESTABLISHED
    assert upstream.connections == 1


@pytest.mark.asyncio
async def test_http_a_head_one_byte_over_the_most_bytes_is_a_431_and_nothing_is_dialled():
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            answer = await _answer_to_head(
                forwarder, _head_of_size(_HEAD_BYTES + 1), end=False
            )
    assert answer == _TOO_LARGE
    assert upstream.connections == 0


@pytest.mark.asyncio
async def test_http_an_end_of_stream_never_continues_the_header_loop(monkeypatch):
    # Whatever the line reader decided, a b"" (EOF) it hands back ends the head: a
    # reader that returns it for ever is stopped here after 1000 calls and fails the
    # test, instead of being let spin (a loop that never awaits starves the event loop,
    # so no timeout can end it, and every pass kept a line: that grew to 62 GB).
    calls = 0

    async def endless_eof(_reader, _what, *, first_read=False):  # the real signature
        nonlocal calls
        calls += 1
        assert calls < 1000, "the header loop kept reading after an end of stream"
        return _CONNECT_LINE if calls == 1 else b""

    monkeypatch.setattr(
        AuthenticatedProxyForwarder, "_http_read_client_line", staticmethod(endless_eof)
    )
    forwarder = AuthenticatedProxyForwarder("http://user:pass@127.0.0.1:9")
    writer = _GoneWriter()
    async with asyncio.timeout(_BUDGET):
        await forwarder.handle_request(asyncio.StreamReader(), writer)
    assert calls == 2  # the request line, then the end of stream
    assert writer.closed
    # It ended as a hang-up (a debug line, no error): not through a TypeError from a
    # stub that no longer matches the real signature, or an assertion in the stub.
    assert _logged_errors() == "[]"


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        (_HEAD_LINES, b"HTTP/1.1 200 Connection Established"),
        (_HEAD_LINES + 1, b"HTTP/1.1 502 Bad Gateway"),
    ],
    ids=["at_the_most", "one_too_many"],
)
@pytest.mark.asyncio
async def test_http_the_upstreams_answer_to_connect_has_the_same_cap(extra, expected):
    # A finite, small answer: the status line, `extra` header lines, the blank line.
    reply = b"HTTP/1.1 200 OK\r\n" + _headers(extra) + b"\r\n"
    with FakeHttpProxyUpstream(connect_reply=reply) as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            answer = await _answer_to_head(forwarder, _CONNECT_LINE)
    assert answer.startswith(expected)


# --- The relay: only OUR OWN 1 s wait continues; the OS's timeout ends it -----------


@pytest.mark.parametrize(
    "stored",
    [
        TimeoutError(110, "Connection timed out"),
        TimeoutError("SSL shutdown timed out"),  # asyncio's own, no errno (sslproto.py)
    ],
    ids=["os_timeout_with_errno", "asyncio_timeout_without_errno"],
)
@pytest.mark.asyncio
async def test_pipe_a_timeout_stored_in_the_stream_ends_the_pipe_at_once(stored):
    # `StreamReader.set_exception` stores what the transport failed with, and `read`
    # raises it again at once, without suspending (asyncio/streams.py `read`: `if
    # self._exception is not None: raise self._exception`). A pipe that `continue`d on
    # it would never yield: a spin that starves every task. The reader is a real one;
    # a count stops a regression after 50 reads (it fails the test, it cannot hang it).
    reader = asyncio.StreamReader()
    reader.set_exception(stored)
    real_read, calls = reader.read, 0

    async def counted(n=-1):
        nonlocal calls
        calls += 1
        assert calls < 50, "the pipe kept reading a stored OS timeout"
        return await real_read(n)

    reader.read = counted
    event = asyncio.Event()
    async with asyncio.timeout(_BUDGET):
        await AuthenticatedProxyForwarder.pipe(reader, _GoneWriter(), event)
    assert calls == 1
    assert event.is_set()
    assert str(stored) in _logged_errors()


@pytest.mark.asyncio
async def test_pipe_its_own_one_second_wait_still_continues():
    # Guard: an idle tunnel is not an error. Data that arrives after the 1 s wait ran
    # out once is still relayed.
    reader = asyncio.StreamReader()
    loop = asyncio.get_running_loop()
    loop.call_later(1.3, reader.feed_data, b"late")
    loop.call_later(1.4, reader.feed_eof)
    writer = _GoneWriter(answers_before=5)
    async with asyncio.timeout(_BUDGET):
        await AuthenticatedProxyForwarder.pipe(reader, writer, asyncio.Event())
    assert writer.written == b"late"
    assert _logged_errors() == "[]"


# --- Item 2: the HTTP path waits as long for the CONNECT answer as the SOCKS5 path ----


async def _http_connect(forwarder: AuthenticatedProxyForwarder) -> tuple[bytes, float]:
    """Send a CONNECT; the first line the forwarder answers with, and how long it took."""
    reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
    started = time.monotonic()
    try:
        async with asyncio.timeout(_BUDGET):
            writer.write(_CONNECT)
            answer = await reader.readline()
            if answer.startswith(b"HTTP/1.1 504"):
                answer += await reader.read()
        return answer, time.monotonic() - started
    finally:
        writer.close()


@pytest.mark.asyncio
async def test_http_the_upstreams_connect_answer_waits_for_the_tunnel_bound(
    short_waits,
):
    # The proxy answers after it has reached the site: later than a read's 0.3 s, well
    # within the tunnel's 2 s. It used to be a 504 at the read bound.
    with FakeHttpProxyUpstream(answer_delay=0.9) as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            answer, elapsed = await _http_connect(forwarder)
    assert answer == _ESTABLISHED
    assert 0.8 <= elapsed < _BUDGET - 1, elapsed


@pytest.mark.asyncio
async def test_http_a_silent_upstream_is_a_504_at_the_tunnel_bound_and_a_named_warning(
    short_waits,
):
    with FakeHttpProxyUpstream(silent=True) as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            answer, elapsed = await _http_connect(forwarder)
        assert upstream.wait_served()
    # What the browser receives is unchanged: a 504, and then the connection closes.
    assert answer == _GATEWAY_TIMEOUT
    assert _TUNNEL - 0.1 <= elapsed < _BUDGET - 0.5, elapsed
    assert "HTTP CONNECT reply from upstream: nothing within 2s" in _logged_warnings()
    assert _logged_errors() == "[]"


@pytest.mark.asyncio
async def test_http_only_the_first_line_of_the_connect_answer_waits_for_the_tunnel_bound(
    short_waits,
):
    # The status line says the proxy reached the site; the headers behind it are
    # already on their way, so they are an ordinary read.
    with FakeHttpProxyUpstream(connect_reply=_ESTABLISHED) as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            answer, elapsed = await _http_connect(forwarder)
    assert answer == _GATEWAY_TIMEOUT
    assert _SHORT - 0.05 <= elapsed < _TUNNEL - 0.5, elapsed
    assert (
        "HTTP CONNECT reply headers from upstream: nothing within 0.3s"
        in _logged_warnings()
    )


@pytest.mark.asyncio
async def test_http_an_upstream_that_never_accepts_the_connection_is_a_named_warning(
    short_waits, monkeypatch
):
    with FakeHttpProxyUpstream() as upstream:
        real_open_connection = asyncio.open_connection

        async def hang_for_the_upstream(host=None, port=None, **kwargs):
            if port == upstream.port:
                await asyncio.Event().wait()
            return await real_open_connection(host, port, **kwargs)

        monkeypatch.setattr(asyncio, "open_connection", hang_for_the_upstream)
        async with _forwarding_to(upstream, "http") as forwarder:
            answer, elapsed = await _http_connect(forwarder)
    assert answer == _GATEWAY_TIMEOUT
    assert _SHORT - 0.05 <= elapsed < _TUNNEL - 0.5, elapsed
    assert "HTTP connect to upstream: nothing within 0.3s" in _logged_warnings()


@pytest.mark.asyncio
async def test_http_a_client_that_goes_silent_is_a_504_and_a_debug_line(
    short_waits, forwarder_records
):
    with FakeHttpProxyUpstream() as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            reader, writer = await asyncio.open_connection(
                forwarder.host, forwarder.port
            )
            try:
                async with asyncio.timeout(_BUDGET):
                    answer = await reader.read()
            finally:
                writer.close()
    assert answer == _GATEWAY_TIMEOUT  # unchanged: the browser is still answered
    # The client's own silence is not ours to warn about: one debug line, no more.
    assert _loud_lines(forwarder_records) == []
    assert any(
        "HTTP request line from the client: nothing within 0.3s" in line
        for line in _hang_up_lines(forwarder_records)
    )
    assert _logged_warnings() == "[]"
    assert upstream.connections == 0


@pytest.mark.asyncio
async def test_http_a_non_200_answer_from_the_upstream_is_still_a_502():
    # Guard: only the wait changed. An upstream that answers at once with a refusal.
    with FakeHttpProxyUpstream(
        connect_reply=b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n"
    ) as upstream:
        async with _forwarding_to(upstream, "http") as forwarder:
            answer, _elapsed = await _http_connect(forwarder)
    assert answer.startswith(b"HTTP/1.1 502 Bad Gateway")


# --- Item 3: the SOCKS5 leftovers ----------------------------------------------------


async def _socks_exchange(
    forwarder: AuthenticatedProxyForwarder, sends: bytes, size: int
) -> bytes:
    """Send `sends` as one write and read what the forwarder answers (`size` bytes at
    most, or to the end of the connection if it closes first)."""
    reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
    try:
        async with asyncio.timeout(_BUDGET):
            writer.write(sends)
            return await reader.read(size)
    finally:
        writer.close()


async def _greet_then(
    forwarder: AuthenticatedProxyForwarder, request: bytes, size: int
) -> bytes:
    """Greet, read the method reply, send `request`, and read the next `size` bytes
    (to the end of the connection if it closes first)."""
    reader, writer = await asyncio.open_connection(forwarder.host, forwarder.port)
    try:
        async with asyncio.timeout(_BUDGET):
            writer.write(_GREETING)
            assert await reader.readexactly(2) == b"\x05\x00"
            writer.write(request)
            data = b""
            # At most `size` bytes, and `read` returns b"" at EOF, which ends the loop;
            # the count caps it too, so a stand-in that trickles cannot hold it.
            for _ in range(size):
                if len(data) >= size or not (
                    chunk := await reader.read(size - len(data))
                ):
                    break
                data += chunk
            return data
    finally:
        writer.close()


@pytest.mark.asyncio
async def test_socks5_an_upstream_that_greets_with_another_version_is_refused():
    # A proxy whose answer to the greeting is version 4 is not speaking SOCKS5: what
    # follows would be sent to something that cannot read it.
    with FakeSocks5Upstream(greeting_version=4) as upstream:
        async with _forwarding_to(upstream, "socks5") as forwarder:
            answer = await _greet_then(forwarder, _REQUEST, len(_FAILURE_REPLY))
    assert answer == _FAILURE_REPLY
    # Only the greeting reached it: no credentials, no CONNECT request.
    assert bytes(upstream.received) == b"\x05\x01\x02"
    assert upstream.target is None
    assert "version 4, not 5" in _logged_errors()


@pytest.mark.asyncio
async def test_socks5_an_address_type_rfc_1928_does_not_define_is_answered_with_rep_8(
    forwarder_records,
):
    unknown = b"\x05\x01\x00\x07" + bytes(6)
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream, "socks5") as forwarder:
            answer = await _greet_then(forwarder, unknown, 100)
    # The reply, whole, and then the end of the connection (read to EOF).
    assert answer == _ADDRESS_TYPE_REPLY
    assert upstream.connections == 0
    # The client's fault, not the upstream's: a warning, not an error.
    assert "Unsupported SOCKS address type: 7" in _logged_warnings()
    assert _logged_errors() == "[]"
    assert _hang_up_lines(forwarder_records) == []


@pytest.mark.asyncio
async def test_socks5_a_greeting_that_is_not_version_5_is_closed_without_a_reply(
    short_waits,
):
    # RFC 1928 has no reply to a greeting that is not SOCKS5 (the method answer is a
    # SOCKS5 message). The connection ends at once, not after the read bound.
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream, "socks5") as forwarder:
            answer = await _socks_exchange(forwarder, b"\x04\x01\x00\x50", 100)
    assert answer == b""
    assert upstream.connections == 0
    assert "greeting has version 4, not 5" in _logged_warnings()
    assert _logged_errors() == "[]"


@pytest.mark.asyncio
async def test_socks5_a_request_that_is_not_version_5_gets_the_failure_reply():
    # The greeting was SOCKS5 and was answered as SOCKS5, so the client is told.
    wrong = b"\x04\x01\x00\x03\x0cexample.test\x01\xbb"
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream, "socks5") as forwarder:
            answer = await _greet_then(forwarder, wrong, 100)
    assert answer == _FAILURE_REPLY
    assert upstream.connections == 0
    assert "request has version 4, not 5" in _logged_warnings()
    assert _logged_errors() == "[]"


@pytest.mark.asyncio
async def test_socks5_a_whole_version_5_exchange_still_tunnels():
    # Guard for the three checks above: a well-formed client is served as before.
    with FakeSocks5Upstream() as upstream:
        async with _forwarding_to(upstream, "socks5") as forwarder:
            answer = await _greet_then(forwarder, _REQUEST, 10)
    assert answer == b"\x05\x00\x00\x01" + bytes(6)
    assert upstream.target == ("example.test", 443)
