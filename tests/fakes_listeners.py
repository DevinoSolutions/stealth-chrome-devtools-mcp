"""Real loopback listeners, built from the standard library, for the backend-proof tests.

A listener that is not our backend (a "squatter") and a listener that is, each a REAL
socket on ``127.0.0.1`` that the product's own ``httpx`` clients connect to, so what is
pinned is what a client sees on the wire and not what a double says it saw:

* :func:`answers_200_to_everything` - a stranger that is polite to anything;
* :func:`speaks_garbage` - bytes that are not HTTP;
* :func:`resets_the_connection` - accepts, reads the request, answers with a TCP reset;
* :func:`never_answers` - accepts, reads the request, then says nothing (bounded);
* :func:`backend_like` - the answers of a backend of this release (the proof, the
  pid in it, our own 401 to an anonymous request, the MCP ``initialize`` for a request
  that carries the token) with an optional delay before it answers the proof, so a
  backend that is only SLOW can be told from a stranger;
* :func:`older_backend` - a backend from before the proof existed, in its two shapes
  (it has no proof route, and it answers an anonymous request 200 or its own 401).

Every wait is bounded (socket timeouts, ``hold`` caps) because the suite has no global
timeout. No test logic lives here (``fakes``' rule); the signatures are in
``fakes.__all__``.
"""

from __future__ import annotations

import json
import os
import socket
import struct
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import backend_token as bt

if TYPE_CHECKING:
    from collections.abc import Callable

#: Longest a connection is served for: a stuck test cannot leave a thread behind.
_SERVE_SECONDS = 20.0


@dataclass
class Request:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    @property
    def authorization(self) -> str | None:
        return self.headers.get("authorization")


@dataclass
class RawListener:
    """A loopback TCP listener; ``behave(conn, request, listener)`` answers each
    connection once (the connection is closed afterwards: ``Connection: close``)."""

    behave: Callable[[socket.socket, Request, RawListener], None]
    seen: list[Request] = field(default_factory=list)
    stopped: threading.Event = field(default_factory=threading.Event)

    def __post_init__(self) -> None:
        self._sock = socket.socket()
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp/"

    @property
    def tokens(self) -> list[Request]:
        """The requests that carried a bearer token."""
        return [r for r in self.seen if r.authorization]

    @property
    def proofs(self) -> list[Request]:
        return [r for r in self.seen if r.path.startswith(bt.PROOF_PATH)]

    def close(self) -> None:
        self.stopped.set()
        self._sock.close()

    def _accept(self) -> None:
        while not self.stopped.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(_SERVE_SECONDS)
                request = _read_request(conn)
                if request is None:
                    return
                self.seen.append(request)
                self.behave(conn, request, self)
            except OSError:
                return


def _read_request(conn: socket.socket) -> Request | None:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            return None
        data += chunk
        if len(data) > 1 << 20:
            return None
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    method, path, _version = lines[0].split(" ", 2)
    headers = {
        k.strip().lower(): v.strip()
        for k, _, v in (line.partition(":") for line in lines[1:])
    }
    wanted = int(headers.get("content-length", "0") or 0)
    while len(body) < wanted:
        chunk = conn.recv(4096)
        if not chunk:
            break
        body += chunk
    return Request(method, path, headers, body)


def reply(
    conn: socket.socket,
    status: int,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> None:
    head = [f"HTTP/1.1 {status} X", f"Content-Length: {len(body)}", "Connection: close"]
    head += [f"{k}: {v}" for k, v in (headers or {}).items()]
    conn.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin-1") + body)


def _json_reply(conn: socket.socket, request: Request, result: object) -> None:
    sent = json.loads(request.body or b"{}")
    body = json.dumps({"jsonrpc": "2.0", "id": sent.get("id", 0), "result": result})
    reply(
        conn,
        200,
        body.encode(),
        {"Content-Type": "application/json", "mcp-session-id": "s-1"},
    )


def answers_200_to_everything(
    conn: socket.socket, request: Request, _listener: RawListener
) -> None:
    """A stranger that answers every request 200, the proof request included."""
    if request.method == "POST" and request.path.startswith("/mcp"):
        _json_reply(conn, request, {})
    else:
        reply(conn, 200, b"{}", {"Content-Type": "application/json"})


def speaks_garbage(
    conn: socket.socket, _request: Request, _listener: RawListener
) -> None:
    """Answers with bytes that are not HTTP."""
    conn.sendall(b"\x00\x01 this is not http \xff\xfe\r\n\r\n")


def resets_the_connection(
    conn: socket.socket, _request: Request, _listener: RawListener
) -> None:
    """Reads the request and answers with a TCP reset."""
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))


def never_answers(
    conn: socket.socket, _request: Request, listener: RawListener
) -> None:
    """Reads the request and says nothing until the listener is closed, or for
    :data:`_SERVE_SECONDS`, whichever comes first."""
    listener.stopped.wait(_SERVE_SECONDS)


def backend_like(
    secret: str,
    token: str,
    *,
    proof_delay: float = 0.0,
    pid: int | None = None,
) -> Callable[[socket.socket, Request, RawListener], None]:
    """The answers of a backend of this release on THIS listener's port: the proof
    (signed for the port the socket is bound to, with ``pid`` in it, this process's by
    default, which does hold the listening socket), our own 401 to a request without
    the token, and ``initialize`` (200, a session id) to one with it. ``proof_delay``
    holds the proof back, which is a backend that is only slow."""
    bearer = f"Bearer {token}"
    pid = os.getpid() if pid is None else pid

    def behave(conn: socket.socket, request: Request, listener: RawListener) -> None:
        if request.path.startswith(bt.PROOF_PATH):
            if proof_delay:
                listener.stopped.wait(proof_delay)
            nonce = request.path.split("nonce=", 1)[1]
            body = bt.proof_of(secret, listener.port, nonce).encode("ascii")
            reply(
                conn,
                200,
                body,
                {
                    "Content-Type": "text/plain",
                    bt.PID_HEADER: str(pid),
                    bt.PID_PROOF_HEADER: bt.pid_proof_of(
                        secret, listener.port, nonce, pid
                    ),
                },
            )
        elif request.authorization != bearer:
            reply(
                conn,
                401,
                bt.UNAUTHORIZED_BODY,
                {"Content-Type": "application/json", "WWW-Authenticate": bt.SCHEME},
            )
        elif request.method == "POST":
            _json_reply(conn, request, {"serverInfo": {"name": "backend-like"}})
        else:
            reply(conn, 200, b"{}", {"Content-Type": "application/json"})

    return behave


def older_backend(
    *, enforces_token: bool, token: str = ""
) -> Callable[[socket.socket, Request, RawListener], None]:
    """A backend from before the proof route (2.1.70 and earlier): the proof request
    is answered 404 (2.1.39 and earlier, which have no token either:
    ``enforces_token=False``) or with its own 401 (2.1.40 to 2.1.70), and the MCP
    endpoint accepts the token it was given, or any request when it enforces none."""
    bearer = f"Bearer {token}"

    def behave(conn: socket.socket, request: Request, _listener: RawListener) -> None:
        if enforces_token and request.authorization != bearer:
            reply(
                conn,
                401,
                bt.UNAUTHORIZED_BODY,
                {"Content-Type": "application/json", "WWW-Authenticate": bt.SCHEME},
            )
        elif request.path.startswith(bt.PROOF_PATH):
            reply(conn, 404, b"not found")
        elif request.method == "POST":
            _json_reply(conn, request, {"serverInfo": {"name": "older-backend"}})
        else:
            reply(conn, 200, b"{}", {"Content-Type": "application/json"})

    return behave
