"""Real loopback UPSTREAM proxies, built from the standard library, for the forwarder's tests.

``AuthenticatedProxyForwarder`` sends a username and a password to an upstream proxy.
What it sends is what a real proxy would check, so the tests that pin it read the BYTES
an upstream received on a real socket and not what the forwarder says it sent:

* :class:`FakeHttpProxyUpstream` - answers a ``CONNECT`` with ``200`` and records every
  header it received (``Proxy-Authorization`` above all), then echoes the tunnel;
* :class:`FakeSocks5Upstream` - negotiates username/password (RFC 1929) and records the
  ULEN, UNAME, PLEN and PASSWD bytes exactly as they arrived, then echoes the tunnel.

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
_MAX_HEADER_BYTES = 65536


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
        while not self._stop.is_set() and time.monotonic() < deadline:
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
        while not self._stop.is_set():
            try:
                data = conn.recv(4096)
            except TimeoutError:
                continue
            if not data:
                return
            conn.sendall(data)


class FakeHttpProxyUpstream(_LoopbackUpstream):
    """An HTTP proxy that accepts any request, records its headers, and tunnels."""

    def __init__(self) -> None:
        super().__init__()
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
        conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        self._echo(conn)


class FakeSocks5Upstream(_LoopbackUpstream):
    """A SOCKS5 proxy that demands username/password (RFC 1929) and tunnels.

    ``auth_status`` is the STATUS byte it answers the credentials with (0 accepts them,
    anything else refuses). What it received is kept as raw bytes, with the lengths the
    client declared, so a length that disagrees with the bytes is visible.
    """

    def __init__(self, auth_status: int = 0) -> None:
        super().__init__()
        self.auth_status = auth_status
        self.auth_version: int | None = None
        self.declared_username_length: int | None = None
        self.username = b""
        self.declared_password_length: int | None = None
        self.password = b""
        self.target: tuple[str, int] | None = None

    def _behave(self, conn: socket.socket) -> None:
        _version, method_count = _read_exactly(conn, 2)
        _read_exactly(conn, method_count)
        conn.sendall(b"\x05\x02")
        self.auth_version, self.declared_username_length = _read_exactly(conn, 2)
        self.username = _read_exactly(conn, self.declared_username_length)
        self.declared_password_length = _read_exactly(conn, 1)[0]
        self.password = _read_exactly(conn, self.declared_password_length)
        self._served.set()
        conn.sendall(bytes([1, self.auth_status]))
        if self.auth_status != 0:
            return
        _version, _command, _reserved, address_type = _read_exactly(conn, 4)
        if address_type == 0x03:
            length = _read_exactly(conn, 1)[0]
            host = _read_exactly(conn, length).decode("ascii")
        else:
            host = _read_exactly(conn, 4).hex()
        port = int.from_bytes(_read_exactly(conn, 2), "big")
        self.target = (host, port)
        conn.sendall(b"\x05\x00\x00\x01" + bytes(4) + bytes(2))
        self._echo(conn)
