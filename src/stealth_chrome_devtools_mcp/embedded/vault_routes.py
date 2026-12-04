"""The login vault's HTTP routes (T-19366): unlock, lock, status, caller-python,
(T-22231) add and (T-23723) discover.

Custom routes of the backend's own app, NOT MCP tools: a model cannot call a
route. They sit behind the backend's bearer-token middleware like every other
path (``backend_token.BearerTokenMiddleware`` wraps the whole app), so only a
client that can read the user's token file reaches them, and a person is who
holds the passphrase.

* ``POST /_stealth/vault/unlock`` body ``{"key": "<base64 of 32 bytes>",
  "ttl_seconds": <number>|null}``: the CLI derived the key locally; the backend
  proves it by decrypting the vault file and keeps it in memory only. Answers
  ``{"unlocked": true, "entries": n}``, ``403`` for a key that does not open the
  file (and changes nothing), ``400`` for a malformed request.
* ``POST /_stealth/vault/lock``: drops the key. ``{"locked": true}``.
* ``GET /_stealth/vault/status``: ``{"exists", "unlocked", "expires_in"}``.
* ``POST /_stealth/vault/add`` body ``{"label", "entry"}``: a NEW password login,
  added by the backend that holds the unlocked vault, so a person at a terminal need
  not type the passphrase again (``stealthy vault add``). **Add only.** The entry is
  the plain password login the CLI builds (``kind``, ``site``, ``username``,
  ``password``, ``show_username`` and, for a sign-in page, ``login_url`` and ``hosts``):
  any other field (``frozen``, ``via``, ``allow_consent``...), a provider, a label the
  vault already has, an invalid entry or a key in the body is refused, so nothing
  existing can be overwritten, edited, unfrozen or removed this way, and a login that
  moves where an existing password is typed is never created. It needs the key the
  backend already holds (a locked, expired or tainted backend refuses, and a vault
  that no longer opens with that key is locked, not written). The write is
  ``vault_store.add_entry``, the backend's one write path. Answers
  ``{"added": true, "entries": n}`` or ``409`` ``{"error", "reason"}`` with a reason of
  ``locked``, ``tainted``, ``exists``, ``full`` or ``changed``, ``400`` for a request it
  will not take. The reply holds no entry content and no error text echoes the body.
* ``POST /_stealth/vault/discover`` body ``{"instance_id", "site"}``: walk the
  browser ``instance_id`` (one the CLI spawned) from ``https://site/`` to the site's
  sign-in form and answer which hosts of the site the sign-in used, for the person
  running ``stealthy vault add SITE`` or ``stealthy login pin LABEL`` to record
  (:mod:`login_pin`). **Nothing is typed, nothing is read from the vault and nothing is
  written**; it needs no key. Answers ``{"found": true, "hosts", "form_host",
  "notes"}`` or ``{"found": false, "reason"}``, ``409`` ``{"error"}`` for a browser the
  walk may not use or a walk that ran out of time, ``400`` for a request it will not
  take.
* ``GET /_stealth/vault/caller-python``: ``{"ran": <tool name>|null}``, the first
  tool that ran caller Python in this backend since it started. The CLI asks every
  backend the registry knows before it creates a vault, and again before an
  unlock (``vault_mode``): the answer names a tool, never what its code was.

**No route returns an entry, a username, a password or a key**, and no error text
echoes what was posted.
"""

from __future__ import annotations

import base64
import weakref
from typing import TYPE_CHECKING

from starlette.responses import JSONResponse

from stealth_chrome_devtools_mcp.embedded import (
    login_trace,
    secret_registry,
    vault_crypto,
    vault_mode,
    vault_site,
    vault_store,
)

if TYPE_CHECKING:
    from fastmcp import FastMCP
    from starlette.requests import Request
    from starlette.responses import Response

UNLOCK_PATH = "/_stealth/vault/unlock"
LOCK_PATH = "/_stealth/vault/lock"
STATUS_PATH = "/_stealth/vault/status"
CALLER_PYTHON_PATH = "/_stealth/vault/caller-python"
TRACE_PATH = "/_stealth/vault/trace"
ADD_PATH = "/_stealth/vault/add"
DISCOVER_PATH = "/_stealth/vault/discover"

