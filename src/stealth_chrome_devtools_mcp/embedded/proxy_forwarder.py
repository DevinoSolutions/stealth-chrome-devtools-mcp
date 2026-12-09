"""Authenticated proxy forwarding for browser launch proxies."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import socket
import ssl
from ssl import SSLContext
from struct import pack, unpack
from typing import TYPE_CHECKING, TypeVar
from urllib.parse import urlparse

from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.proxy_utils import (
    check_credentials_fit,
    decode_userinfo,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable

_T = TypeVar("_T")

#: How long `close` waits for the listener's connections to end.
CLOSE_BUDGET_SECONDS = 2.0
#: How long any ONE read of a request (from the client or from the upstream proxy)
#: may wait before the forwarder answers for it: the HTTP path's 504, the SOCKS5
#: path's failure reply (the upstream's answer to a CONNECT excepted, below).
REQUEST_TIMEOUT_SECONDS = 5.0
#: How long opening the connection to the upstream proxy may take.
UPSTREAM_CONNECT_TIMEOUT_SECONDS = 30.0
#: How long an upstream (SOCKS5 or HTTP) may take to answer the CONNECT request. It
#: answers only after it has reached the site, so this is the proxy's own dial, not a
#: read. Kept apart from `UPSTREAM_CONNECT_TIMEOUT_SECONDS` (OUR dial of the proxy):
#: two waits that can be tuned apart.
UPSTREAM_TUNNEL_TIMEOUT_SECONDS = 30.0
_HTTP_REQUEST_LINE_MIN_PARTS = 3
_MAX_PORT = 65535
#: The most one line of a request may be (the client's request line and headers).
_MAX_LINE_BYTES = 8192
#: The most header lines, and the most bytes in all of them, one message head may have,
#: from the client or from the upstream's answer to CONNECT: Apache's own default count
#: (`LimitRequestFields` 100) and a total (64 KiB) an order of magnitude above what a
#: browser's CONNECT carries. A head past either is refused, so no peer that keeps
#: sending well-formed lines can make the forwarder hold them without limit.
_MAX_HEADER_LINES = 100
_MAX_HEAD_BYTES = 65536
_SOCKS5_AUTH_NONE = 0
_SOCKS5_AUTH_USERNAME_PASSWORD = 2
_SOCKS5_VERSION = 5
#: RFC 1928: the upstream's METHOD answer "none of the methods you offered".
_SOCKS5_NO_ACCEPTABLE_METHOD = 0xFF
_SOCKS5_ATYP_IPV4 = 0x01
_SOCKS5_ATYP_DNS = 0x03
_SOCKS5_ATYP_IPV6 = 0x04
#: RFC 1928 reply (version 5, REP 1 "general SOCKS server failure", ATYP IPv4,
#: 0.0.0.0:0): what a client is told when the forwarder cannot get it a tunnel. SOCKS5
#: carries no text, so which stage failed is in the log, not in the reply.
_SOCKS5_FAILURE_REPLY = pack("!BBBB", 5, 1, 0, _SOCKS5_ATYP_IPV4) + bytes(6)
#: The same with REP 8 "address type not supported": what a client is told when its
#: request names an ATYP that RFC 1928 does not define.
_SOCKS5_ADDRESS_TYPE_REPLY = pack("!BBBB", 5, 8, 0, _SOCKS5_ATYP_IPV4) + bytes(6)


def _free_port() -> int:
    """Return a free loopback TCP port for the local proxy listener."""
    free_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    free_socket.bind(("127.0.0.1", 0))
    free_socket.listen(5)
    port = free_socket.getsockname()[1]
    free_socket.close()
    return port


def _port_is_forbidden(port: int) -> bool:
    """True iff the OS refuses us ``port`` OUTRIGHT — a permission verdict,
    never a "someone is using it right now" one.

    The question a CONNECT probe cannot ask (``singleton._port_is_foreign_held``
    is one): it only ever sees ports someone LISTENS on. A port inside a
    Windows excluded/reserved range (Hyper-V/WinNAT reserve them — ``netsh
    interface ipv4 show excludedportrange protocol=tcp``) has no listener at
    all, reads "free" to every such probe, and still fails bind with
    ``[Errno 13] ... [winerror 10013] ... forbidden by its access
    permissions``. uvicorn then dies INSIDE the spawned backend, where the
    parent sees only a backend that never comes up — Sentry
    STEALTH-CHROME-DEVTOOLS-MCP-2J, an external user's box on 2.0.6 whose MCP
    server never started because ``singleton.DEFAULT_PORT`` was reserved.

    ONLY ``PermissionError`` counts — errno 13, exactly what that report
    shows. Every other bind failure (EADDRINUSE above all) answers False,
    deliberately:

      * it is a TRANSIENT, contended fact, and every proxy in a startup herd
        asks this at once. A probe that treated "in use" as disqualifying
        would collide with the OTHER proxies' momentary probe sockets and
        scatter the herd across private ports nothing will ever bind —
        measured, not theorised (tests/test_startup_herd.py went from 23s
        green to a 240s hard timeout on exactly that mistake);
      * "occupied" already belongs to ``singleton._port_is_foreign_held``,
        and OUR OWN backend legitimately occupies its own port — diverting a
        healthy restart off it would undo plan_M8 SSA1.5.

    A permission verdict has neither problem: it is structural to the machine,
    identical for every process, and stable across a herd.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))
    except PermissionError:
        return True
    except OSError:
        # In use, or any other transient refusal - not this question. See above.
        return False
    finally:
        probe.close()
    return False


