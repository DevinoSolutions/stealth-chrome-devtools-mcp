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
import json
import sys
from datetime import datetime, timezone
from http import HTTPStatus
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Callable

    from stealth_chrome_devtools_mcp.cli_login import _Answer

UNLOCKED, REFUSED, UNREACHABLE = "unlocked", "refused", "unreachable"
#: What :func:`add_through` came to: the first three end the add, ``DECLINED`` does not.
ADDED, EXISTS, FULL, DECLINED = "added", "exists", "full", "declined"
#: What :func:`edit_through` came to; ``DECLINED`` leaves the passphrase path.
EDITED, MISSING, WIDENS, INVALID = "edited", "missing", "widens", "invalid"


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


def unlocked_backend() -> dict[str, object] | None:
    """The census entry of a backend that is THIS CLI's release, says a vault exists
    and holds it unlocked (an expired unlock reads as locked), else ``None``. A backend
    of another release is not asked at all: this build's route is the only one whose
    behaviour this build knows."""
    from stealth_chrome_devtools_mcp.cli_login import _ask_one, _census
    from stealth_chrome_devtools_mcp.embedded import vault_routes, vault_store

    own, vault = own_release(), vault_store.vault_id()
    for entry in _census()[0]:
        if entry.get("version") != own:
            continue
        asked = _ask_one(entry, vault_routes.STATUS_PATH)
        if asked is None or isinstance(asked, str):
            continue
        state = _payload(asked)
        if (
            asked.reply.status_code == HTTPStatus.OK
            and state.get("unlocked") is True
            and state.get("exists") is True
            and vault is not None  # no id of ours matches a backend that sent none
            and state.get("vault") == vault  # the CLI's own file, not another home's
        ):
            return entry
    return None


def add_through(
    backend: dict[str, object], label: str, entry: dict[str, object]
) -> tuple[str, str]:
    """Send a NEW login to *backend*, which holds the key: ``(ADDED, "")``,
    ``(EXISTS | FULL, why)`` when the vault refused it for good, or ``(DECLINED, why)``
    for anything else (locked meanwhile, tainted, an older route, no answer): the
    caller then asks for the passphrase and nothing was written."""
    from stealth_chrome_devtools_mcp.cli_login import _ask_one
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    # `frozen` is the backend's to set: a request that names it is refused there
    sent = {key: value for key, value in entry.items() if key != "frozen"}
    since = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
    asked = _ask_one(
        backend, vault_routes.ADD_PATH, "POST", {"label": label, "entry": sent}
    )
    if asked is None:
        return DECLINED, "it is gone"
    if isinstance(asked, str):  # a timeout is not a refusal: the write may have landed
        return (ADDED, "") if _recorded_add(label, since) else (DECLINED, asked)
    return _add_outcome(asked.reply.status_code, _payload(asked))


def _recorded_add(label: str, since: str) -> bool:
    """Whether the audit log (plain text, beside the vault) says ``label`` was added at
    or after ``since``: what a backend that did not answer in time may have done."""
    from stealth_chrome_devtools_mcp.embedded import vault_store

    try:
        lines = vault_store.AUDIT_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for line in reversed(lines[-200:]):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(row, dict)
            and row.get("label") == label
            and row.get("outcome") == "added"
            and str(row.get("time", "")) >= since
        ):
            return True
    return False


def _add_outcome(code: int, payload: dict[str, object]) -> tuple[str, str]:
    reason, error = payload.get("reason"), payload.get("error")
    if code == HTTPStatus.OK and payload.get("added") is True:
        return ADDED, ""
    if code == HTTPStatus.CONFLICT:
        if reason in (EXISTS, FULL):
            return str(reason), str(error)
        if reason == "locked":
            return DECLINED, "the unlock ended"
        if isinstance(error, str):
            return DECLINED, error
    return DECLINED, f"HTTP {code}"


def _where_sentence(payload: dict[str, object]) -> str:
    """Where the password may be typed, from an ``edit`` answer's ``hosts`` and
    ``login_url_host`` (``""`` when the backend named none: an older one)."""
    from stealth_chrome_devtools_mcp.embedded import vault_site

    hosts = payload.get("hosts")
    page = payload.get("login_url_host")
    if not isinstance(hosts, list) or not hosts:
        return ""
    return vault_site.gate_text(
        "",
        [str(h) for h in hosts],
        page if isinstance(page, str) else None,
    )


def edit_through(
    backend: dict[str, object], label: str, changes: dict[str, object]
) -> tuple[str, str]:
    """Send a change to an EXISTING login to *backend*, which holds the key:
    ``(EDITED, where)`` (*where*: one sentence saying where the password may now be
    typed, or ``""`` from a backend that did not say), ``(MISSING | WIDENS | INVALID,
    why)`` when the vault refused it for good, or ``(DECLINED, why)`` for anything else
    (locked meanwhile, tainted, an older route, no answer; nothing was changed). The
    backend writes the file and already holds the new key, so no :func:`refresh`
    follows. ``None`` values are not sent."""
    from stealth_chrome_devtools_mcp.cli_login import _ask_one
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    sent = {field: value for field, value in changes.items() if value is not None}
    asked = _ask_one(
        backend, vault_routes.EDIT_PATH, "POST", {"label": label, "changes": sent}
    )
    if asked is None:
        return DECLINED, "it is gone"
    if isinstance(asked, str):
        return DECLINED, asked
    return _edit_outcome(asked.reply.status_code, _payload(asked))


def _edit_outcome(code: int, payload: dict[str, object]) -> tuple[str, str]:
    reason, error = payload.get("reason"), payload.get("error")
    if code == HTTPStatus.OK and payload.get("edited") is True:
        return EDITED, _where_sentence(payload)
    if code == HTTPStatus.CONFLICT:
        if reason in (MISSING, WIDENS, INVALID):
            return str(reason), str(error)
        if reason == "locked":
            return DECLINED, "the unlock ended"
        if isinstance(error, str):
            return DECLINED, error
    return DECLINED, f"HTTP {code}"


def list_through(backend: dict[str, object]) -> list[dict[str, object]] | None:
    """What the ``list_logins`` tool shows, from *backend*, or ``None`` when it will
    not say (locked meanwhile, an older route, no answer): the caller then asks for the
    passphrase."""
    from stealth_chrome_devtools_mcp.cli_login import _ask_one
    from stealth_chrome_devtools_mcp.embedded import vault_routes

    asked = _ask_one(backend, vault_routes.LIST_PATH)
    if asked is None or isinstance(asked, str):
        return None
    rows = _payload(asked).get("logins")
    if asked.reply.status_code != HTTPStatus.OK or not isinstance(rows, list):
        return None
    return [row for row in rows if isinstance(row, dict)]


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