#: The fields of a plain password login the CLI builds: nothing else is accepted.
_ADD_FIELDS = frozenset(
    (
        "kind",
        "site",
        "login_url",
        "hosts",
        "home_url",
        "username",
        "password",
        "show_username",
    )
)

_KEY_BYTES = 32
_MAX_BODY_BYTES = 4096
_routed: weakref.WeakSet[FastMCP] = weakref.WeakSet()


def _bad_request(reason: str) -> JSONResponse:
    return JSONResponse({"error": reason}, status_code=400)


def _parse_unlock(body: object) -> tuple[bytes, float | None] | str:
    """``(key, ttl)`` from a request body, or the sentence saying what is wrong."""
    if not isinstance(body, dict) or not isinstance(body.get("key"), str):
        return "the body must be an object with a base64 'key'"
    try:
        key = base64.b64decode(body["key"], validate=True)
    except ValueError:  # binascii.Error is one
        return "'key' is not base64"
    if len(key) != _KEY_BYTES:
        return f"'key' must be {_KEY_BYTES} bytes"
    ttl = body.get("ttl_seconds")
    if ttl is not None and (
        isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not ttl > 0
    ):
        return "'ttl_seconds' must be a positive number or null"
    return key, ttl


async def _unlock(request: Request) -> Response:
    raw = await request.body()
    if len(raw) > _MAX_BODY_BYTES:
        return _bad_request("the request is too large")
    try:
        parsed = _parse_unlock(await request.json())
    except ValueError:
        return _bad_request("the body must be JSON")
    if isinstance(parsed, str):
        return _bad_request(parsed)
    try:
        entries = vault_store.unlock(*parsed)
    except vault_crypto.VaultError:
        return JSONResponse(
            {"error": "the key does not open the vault"}, status_code=403
        )
    except vault_mode.CallerError as refusal:
        return JSONResponse({"error": str(refusal)}, status_code=409)
    return JSONResponse({"unlocked": True, "entries": entries})


def _parse_add(body: object) -> tuple[str, dict[str, object]] | str:
    """``(label, entry)`` of a new password login, or the sentence saying why not.
    Never echoes what was sent."""
    if not isinstance(body, dict) or set(body) != {"label", "entry"}:
        return "the body must be an object with exactly a 'label' and an 'entry'"
    label, entry = body["label"], body["entry"]
    if not isinstance(label, str) or not isinstance(entry, dict):
        return "'label' must be a string and 'entry' an object"
    if not set(entry) <= _ADD_FIELDS or entry.get("kind") != "password":
        return "only a plain password login is added this way"
    new = {**entry, "frozen": None}
    try:
        vault_store.validate({label: new})
    except ValueError:
        return "the entry is not valid"
    if why := _site_problem(new):
        return why
    return label, new


def _site_problem(entry: dict[str, object]) -> str | None:
    """Why the entry's site cannot hold what it says (a sign-in page on another site,
    a recorded host of another site), else ``None``."""
    site = str(entry["site"]).removeprefix("www.")
    if host := vault_store.login_url_host(entry.get("login_url")):
        if vault_site.site_problem(entry["site"]) or not vault_site.host_in_site(
            host, site
        ):
            return "the site must be the sign-in page's host, or a parent of it you own"
    else:
        named = entry.get("hosts")
        if isinstance(named, list) and not all(
            vault_site.host_in_site(str(h), site) for h in named
        ):
            return "a login that names only its site records only hosts of that site"
    return None


def _add_refusal(refusal: Exception) -> tuple[str, str]:
    """``(reason, sentence)`` for why the vault took no login; echoes nothing sent."""
    if isinstance(refusal, vault_mode.CallerError):
        return "tainted", str(refusal)
    if isinstance(refusal, vault_store.VaultLocked):
        return "locked", "the vault is locked in this backend"
    if isinstance(refusal, vault_store.LabelTakenError):
        return "exists", "a login with that label exists"
    if isinstance(refusal, vault_store.VaultFullError):
        count = vault_store.MAX_ENTRIES
        return "full", f"the vault holds {count} logins, the most this takes"
    return "changed", "the vault file kept changing"