def bindable_port(preferred: int, *, force_new: bool = False) -> int:
    """A loopback port we can actually bind: ``preferred`` when the OS permits
    it, else a fresh OS-assigned one from `_free_port`.

    The port-ACQUISITION half of the F-509 fallback, kept beside the picker it
    delegates to. The port-SELECTION policy — which port to prefer, and when a
    conflict or a foreign occupant forces a move — stays whole in
    ``singleton._select_backend_port``, which passes its verdict as
    ``force_new`` rather than re-deriving anything here.
    """
    if force_new:
        return _free_port()
    if not _port_is_forbidden(preferred):
        return preferred
    replacement = _free_port()
    logging.getLogger("stealth.proxy").warning(
        "port %s is reserved on this machine (bind forbidden); using %s instead",
        preferred,
        replacement,
    )
    return replacement


def _named_timeout(error: TimeoutError, what: str, limit: float) -> TimeoutError:
    """The `TimeoutError` to raise for a wait that ended with `error`: it names the
    stage (`what`, protocol first: "SOCKS5 greeting reply") either way. Our own
    `asyncio.timeout` running out has no errno and says how long it waited; the OS's
    own timeout (ETIMEDOUT, WinError 10060) has one, keeps its text and the errno that
    makes the log an error, not a warning, because the connection failed rather than
    idled."""
    if error.errno is not None:
        return TimeoutError(error.errno, f"{what}: {error.strerror}")
    return TimeoutError(f"{what}: nothing within {limit:g}s")


async def _bounded(limit: float, what: str, awaitable: Awaitable[_T]) -> _T:
    """Await `awaitable` for at most `limit` seconds, or raise the `TimeoutError`
    `_named_timeout` makes of it: the one bounded wait, for the HTTP path and the
    SOCKS5 path alike."""
    try:
        async with asyncio.timeout(limit):
            return await awaitable
    except TimeoutError as error:
        raise _named_timeout(error, what, limit) from error


def _head_is_full(lines: int, size: int, line: bytes) -> bool:
    """True iff keeping `line` as one more of a message head's header lines would
    pass `_MAX_HEADER_LINES` or `_MAX_HEAD_BYTES` (`lines` and `size`: what is held)."""
    return lines >= _MAX_HEADER_LINES or size + len(line) > _MAX_HEAD_BYTES


class _SocksUpstreamRefusalError(Exception):
    """The upstream SOCKS5 proxy answered in a way that ends this tunnel."""


class _SocksClientRequestError(Exception):
    """The client's SOCKS5 greeting or request cannot be served. `reply` is what the
    client is told before the connection ends: None where RFC 1928 has no reply to
    give (the greeting is not SOCKS5 at all)."""

    def __init__(self, message: str, reply: bytes | None) -> None:
        super().__init__(message)
        self.reply = reply


