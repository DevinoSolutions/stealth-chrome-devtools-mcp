"""One nodriver connection is opened once, however many callers ask at once (T-26669).

nodriver's ``Connection.aopen`` (``connection.py``:226) reads ``self.socket``, awaits
``websockets.connect``, then stores the socket and starts ``_listener``. Nothing
orders two callers: ``Connection.send`` calls ``attach`` and so ``aopen`` for any
connection that is not open yet, so two first sends on one fresh tab (a tool call and
the captcha watcher meeting the same new tab, say) each open a socket. When both
connects finish in the same loop turn, both listeners start after the second socket
is stored and read THAT socket. The second ``recv`` raises ``ConcurrencyError``
without yielding, nodriver's listener logs it and loops (``connection.py``:485), and
the event loop never runs again: every browser of the backend stops answering.

Seen twice in CI on 2026-12-10 (a Linux captcha test, a macOS ``new_tab``), each a
frozen test and about a million log lines. Reproduced with two concurrent ``aopen``
calls on one connection: 2 sockets, both listeners on the kept one.

The fix is the order nodriver lacks: ``aopen`` runs under a per-connection lock, so
the second caller waits and then finds the socket open. Only the open is ordered;
sends are untouched. Installed where the other launch defaults are
(``browser_connect.install`` and ``cdp_attach.config_for``).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast

from nodriver.core.connection import Connection

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_MARKER = "_stealth_opened_once"
_LOCK = "_stealth_open_lock"


def _lock(connection: Connection) -> asyncio.Lock:
    """The connection's own open lock, made on first use (no await, so two callers
    in one loop turn get the same one)."""
    found = vars(connection).get(_LOCK)
    if found is None:
        found = vars(connection)[_LOCK] = asyncio.Lock()
    return cast("asyncio.Lock", found)


def installed() -> bool:
    """Is the ordering in place on the class nodriver will construct?"""
    return hasattr(Connection.aopen, _MARKER)


def install() -> None:
    """Order every nodriver connection's open. Idempotent."""
    if installed():
        return
    original = cast("Callable[[Connection], Awaitable[None]]", Connection.aopen)

    async def aopen(self: Connection) -> None:
        async with _lock(self):
            await original(self)

    setattr(aopen, _MARKER, original)
    Connection.aopen = aopen  # ty: ignore[invalid-assignment]