async def _add(request: Request) -> Response:
    raw = await request.body()
    if len(raw) > _MAX_BODY_BYTES:
        return _bad_request("the request is too large")
    try:
        parsed = _parse_add(await request.json())
    except ValueError:
        return _bad_request("the body must be JSON")
    if isinstance(parsed, str):
        return _bad_request(parsed)
    label, entry = parsed
    try:
        count = vault_store.add_entry(label, entry)
    except ValueError:  # not reached for what _parse_add let through; never a 500
        return _bad_request("the entry is not valid")
    except (
        vault_mode.CallerError,
        vault_store.VaultLocked,
        vault_store.LabelTakenError,
        vault_store.VaultFullError,
        vault_crypto.VaultError,
    ) as refusal:
        reason, why = _add_refusal(refusal)
        return JSONResponse({"error": why, "reason": reason}, status_code=409)
    secret_registry.register(str(entry["password"]))  # only a login that was kept
    return JSONResponse({"added": True, "entries": count})


def _parse_discover(body: object) -> tuple[str, str] | str:
    """``(instance_id, site)`` of a walk, or the sentence saying why not."""
    if not isinstance(body, dict) or set(body) != {"instance_id", "site"}:
        return "the body must be exactly an 'instance_id' and a 'site'"
    instance, site = body["instance_id"], body["site"]
    if not isinstance(instance, str) or not isinstance(site, str):
        return "'instance_id' and 'site' must be strings"
    return vault_site.site_problem(site) or (instance, site)


async def _discover(request: Request) -> Response:
    # the browser and the page walk are the backend's: nothing of them at import time
    from stealth_chrome_devtools_mcp.embedded import login_pin
    from stealth_chrome_devtools_mcp.embedded import tool_runtime as rt
    from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

    raw = await request.body()
    try:
        parsed = (
            "the request is too large"
            if len(raw) > _MAX_BODY_BYTES
            else _parse_discover(await request.json())
        )
    except ValueError:
        parsed = "the body must be JSON"
    if isinstance(parsed, str):
        return _bad_request(parsed)
    try:
        answer = await login_pin.discover(rt.browser_manager, *parsed)
    except ToolError as refusal:
        return JSONResponse({"error": str(refusal)}, status_code=409)
    return JSONResponse(answer)


async def _lock(_request: Request) -> Response:
    vault_store.lock()
    return JSONResponse({"locked": True})


async def _status(_request: Request) -> Response:
    return JSONResponse(vault_store.status())


async def _trace(request: Request) -> Response:
    """The steps so far of the newest login of ``?label=`` that is running (the ones
    its result will carry: scrubbed, never a secret), for ``stealthy login try``."""
    label = request.query_params.get("label", "")
    steps = login_trace.live(label) if label else None
    return JSONResponse({"running": steps is not None, "steps": steps or []})


async def _caller_python(_request: Request) -> Response:
    return JSONResponse({"ran": vault_mode.ran()})


def install(server: FastMCP) -> None:
    """Give ``server`` the routes. Idempotent per server."""
    if server in _routed:
        return
    server.custom_route(UNLOCK_PATH, methods=["POST"], include_in_schema=False)(_unlock)
    server.custom_route(LOCK_PATH, methods=["POST"], include_in_schema=False)(_lock)
    server.custom_route(STATUS_PATH, methods=["GET"], include_in_schema=False)(_status)
    server.custom_route(CALLER_PYTHON_PATH, methods=["GET"], include_in_schema=False)(
        _caller_python
    )
    server.custom_route(ADD_PATH, methods=["POST"], include_in_schema=False)(_add)
    server.custom_route(DISCOVER_PATH, methods=["POST"], include_in_schema=False)(
        _discover
    )
    server.custom_route(TRACE_PATH, methods=["GET"], include_in_schema=False)(_trace)
    _routed.add(server)