class _ClientSilentError(TimeoutError):
    """The CLIENT has said nothing since it connected: our wait for its FIRST read
    (the SOCKS5 greeting, the HTTP request line) ran out. A browser's idle spare
    socket. Silence later in a request is an ordinary `TimeoutError`: it is a parser
    of ours waiting for bytes the client never owed."""


def _first_read_silence(error: TimeoutError) -> TimeoutError:
    """`error`, a wait for the client's first read that ended: `_ClientSilentError`
    when it is our own wait running out, itself when it is the OS's (errno set)."""
    if error.errno is not None:
        return error
    return _ClientSilentError(*error.args)


class _ClientHungUpError(Exception):
    """The client closed or reset its connection before we were done with it (before
    its request was whole, or before we could answer it). Neither the upstream nor we
    failed, so this is not an error: both listeners end it with one debug line."""


class AuthenticatedProxyForwarder:
    """Forward local unauthenticated proxy traffic to an authenticated
    upstream proxy."""

    def __init__(
        self,
        proxy_server: str,
        ssl_context: SSLContext | None = None,
    ) -> None:
        """
        Initialize an authenticated proxy forwarder.

        Args:
            proxy_server (str): Upstream proxy URL with credentials. The username
                and password are percent-encoded as a URL carries them and are
                decoded once here (``proxy_utils.decode_userinfo``); a pair the
                scheme cannot carry is refused (``check_credentials_fit``).
            ssl_context (Optional[SSLContext]): SSL context for HTTPS upstream proxies.
        """
        raw_value = proxy_server.strip()
        normalized_value = raw_value if "://" in raw_value else f"http://{raw_value}"
        parsed = urlparse(normalized_value)

        if not parsed.scheme:
            raise ValueError("Proxy URL is missing a scheme")
        if not parsed.hostname:
            raise ValueError("Proxy URL is missing a hostname")
        if parsed.port is None:
            raise ValueError("Proxy URL is missing a port")
        if parsed.username is None or parsed.password is None:
            raise ValueError("Proxy URL must include both username and password")

        username = decode_userinfo(parsed.username)
        password = decode_userinfo(parsed.password)
        check_credentials_fit(parsed.scheme, username, password)

        self.server: asyncio.AbstractServer | None = None
        #: The connection handlers still running: `close` ends them (see there).
        self._handlers: set[asyncio.Task] = set()
        #: Set by `close`: a connection accepted before it whose handler only starts
        #: afterwards is not served (it is in no snapshot of `_handlers`).
        self._closing = False
        self.ssl_context = ssl_context
        self.scheme = parsed.scheme
        self.use_ssl = parsed.scheme == "https"
        self.username = username
        self.password = password
        self.fw_host = parsed.hostname
        self.fw_port = parsed.port
        self.host = "127.0.0.1"
        self.port = _free_port()

        if self.scheme.startswith("http"):
            self._proxy_server = f"http://{self.host}:{self.port}"
        else:
            # Chrome has no ``socks5h``/``socks`` URI scheme: it gets socks5.
            self._proxy_server = f"socks5://{self.host}:{self.port}"

    @property
    def proxy_server(self) -> str:
        """Return the local proxy address exposed to the browser."""
        return self._proxy_server

    async def start(self) -> None:
        """Start the local authenticated proxy forwarder."""
        if self.server is not None:
            return

        self._closing = False
        self.server = await asyncio.start_server(
            self.handle_request,
            host=self.host,
            port=self.port,
        )
        await self.server.start_serving()
        debug_logger.log_info(
            "proxy_forwarder",
            "start",
            f"Started {self.scheme} forwarder on {self.proxy_server}",
            {"upstream_host": self.fw_host, "upstream_port": self.fw_port},
        )

    async def close(self) -> None:
        """Stop the local authenticated proxy forwarder."""
        if self.server is None:
            return

        server, self.server = self.server, None
        self._closing = True
        server.close()
        # Python 3.12.1+: `wait_closed` waits for every connection, and Chrome's
        # CONNECT tunnels outlive a close that was cancelled before the browser
        # went (T-9551). Drop them (3.13+), then bound the wait. `asyncio.timeout`
        # and not `wait_for`: 3.11's `wait_for` can swallow a late cancel.
        close_clients = getattr(server, "close_clients", None)
        if close_clients is not None:
            close_clients()
        # A handler can be inside a read that no closed socket wakes (the upstream's
        # reply), and one still pending when the loop goes is "Task was destroyed
        # but it is pending" (T-24790): end each, and wait for it, with the rest.
        handlers = [task for task in self._handlers if not task.done()]
        for task in handlers:
            task.cancel()
        try:
            async with asyncio.timeout(CLOSE_BUDGET_SECONDS):
                await asyncio.gather(*handlers, return_exceptions=True)
                await server.wait_closed()
        except TimeoutError:
            debug_logger.log_warning(
                "proxy_forwarder",
                "close",
                f"Forwarder on {self.proxy_server} was still closing after "
                f"{CLOSE_BUDGET_SECONDS:g}s; gave up waiting",
            )
            return
        debug_logger.log_info(
            "proxy_forwarder",
            "close",
            f"Stopped forwarder on {self.proxy_server}",
        )

    async def handle_request(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """
        Route an incoming local proxy connection to the scheme-specific handler.

        Args:
            reader (asyncio.StreamReader): Local client reader.
            writer (asyncio.StreamWriter): Local client writer.
        """
        if self._closing:
            await self._close_writer(writer)
            return
        if (task := asyncio.current_task()) is not None:
            self._handlers.add(task)
            task.add_done_callback(self._handlers.discard)
        try:
            if self.scheme.startswith("socks"):
                await self._handle_socks_request(reader, writer)
                return

            if self.scheme.startswith("http"):
                await self._handle_http_request(reader, writer)
                return

            raise ValueError(f"Unsupported proxy scheme: {self.scheme}")  # noqa: TRY301  plan_M4ph1
        except _ClientHungUpError as error:
            # A browser drops its spare connections before it uses them: nothing failed.
            self._log_client_gone(error)
            await self._close_writer(writer)
        except Exception as error:  # noqa: BLE001  DEBT(F-181)
            debug_logger.log_error(
                "proxy_forwarder",
                "handle_request",
                error,
                {"scheme": self.scheme},
            )
            await self._close_writer(writer)

    async def _handle_http_request(  # noqa: C901,PLR0911,PLR0912,PLR0915  PERMANENT(stable-but-complex per stage0/metrics)
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """
        Forward an HTTP CONNECT tunnel through an authenticated upstream HTTP proxy.

        Args:
            reader (asyncio.StreamReader): Local client reader.
            writer (asyncio.StreamWriter): Local client writer.
        """
        remote_writer: asyncio.StreamWriter | None = None
        pipe_tasks: list[asyncio.Task] = []
        header_lines: list[bytes] = []

        try:
            request_line = await self._http_read_client_line(
                reader, "request line", first_read=True
            )
            if len(request_line) > _MAX_LINE_BYTES:
                await self._write_and_close(
                    writer,
                    b"HTTP/1.1 431 Request Header Fields Too Large\r\n\r\n",
                )
                return

            request_line_text = request_line.decode("utf-8", errors="ignore")
            parts = request_line_text.split()
            if len(parts) < _HTTP_REQUEST_LINE_MIN_PARTS:
                await self._write_and_close(writer, b"HTTP/1.1 400 Bad Request\r\n\r\n")
                return

            method = parts[0].upper()
            target_host_port = parts[1]
            if method == "CONNECT":
                if ":" not in target_host_port:
                    await self._write_and_close(
                        writer,
                        b"HTTP/1.1 400 Bad Request\r\n\r\n",
                    )
                    return

                host, port_text = target_host_port.rsplit(":", 1)
                try:
                    port = int(port_text)
                except ValueError as error:
                    raise ValueError(
                        f"Invalid target port: {target_host_port}"
                    ) from error
                if not host or port < 1 or port > _MAX_PORT:
                    raise ValueError(f"Invalid target endpoint: {target_host_port}")  # noqa: TRY301  plan_M4ph1

            head_bytes = len(request_line)
            while True:
                header = await self._http_read_client_line(reader, "headers")
                if not header:
                    # EOF never continues this loop, whatever the helper checked.
                    raise _ClientHungUpError("the client closed inside its headers")  # noqa: TRY301  PERMANENT(caught by handle_request, the one place a hang-up is logged)
                if header in {b"\r\n", b"\n"}:
                    break
                if len(header) > _MAX_LINE_BYTES or _head_is_full(
                    len(header_lines), head_bytes, header
                ):
                    await self._write_and_close(
                        writer,
                        b"HTTP/1.1 431 Request Header Fields Too Large\r\n\r\n",
                    )
                    return
                header_lines.append(header)
                head_bytes += len(header)

            connection_args = {"host": self.fw_host, "port": self.fw_port}
            if self.use_ssl:
                connection_args["ssl"] = (
                    self.ssl_context or ssl.create_default_context()
                )

            remote_reader, remote_writer = await _bounded(
                UPSTREAM_CONNECT_TIMEOUT_SECONDS,
                "HTTP connect to upstream",
                asyncio.open_connection(**connection_args),
            )

            credentials = f"{self.username}:{self.password}"
            encoded_credentials = base64.b64encode(credentials.encode()).decode("ascii")
            remote_writer.write(request_line)
            for header in header_lines:
                header_text = header.decode("utf-8", errors="ignore").lower()
                if header_text.startswith("proxy-authorization:"):
                    continue
                remote_writer.write(header)
            remote_writer.write(
                f"Proxy-Authorization: Basic {encoded_credentials}\r\n".encode()
            )
            if method == "CONNECT":
                remote_writer.write(b"Proxy-Connection: Keep-Alive\r\n")
            remote_writer.write(b"\r\n")
            await remote_writer.drain()

            if method == "CONNECT":
                # The upstream answers only after it has reached the site.
                response_line = await _bounded(
                    UPSTREAM_TUNNEL_TIMEOUT_SECONDS,
                    "HTTP CONNECT reply from upstream",
                    remote_reader.readline(),
                )
                if not response_line:
                    await self._write_and_close(
                        writer,
                        b"HTTP/1.1 502 Bad Gateway\r\n\r\n",
                    )
                    return

                reply_lines, reply_bytes = 0, len(response_line)
                while True:
                    header = await _bounded(
                        REQUEST_TIMEOUT_SECONDS,
                        "HTTP CONNECT reply headers from upstream",
                        remote_reader.readline(),
                    )
                    if not header or header in {b"\r\n", b"\n"}:
                        break
                    if _head_is_full(reply_lines, reply_bytes, header):
                        await self._write_and_close(
                            writer, b"HTTP/1.1 502 Bad Gateway\r\n\r\n"
                        )
                        return
                    reply_lines += 1
                    reply_bytes += len(header)

                response_text = response_line.decode("utf-8", errors="ignore")
                if "200" not in response_text:
                    await self._write_and_close(
                        writer,
                        b"HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain\r\n\r\n"
                        b"Upstream proxy rejected the connection\r\n",
                    )
                    return

                await self._answer_client(
                    writer, b"HTTP/1.1 200 Connection Established\r\n\r\n"
                )

            event = asyncio.Event()
            pipe_tasks = [
                asyncio.create_task(self.pipe(remote_reader, writer, event)),
                asyncio.create_task(self.pipe(reader, remote_writer, event)),
            ]
            await asyncio.gather(*pipe_tasks)
        except TimeoutError as error:
            # 504 for every wait that ran out, the client's own silence included: the
            # stage and its limit are in the log, which the reply has no room for.
            self._log_failure(error, client=isinstance(error, _ClientSilentError))
            await self._write_and_close(writer, b"HTTP/1.1 504 Gateway Timeout\r\n\r\n")
        except Exception:
            raise
        finally:
            for task in pipe_tasks:
                if not task.done():
                    task.cancel()
            if pipe_tasks:
                await asyncio.gather(*pipe_tasks, return_exceptions=True)
            await self._close_writer(remote_writer, writer)

    async def _handle_socks_request(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """
        Forward a SOCKS5 tunnel through an authenticated upstream SOCKS proxy.

        Every wait is bounded: `REQUEST_TIMEOUT_SECONDS` per read, as the HTTP path's
        are, `UPSTREAM_CONNECT_TIMEOUT_SECONDS` to dial the proxy and
        `UPSTREAM_TUNNEL_TIMEOUT_SECONDS` for its answer to the CONNECT. Once the
        client has its request in, an upstream that times out, refuses, hangs up or
        answers off-protocol is answered with `_SOCKS5_FAILURE_REPLY`. When the
        client itself is the one that is silent there is nothing to answer, and the
        connection just ends; so does one whose greeting is not SOCKS5 (RFC 1928 has
        no reply to give it). A request it cannot serve is answered: a version that
        is not 5 with REP 1, an address type RFC 1928 does not define with REP 8. A
        client that hangs up is `_ClientHungUpError`, not a failure. The stage is in
        the log either way.

        Args:
            reader (asyncio.StreamReader): Local client reader.
            writer (asyncio.StreamWriter): Local client writer.
        """
        remote_writer: asyncio.StreamWriter | None = None
        try:
            try:
                await self._socks_read_greeting(reader)
                await self._answer_client(writer, pack("!BB", _SOCKS5_VERSION, 0))
                request = await self._socks_read_request(reader)
            except (asyncio.IncompleteReadError, ConnectionError) as error:
                raise _ClientHungUpError(
                    f"the client closed in the middle of its SOCKS5 request: {error}"
                ) from error
            except TimeoutError as error:
                self._log_failure(error, client=isinstance(error, _ClientSilentError))
                return
            except _SocksClientRequestError as error:
                self._log_failure(error)
                if error.reply is not None:
                    await self._answer_client(writer, error.reply)
                return

            try:
                remote_reader, remote_writer = await self._socks_open_upstream()
                reply = await self._socks_upstream_exchange(
                    remote_reader, remote_writer, request
                )
            except (
                TimeoutError,
                _SocksUpstreamRefusalError,
                OSError,
                asyncio.IncompleteReadError,
                ValueError,
            ) as error:
                self._log_failure(error)
                await self._answer_client(writer, _SOCKS5_FAILURE_REPLY)
                return

            await self._answer_client(writer, reply)
            if reply[1] != 0:
                return

            event = asyncio.Event()
            await asyncio.gather(
                self.pipe(remote_reader, writer, event),
                self.pipe(reader, remote_writer, event),
            )
        finally:
            await self._close_writer(remote_writer, writer)

    def _log_client_gone(self, error: Exception) -> None:
        """A client that hung up, or never finished its request: one debug line. A
        browser opens spare connections to the proxy and leaves them idle or drops
        them, so nothing here failed."""
        debug_logger.log_debug(
            "proxy_forwarder", "client_hung_up", f"{self.scheme}: {error}"
        )

    def _log_failure(self, error: Exception, *, client: bool = False) -> None:
        """What ends a connection's setup, for both listeners; `client` says the
        wait was for the client. The client's own silence (our wait running out) is
        `_log_client_gone`, and a request it sent that cannot be served is a warning.
        An UPSTREAM wait running out is a warning too (a slow site), and the HTTP path
        answers it with a 504. Anything else, an OS-level timeout included, is an
        error."""
        context = {"scheme": self.scheme}
        # Our own wait running out has no errno; the OS's timeout (a failed dial) has.
        timed_out = isinstance(error, TimeoutError) and error.errno is None
        if client and timed_out:
            self._log_client_gone(error)
        elif timed_out:
            debug_logger.log_warning(
                "proxy_forwarder", "timeout", str(error), context, error=error
            )
        elif isinstance(error, _SocksClientRequestError):
            debug_logger.log_warning(
                "proxy_forwarder", "client_request", str(error), context
            )
        else:
            debug_logger.log_error("proxy_forwarder", "failure", error, context)

    async def _socks_open_upstream(
        self,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Dial the upstream proxy within `UPSTREAM_CONNECT_TIMEOUT_SECONDS`."""
        return await _bounded(
            UPSTREAM_CONNECT_TIMEOUT_SECONDS,
            "SOCKS5 connect to upstream",
            asyncio.open_connection(host=self.fw_host, port=self.fw_port),
        )

    @staticmethod
    async def _socks_read(
        stream: asyncio.StreamReader,
        size: int,
        what: str,
        bound: float | None = None,
    ) -> bytes:
        """Read exactly `size` bytes within `bound` seconds (default
        `REQUEST_TIMEOUT_SECONDS`), or raise a `TimeoutError` that names what was
        being waited for."""
        limit = REQUEST_TIMEOUT_SECONDS if bound is None else bound
        return await _bounded(limit, f"SOCKS5 {what}", stream.readexactly(size))

    @classmethod
    async def _socks_read_address(
        cls,
        stream: asyncio.StreamReader,
        atyp: int,
        what: str,
    ) -> bytes:
        """Read the ADDR and PORT that follow an ATYP, as they arrived."""
        if atyp == _SOCKS5_ATYP_IPV4:
            address = await cls._socks_read(stream, 4, what)
        elif atyp == _SOCKS5_ATYP_IPV6:
            address = await cls._socks_read(stream, 16, what)
        elif atyp == _SOCKS5_ATYP_DNS:
            length = await cls._socks_read(stream, 1, what)
            address = length + await cls._socks_read(stream, length[0], what)
        else:
            raise ValueError(f"Unsupported SOCKS address type: {atyp}")
        return address + await cls._socks_read(stream, 2, what)

    @classmethod
    async def _socks_read_greeting(cls, reader: asyncio.StreamReader) -> None:
        """The client's greeting: its version, which must be 5, and the methods it
        offers (whatever they are, the forwarder answers "no authentication": the
        credentials are the upstream's)."""
        try:
            first = await cls._socks_read(reader, 2, "greeting from the client")
        except TimeoutError as error:
            raise _first_read_silence(error) from error
        version, num_methods = unpack("!BB", first)
        if version != _SOCKS5_VERSION:
            raise _SocksClientRequestError(
                f"SOCKS client greeting has version {version}, not 5", None
            )
        await cls._socks_read(reader, num_methods, "methods from the client")

    @classmethod
    async def _socks_read_request(cls, reader: asyncio.StreamReader) -> bytes:
        """The client's whole CONNECT request, as it arrived."""
        what = "request from the client"
        head = await cls._socks_read(reader, 4, what)
        if head[0] != _SOCKS5_VERSION:
            raise _SocksClientRequestError(
                f"SOCKS client request has version {head[0]}, not 5",
                _SOCKS5_FAILURE_REPLY,
            )
        try:
            return head + await cls._socks_read_address(reader, head[3], what)
        except ValueError as error:
            raise _SocksClientRequestError(
                str(error), _SOCKS5_ADDRESS_TYPE_REPLY
            ) from error

    async def _socks_upstream_exchange(
        self,
        remote_reader: asyncio.StreamReader,
        remote_writer: asyncio.StreamWriter,
        request: bytes,
    ) -> bytes:
        """Greet the upstream, authenticate, send `request`, and return the
        upstream's whole answer to it (to be handed to the client as it came)."""
        read = self._socks_read
        remote_writer.write(pack("!BBB", request[0], 1, _SOCKS5_AUTH_USERNAME_PASSWORD))
        await remote_writer.drain()
        version, method = unpack("!BB", await read(remote_reader, 2, "greeting reply"))
        if version != _SOCKS5_VERSION:
            raise _SocksUpstreamRefusalError(
                f"SOCKS upstream answered the greeting with version {version}, not 5"
            )
        if method == _SOCKS5_NO_ACCEPTABLE_METHOD:
            raise _SocksUpstreamRefusalError(
                "SOCKS upstream accepts none of the methods offered "
                "(username/password): no acceptable method"
            )
        if method not in {_SOCKS5_AUTH_NONE, _SOCKS5_AUTH_USERNAME_PASSWORD}:
            raise _SocksUpstreamRefusalError(
                f"SOCKS upstream chose method {method:#04x}, which was not offered"
            )

        if method == _SOCKS5_AUTH_USERNAME_PASSWORD:
            # RFC 1929: version, then each length (in BYTES, 1-255: the
            # constructor refused anything else) in front of its field.
            username = self.username.encode()
            password = self.password.encode()
            remote_writer.write(
                bytes([1, len(username)]) + username + bytes([len(password)]) + password
            )
            await remote_writer.drain()
            _, auth_result = unpack(
                "!BB", await read(remote_reader, 2, "authentication reply")
            )
            if auth_result != 0:
                raise _SocksUpstreamRefusalError(
                    f"SOCKS upstream authentication failed: {auth_result}"
                )

        remote_writer.write(request)
        await remote_writer.drain()
        # Only the 4-byte head waits for the proxy to reach the site; the address
        # and port that follow it are already on their way.
        what = "connect reply"
        head = await read(remote_reader, 4, what, UPSTREAM_TUNNEL_TIMEOUT_SECONDS)
        return head + await self._socks_read_address(remote_reader, head[3], what)

    @staticmethod
    async def pipe(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        event: asyncio.Event,
    ) -> None:
        """
        Relay bytes between two streams until either side closes.

        Args:
            reader (asyncio.StreamReader): Source stream.
            writer (asyncio.StreamWriter): Destination stream.
            event (asyncio.Event): Shared completion signal.
        """
        while not event.is_set():
            try:
                async with asyncio.timeout(1) as wait:
                    data = await reader.read(2**16)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
            except TimeoutError as error:
                if wait.expired():
                    continue  # our own 1 s wait: look at `event` again
                # Any other TimeoutError is the stream's (an OS timeout, ETIMEDOUT or
                # WinError 10060, or asyncio's own "SSL shutdown timed out"), stored
                # there: `read` raises it again at once, without suspending, so
                # continuing would spin and starve the whole event loop. If it is
                # raised just as our own wait expires, this pass continues and the
                # next one, whose wait is new and not expired, ends here.
                debug_logger.log_error("proxy_forwarder", "pipe", error)
                break
            except Exception as e:  # noqa: BLE001  DEBT(F-181)
                debug_logger.log_debug("proxy_forwarder", "pipe", str(e))
                break
        event.set()

    @staticmethod
    async def _write_and_close(
        writer: asyncio.StreamWriter,
        payload: bytes,
    ) -> None:
        """
        Write a terminal response and close a stream.

        Args:
            writer (asyncio.StreamWriter): Stream writer to close.
            payload (bytes): Response payload to write before closing.
        """
        await AuthenticatedProxyForwarder._answer_client(writer, payload)
        await AuthenticatedProxyForwarder._close_writer(writer)

    @staticmethod
    async def _answer_client(writer: asyncio.StreamWriter, payload: bytes) -> None:
        """Write `payload` to the client. One that has already gone (a reset, a broken
        pipe) is `_ClientHungUpError`: the answer had nowhere to go, nothing failed."""
        try:
            writer.write(payload)
            await writer.drain()
        except ConnectionError as error:
            raise _ClientHungUpError(
                f"the client closed before it could be answered: {error}"
            ) from error

    @staticmethod
    async def _http_read_client_line(
        reader: asyncio.StreamReader, what: str, *, first_read: bool = False
    ) -> bytes:
        """One whole line of the client's request, within `REQUEST_TIMEOUT_SECONDS`.
        `readline` hands back what it has when the client closes, so a line with no
        newline is a client that hung up in the middle of its request (nothing at
        all is one that hung up before it): `_ClientHungUpError`, never a request
        to forward to the upstream."""
        try:
            line = await _bounded(
                REQUEST_TIMEOUT_SECONDS,
                f"HTTP {what} from the client",
                reader.readline(),
            )
        except TimeoutError as error:
            if first_read:
                raise _first_read_silence(error) from error
            raise
        except ConnectionError as error:
            raise _ClientHungUpError(
                f"the client closed in the middle of its request ({what}): {error}"
            ) from error
        if not line.endswith(b"\n"):
            raise _ClientHungUpError(
                f"the client closed in the middle of its request ({what})"
            )
        return line

    @staticmethod
    async def _close_writer(*writers: asyncio.StreamWriter | None) -> None:
        """
        Close stream writers that are still open: every one is closed FIRST, then
        each is waited for, so a wait that is cancelled (the close budget ran out)
        cannot leave a later writer, the client's, open.

        Args:
            *writers (asyncio.StreamWriter | None): Stream writers to close; None
                is skipped.
        """
        closing = [w for w in writers if w is not None and not w.is_closing()]
        for writer in closing:
            writer.close()
        for writer in closing:
            with contextlib.suppress(OSError, ConnectionError, BrokenPipeError):
                await writer.wait_closed()
