"""One nodriver connection is opened once, however many callers ask at once (T-26669).

nodriver's ``Connection.aopen`` checks ``self.socket``, awaits the websocket connect,
then stores the socket and starts the listener. Two callers that both arrive before
either connect has finished each open a socket; when both resume in the same loop
turn, both listeners read the SAME socket, and the second one's ``recv`` raises
``ConcurrencyError`` without ever yielding. nodriver logs it and loops, so the event
loop never runs again. Seen twice in CI on 2026-12-10 (about a million log lines and
a frozen test each time).

The fake socket here raises exactly what ``websockets`` raises for a second ``recv``,
and stops the spin after a few rounds so a failing run ends instead of hanging.
"""

from __future__ import annotations

import asyncio

import pytest
import websockets
from nodriver.core import connection as nodriver_connection

from stealth_chrome_devtools_mcp.embedded import (
    browser_connect,
    cdp_attach,
    connection_open,
)

SPIN_LIMIT = 20


class FakeSocket:
    close_code = None

    def __init__(self) -> None:
        self.listening = 0
        self.refused = 0

    async def recv(self) -> str:
        if self.listening:
            self.refused += 1
            if self.refused > SPIN_LIMIT:
                raise asyncio.CancelledError
            raise websockets.exceptions.ConcurrencyError(
                "cannot call recv while another coroutine is already running recv"
            )
        self.listening += 1
        try:
            await asyncio.Event().wait()
        finally:
            self.listening -= 1
        return ""

    async def close(self) -> None:
        return None

    async def wait_closed(self) -> None:
        return None


class Sockets(list):
    """Every socket ``websockets.connect`` handed out, in order."""

    fail_next = False


@pytest.fixture
def sockets(monkeypatch):
    opened = Sockets()

    async def connect(_url, **_kwargs):
        await asyncio.sleep(0)
        if opened.fail_next:
            opened.fail_next = False
            raise OSError("connect refused")
        opened.append(FakeSocket())
        return opened[-1]

    monkeypatch.setattr(nodriver_connection.websockets, "connect", connect)
    return opened


def _connection() -> nodriver_connection.Connection:
    connection = nodriver_connection.Connection()
    connection.websocket_url = "ws://127.0.0.1:1/devtools/browser/x"
    return connection


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_two_callers_at_once_open_one_socket_and_one_listener(sockets):
    connection_open.install()
    connection = _connection()
    try:
        await asyncio.gather(connection.aopen(), connection.aopen())
        await _settle()

        assert len(sockets) == 1
        assert connection.socket is sockets[0]
        assert sockets[0].listening == 1
        assert sockets[0].refused == 0
    finally:
        await connection.aclose()


async def test_a_failed_connect_does_not_hold_the_next_caller(sockets):
    connection_open.install()
    connection = _connection()
    sockets.fail_next = True
    try:
        with pytest.raises(OSError, match="connect refused"):
            await connection.aopen()
        async with asyncio.timeout(2):
            await connection.aopen()

        assert len(sockets) == 1
        assert connection.socket is sockets[0]
    finally:
        await connection.aclose()


async def test_a_caller_cancelled_while_waiting_leaves_the_opener_alone(sockets):
    connection_open.install()
    connection = _connection()
    try:
        first = asyncio.create_task(connection.aopen())
        second = asyncio.create_task(connection.aopen())
        await asyncio.sleep(0)
        second.cancel()
        await first
        with pytest.raises(asyncio.CancelledError):
            await second
        await _settle()

        assert len(sockets) == 1
        assert sockets[0].listening == 1
    finally:
        await connection.aclose()


async def test_a_closed_connection_is_opened_again(sockets):
    connection_open.install()
    connection = _connection()
    try:
        await connection.aopen()
        await connection.aclose()
        await asyncio.gather(connection.aopen(), connection.aopen())
        await _settle()

        assert len(sockets) == 2
        assert connection.socket is sockets[1]
        assert sockets[1].listening == 1
    finally:
        await connection.aclose()


def test_install_is_idempotent():
    connection_open.install()
    once = nodriver_connection.Connection.aopen
    connection_open.install()

    assert nodriver_connection.Connection.aopen is once
    assert connection_open.installed()


@pytest.fixture
def uninstalled(monkeypatch):
    """``Connection.aopen`` as nodriver ships it, put back after the test."""
    connection_open.install()
    raw = getattr(nodriver_connection.Connection.aopen, connection_open._MARKER)
    monkeypatch.setattr(nodriver_connection.Connection, "aopen", raw)
    assert not connection_open.installed()


def test_the_spawn_path_installs_it(uninstalled):
    browser_connect.install()

    assert connection_open.installed()


def test_the_attach_path_installs_it(uninstalled):
    cdp_attach.config_for(None, 9222, headless=True)

    assert connection_open.installed()
