"""Real loopback UPSTREAM proxies, built from the standard library, for the forwarder's tests.

``AuthenticatedProxyForwarder`` sends a username and a password to an upstream proxy.
What it sends is what a real proxy would check, so the tests that pin it read the BYTES
an upstream received on a real socket and not what the forwarder says it sent:

* :class:`FakeHttpProxyUpstream` - answers a ``CONNECT`` with ``200`` and records every
  header it received (``Proxy-Authorization`` above all), then echoes the tunnel; it can
  instead answer late, say something else, or never answer (T-26241);
* :class:`FakeSocks5Upstream` - negotiates username/password (RFC 1929) and records the
  ULEN, UNAME, PLEN and PASSWD bytes exactly as they arrived, then echoes the tunnel; it
  can instead answer "no acceptable method", fall silent at any stage, or fail the
  CONNECT (T-24790), or answer the greeting with a wrong version byte (T-26241), and
  keeps every byte the client sent.

Both listen on ``127.0.0.1`` on an ephemeral port, serve each connection on its own
daemon thread, and bound every wait (socket timeouts, a serving cap), because the suite
has no global timeout. No test logic lives here (``fakes``' rule).
"""

from __future__ import annotations

import base64
import contextlib
import socket
import threading
import time
from typing import Self

#: Longest the listener serves for: a stuck test cannot leave a thread behind.
_SERVE_SECONDS = 20.0
#: Longest any one read or write on a connection may wait.
_IO_SECONDS = 3.0
#: How often a tunnel that is only echoing looks up to see whether the listener stopped.
_POLL_SECONDS = 0.1
_MAX_HEADER_BYTES = 131072
#: Hard caps next to the deadlines: the most connections a listener accepts, and the
#: most bytes one connection may echo or be recorded reading, however long it runs.
_MAX_CONNECTIONS = 100
_MAX_CONNECTION_BYTES = 1 << 20


