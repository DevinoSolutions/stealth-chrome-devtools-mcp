"""``unlock``, ``status`` and the re-key after a write reach EVERY backend (T-22231).

A desktop can run several backends at once: an older release that was never stopped,
one per display context, one per build of the same release. ``singleton`` resolves ONE
of them for a client, so a key that went through that resolution could land in a
release the agent's session does not use (found live: ``unlock`` opened a 2.1.69
backend while the session ran 2.1.71). The census is ``cli_login._census``, the one
``lock``, ``destroy`` and the caller-Python gate already ask: every backend the registry
records, one request each, whatever its release.

* ``hand_key`` sends the key to each one and says what each did. A backend that refuses,
  is too old to have the vault routes or does not answer never stops the others.
* ``refresh`` after a write hands the new key to every backend that is currently
  unlocked, keeping each one's remaining time.
* ``status_lines`` reports every backend's lock state.

A backend that is dead (its process is gone) is not reported: it is not a backend.
Module scope imports only the standard library, like ``cli_login_site``.
"""

from __future__ import annotations

import base64
import sys
from http import HTTPStatus
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable

    from stealth_chrome_devtools_mcp.cli_login import _Answer

UNLOCKED, REFUSED, UNREACHABLE = "unlocked", "refused", "unreachable"


class Report(NamedTuple):
    """What one backend said. ``own`` is whether it is the release of this CLI."""

    version: str
    port: object
    state: str
    detail: str
    own: bool

    def text(self) -> str:
        more = f" ({self.detail})" if self.detail else ""
        return f"  {self.version} port {self.port}: {self.state}{more}"

    def line(self) -> str:
        """:meth:`text`, with the state in green when it is unlocked, and in yellow
        when it is anything but locked (refused, unreachable, no status)."""
        from stealth_chrome_devtools_mcp import cli_style

        if self.state == "locked":
            return self.text()
        paint = cli_style.ok if self.state.startswith(UNLOCKED) else cli_style.warn
        more = f" ({self.detail})" if self.detail else ""
        return f"  {self.version} port {self.port}: {paint(self.state)}{more}"


def _payload(answer: _Answer) -> dict[str, object]:
    try:
        payload = answer.reply.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def own_release() -> str:
    from stealth_chrome_devtools_mcp.embedded import singleton

    return singleton._server_version()


def _each(
    path: str,
    method: str,
    body: object,
    describe: Callable[[_Answer], tuple[str, str]],
) -> list[Report]:
    """One :class:`Report` per living backend: ``describe`` turns its answer into a
    ``(state, detail)``; a backend nobody could ask is ``unreachable``."""
    from stealth_chrome_devtools_mcp.cli_login import _ask_one, _census

    own = own_release()
    entries, notes = _census()
    reports: list[Report] = []
    for entry in entries:
        version, port = str(entry.get("version", "?")), entry.get("port")
        got = _ask_one(entry, path, method, body)
        if got is None:  # dead: not a backend
            continue
        if isinstance(got, str):
            reports.append(Report(version, port, UNREACHABLE, got, version == own))
            continue
        state, detail = describe(got)
        reports.append(Report(version, port, state, detail, version == own))
    reports.extend(Report("?", "?", UNREACHABLE, note, False) for note in notes)
    return reports


def _key_body(key: bytes, ttl_seconds: object) -> dict[str, object]:
    return {"key": base64.b64encode(key).decode("ascii"), "ttl_seconds": ttl_seconds}


def _unlock_result(answer: _Answer) -> tuple[str, str]:
    code, payload = answer.reply.status_code, _payload(answer)
    if code == HTTPStatus.OK:
        count = payload.get("entries")
        return UNLOCKED, f"{count} login{'' if count == 1 else 's'}"
    if code in (HTTPStatus.NOT_FOUND, HTTPStatus.METHOD_NOT_ALLOWED):
        return REFUSED, f"too old: it has no vault routes (HTTP {code})"
    if code == HTTPStatus.UNAUTHORIZED:
        return REFUSED, "it refused this shell's token (HTTP 401)"
    if code == HTTPStatus.CONFLICT and isinstance(payload.get("error"), str):
        return REFUSED, f"it refused the key: {payload['error']}"
    return REFUSED, f"HTTP {code}"


def hand_key(key: bytes, ttl_seconds: float | None) -> list[Report]:
    """Hand *key* to every backend; one report each (none when no backend runs)."""
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    return _each(
        vault_routes.UNLOCK_PATH,
        "POST",
        _key_body(key, ttl_seconds),
        _unlock_result,
    )


def refresh(key: bytes) -> None:
    """After a write: every backend that holds the vault unlocked gets the key again
    so it registers the new passwords at once, keeping its remaining time (a limited
    unlock must not become unlimited here). A locked or dead backend is left alone;
    one that does not take it is named on stderr."""
    from stealth_chrome_devtools_mcp.cli_login import _ask_one, _census
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    entries, _notes = _census()
    for entry in entries:
        asked = _ask_one(entry, vault_routes.STATUS_PATH)
        if asked is None or isinstance(asked, str):
            continue
        state = _payload(asked)
        if (
            asked.reply.status_code != HTTPStatus.OK
            or state.get("unlocked") is not True
        ):
            continue
        body = _key_body(key, state.get("expires_in"))
        sent = _ask_one(entry, vault_routes.UNLOCK_PATH, "POST", body)
        if sent is not None and not isinstance(sent, str):
            if sent.reply.status_code == HTTPStatus.OK:
                continue
            why = f"HTTP {sent.reply.status_code}"
        else:
            why = "it did not answer"
        from stealth_chrome_devtools_mcp import cli_style

        note = (
            f"note: the backend {entry.get('version', '?')} on port "
            f"{entry.get('port')} did not take the new vault ({why}); run "
            "`stealthy login unlock` again"
        )
        sys.stderr.write(cli_style.warn(note, sys.stderr) + "\n")


def _status_result(here: bool) -> Callable[[_Answer], tuple[str, str]]:
    def describe(answer: _Answer) -> tuple[str, str]:
        if answer.reply.status_code != HTTPStatus.OK:
            code = answer.reply.status_code
            return f"no vault status (HTTP {code}; a release before vault mode?)", ""
        state = _payload(answer)
        if not state.get("unlocked"):
            text = "locked"
        elif state.get("expires_in") is None:
            text = "unlocked until it exits"
        else:
            text = f"unlocked, {float(str(state['expires_in'])):.0f}s left"
        if state.get("exists") is not here:
            text += (
                f"; it and this shell disagree about whether a vault exists "
                f"(shell: {here}, backend: {state.get('exists')}), so they use "
                "different home directories"
            )
        return text, ""

    return describe


def status_reports(here: bool) -> list[Report]:
    """Every backend's lock state, as :class:`Report` (state is the sentence)."""
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    return _each(vault_routes.STATUS_PATH, "GET", None, _status_result(here))