def _read_exactly(conn: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise ConnectionError("peer closed before the expected bytes arrived")
        data += chunk
    return data


class _LoopbackUpstream:
    """A loopback listener whose connections are served by ``_behave``."""

    def __init__(self) -> None:
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(5)
        self._listener.settimeout(0.1)
        self.port: int = self._listener.getsockname()[1]
        self.connections = 0
        self._stop = threading.Event()
        self._served = threading.Event()
        self._threads: list[threading.Thread] = []
        self._accepting = threading.Thread(target=self._accept_loop, daemon=True)

    def __enter__(self) -> Self:
        self._accepting.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._accepting.join(timeout=5)
        for thread in self._threads:
            thread.join(timeout=5)
        self._listener.close()

    def wait_served(self, timeout: float = 5.0) -> bool:
        """True once a connection has been served up to the point it records."""
        return self._served.wait(timeout)

    def _accept_loop(self) -> None:
        deadline = time.monotonic() + _SERVE_SECONDS
        while (
            not self._stop.is_set()
            and time.monotonic() < deadline
            and self.connections < _MAX_CONNECTIONS
        ):
            try:
                conn, _ = self._listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self.connections += 1
            thread = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            self._threads.append(thread)
            thread.start()

    def _serve(self, conn: socket.socket) -> None:
        conn.settimeout(_IO_SECONDS)
        try:
            with contextlib.suppress(OSError):
                self._behave(conn)
        finally:
            conn.close()

    def _behave(self, conn: socket.socket) -> None:
        raise NotImplementedError

    def _echo(self, conn: socket.socket) -> None:
        """Send back what arrives until the peer closes or the listener stops."""
        conn.settimeout(_POLL_SECONDS)
        deadline, echoed = time.monotonic() + _SERVE_SECONDS, 0
        while (
            not self._stop.is_set()
            and time.monotonic() < deadline
            and echoed < _MAX_CONNECTION_BYTES
        ):
            try:
                data = conn.recv(4096)
            except TimeoutError:
                continue
            if not data:
                return
            echoed += len(data)
            conn.sendall(data)


#: What an HTTP proxy answers a CONNECT it has carried out with.
HTTP_CONNECT_ESTABLISHED = b"HTTP/1.1 200 Connection Established\r\n\r\n"


class FakeHttpProxyUpstream(_LoopbackUpstream):
    """An HTTP proxy that accepts any request, records its headers, and tunnels.

    More ways to behave, each a thing a real upstream does (T-26241): ``answer_delay``
    is how long it takes, in seconds, to answer the CONNECT (a proxy that is still
    reaching the site); ``silent`` makes it never answer, and keep the connection open
    until the listener stops; ``connect_reply`` is what it answers with instead of
    ``HTTP_CONNECT_ESTABLISHED``.
    """

    def __init__(
        self,
        *,
        answer_delay: float = 0.0,
        silent: bool = False,
        connect_reply: bytes = HTTP_CONNECT_ESTABLISHED,
    ) -> None:
        super().__init__()
        self.answer_delay = answer_delay
        self.silent = silent
        self.connect_reply = connect_reply
        self.request_line = ""
        #: Every header as received: ``(lower-cased name, value)``, in order.
        self.headers: list[tuple[str, str]] = []

    @property
    def proxy_authorization(self) -> list[str]:
        """The value of every ``Proxy-Authorization`` header that arrived."""
        return [value for name, value in self.headers if name == "proxy-authorization"]

    def basic_credentials(self) -> bytes:
        """The bytes inside the one ``Proxy-Authorization: Basic`` header, decoded."""
        values = self.proxy_authorization
        assert len(values) == 1, f"expected one Proxy-Authorization, got {len(values)}"
        scheme, _, token = values[0].partition(" ")
        assert scheme == "Basic", scheme
        return base64.b64decode(token, validate=True)

    def _behave(self, conn: socket.socket) -> None:
        data = b""
        while b"\r\n\r\n" not in data and len(data) < _MAX_HEADER_BYTES:
            chunk = conn.recv(4096)
            if not chunk:
                return
            data += chunk
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        lines = head.split("\r\n")
        self.request_line = lines[0]
        for line in lines[1:]:
            name, _, value = line.partition(":")
            self.headers.append((name.strip().lower(), value.strip()))
        self._served.set()
        if self.silent:
            self._stop.wait(_SERVE_SECONDS)
            return
        if self.answer_delay:
            self._stop.wait(self.answer_delay)
        conn.sendall(self.connect_reply)
        self._echo(conn)


#: RFC 1928 method answer meaning "none of the methods you offered is acceptable".
NO_ACCEPTABLE_METHOD = 0xFF
#: The stages a :class:`FakeSocks5Upstream` can stop answering at, in the order they come.
SILENT_STAGES = ("greeting", "auth", "connect")


class FakeSocks5Upstream(_LoopbackUpstream):
    """A SOCKS5 proxy that demands username/password (RFC 1929) and tunnels.

    ``auth_status`` is the STATUS byte it answers the credentials with (0 accepts them,
    anything else refuses). What it received is kept as raw bytes, with the lengths the
    client declared, so a length that disagrees with the bytes is visible.

    More ways to misbehave, each a thing a real upstream does:

    * ``method`` is the METHOD byte it answers the greeting with (2 is username/password;
      ``NO_ACCEPTABLE_METHOD`` is "none of those"). After that answer it reads whatever the
      client still sends until the client closes, so a client that goes on to send a
      CONNECT request anyway shows up in ``received``;
    * ``silent_at`` is one of ``SILENT_STAGES``: it reads what the client sent up to that
      stage and then answers NOTHING, and keeps the connection open (a proxy that has hung,
      not one that has closed) until the listener stops;
    * ``hang_up`` makes ``silent_at`` close the connection instead of holding it open;
    * ``connect_status`` is the REP byte of its answer to the CONNECT request, and
      ``connect_tail`` the ATYP, BND.ADDR and BND.PORT that follow it (IPv4 by default;
      a domain or an IPv6 address are the other two ATYPs a real proxy answers with);
      ``after_reply`` is what it sends in the same write right behind that answer.

    * ``greeting_version`` is the VER byte of its answer to the greeting (5, as RFC 1928
      says; anything else is a proxy that does not speak SOCKS5).

    ``received`` is every byte the client sent on the connection, in order.
    """

    def __init__(
        self,
        auth_status: int = 0,
        *,
        method: int = 2,
        silent_at: str | None = None,
        hang_up: bool = False,
        connect_status: int = 0,
        connect_tail: bytes = b"\x01" + bytes(6),
        after_reply: bytes = b"",
        greeting_version: int = 5,
    ) -> None:
        super().__init__()
        assert silent_at is None or silent_at in SILENT_STAGES, silent_at
        self.auth_status = auth_status
        self.method = method
        self.silent_at = silent_at
        self.hang_up = hang_up
        self.connect_status = connect_status
        self.connect_tail = connect_tail
        self.after_reply = after_reply
        self.greeting_version = greeting_version
        self.received = bytearray()
        self.auth_version: int | None = None
        self.declared_username_length: int | None = None
        self.username = b""
        self.declared_password_length: int | None = None
        self.password = b""
        self.target: tuple[str, int] | None = None

    def _take(self, conn: socket.socket, size: int) -> bytes:
        data = _read_exactly(conn, size)
        self.received += data
        return data

    def _hang(self) -> None:
        """Say nothing, and keep the connection open (or, with ``hang_up``, close it)
        until the listener stops."""
        self._served.set()
        if not self.hang_up:
            self._stop.wait(_SERVE_SECONDS)

    def _read_until_closed(self, conn: socket.socket) -> None:
        try:
            while len(self.received) < _MAX_CONNECTION_BYTES and (
                chunk := conn.recv(4096)
            ):
                self.received += chunk
        finally:
            self._served.set()

    def _behave(self, conn: socket.socket) -> None:
        _version, method_count = self._take(conn, 2)
        self._take(conn, method_count)
        if self.silent_at == "greeting":
            return self._hang()
        conn.sendall(bytes([self.greeting_version, self.method]))
        if self.method == 2:
            self._authenticate(conn)
            if self.auth_status != 0 or self.silent_at == "auth":
                return None
        elif self.method != 0:
            return self._read_until_closed(conn)
        self._served.set()
        _version, _command, _reserved, address_type = self._take(conn, 4)
        if address_type == 0x03:
            length = self._take(conn, 1)[0]
            host = self._take(conn, length).decode("ascii")
        else:
            host = self._take(conn, 16 if address_type == 0x04 else 4).hex()
        port = int.from_bytes(self._take(conn, 2), "big")
        self.target = (host, port)
        if self.silent_at == "connect":
            return self._hang()
        conn.sendall(
            bytes([5, self.connect_status, 0]) + self.connect_tail + self.after_reply
        )
        if self.connect_status == 0:
            self._echo(conn)
        return None

    def _authenticate(self, conn: socket.socket) -> None:
        """RFC 1929: read the credentials, then answer with ``auth_status``."""
        self.auth_version, self.declared_username_length = self._take(conn, 2)
        self.username = self._take(conn, self.declared_username_length)
        self.declared_password_length = self._take(conn, 1)[0]
        self.password = self._take(conn, self.declared_password_length)
        if self.silent_at == "auth":
            self._hang()
            return
        self._served.set()
        conn.sendall(bytes([1, self.auth_status]))
