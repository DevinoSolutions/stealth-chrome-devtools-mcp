"""Shared mechanism for the login vault's tests (T-19366): entry builders and a
vault file under a temporary directory. No test logic lives here."""

from __future__ import annotations

import contextlib

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    login_seal,
    login_trace,
    secret_registry,
    vault_crypto,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

PASSPHRASE = "correct horse"
LOOPBACK_ENV = "STEALTH_MCP_VAULT_ALLOW_HTTP_LOOPBACK"


def password_entry(**overrides):
    entry = {
        "kind": "password",
        "site": "example.com",
        "login_url": "https://accounts.example.com/signin",
        "hosts": ["accounts.example.com"],
        "username": "someone@example.com",
        "password": "Tr0ub4dor&3-marker",
        "show_username": False,
        "frozen": None,
    }
    entry.update(overrides)
    return entry


def provider_entry(**overrides):
    entry = {"kind": "provider", "site": "shop.example", "via": "work"}
    entry.update(overrides)
    return entry


def make_vault(entries, passphrase=PASSPHRASE):
    """Write ``vault_store.VAULT_PATH`` (point it at a tmp path first) and return
    the key. The KDF cost is whatever ``vault_crypto.SCRYPT_N`` is at the time:
    patch it down in the caller."""
    header = vault_crypto.new_header()
    key = vault_crypto.derive_key(passphrase, header)
    vault_crypto.write_file(
        vault_store.VAULT_PATH, vault_crypto.seal(key, header, {"entries": entries})
    )
    return key


def unlocked_vault(entries):
    """Make the vault, unlock it, and return the key."""
    key = make_vault(entries)
    vault_store.unlock(key, None)
    return key


@contextlib.contextmanager
def spawn_before_the_vault():
    """Spawn a browser the way one that was started BEFORE the vault existed was.

    Vault mode (``vault_mode``) refuses a ``user_data_dir`` PATH and every switch off
    its allow-list, while a vault file exists. These tests need a profile at a known
    path, or a switch a login must refuse (a browser an older backend started), so
    the vault file is set aside for the spawn and put back after it. The key, if any,
    stays in memory."""
    path = vault_store.VAULT_PATH
    aside = path.with_name(path.name + ".aside")
    present = path.exists()
    if present:
        path.replace(aside)
    try:
        yield
    finally:
        if present:
            aside.replace(path)


def reset():
    vault_store.lock()
    secret_registry.clear(timed=True)
    login_seal._depth.clear()
    login_seal._ports.clear()
    login_seal._tabs.clear()
    login_seal._unclosed.clear()
    login_seal._gone.clear()
    login_seal._holds.clear()
    login_seal._barred.clear()
    login_seal._internal.clear()
    login_seal._webui.clear()
    login_seal._released.clear()
    login_seal._keeping.clear()
    login_seal._kept.clear()
    login_seal._refused.clear()
    login_seal._root.clear()


def sealed_state():
    """What ``login_seal`` still holds, for the message of an ``any_sealing`` assert
    (a red CI run then names the set instead of saying ``assert not True``)."""
    names = (
        "_depth",
        "_unclosed",
        "_gone",
        "_holds",
        "_barred",
        "_internal",
        "_webui",
        "_released",
        "_kept",
        "_refused",
    )
    return {
        name: getattr(login_seal, name) for name in names if getattr(login_seal, name)
    }


def fake_account_store(monkeypatch, *, keeps=True, kind="keychain"):
    """Stand a dict in for the macOS keychain (or, ``kind="secret-service"``, a
    Linux keyring): ``device_key`` runs its real command lines against it, so
    what is checked is the argv and the stdin it builds. ``keeps=False`` is a
    store that accepts a write and then hands back something else. Returns the
    dict (item id -> hex secret). It replaces ``_tool_run``, so exit codes and
    timeouts are ``test_device_key``'s, against ``subprocess.run`` itself."""
    import shlex

    from stealth_chrome_devtools_mcp.embedded import device_key

    items = {}
    service = device_key._SERVICE

    def answer(verb, item, secret):
        if verb == "add":
            items[item] = secret if keeps else "00" * 32
            return ""
        if item not in items:
            raise device_key.DeviceKeyError(device_key.MOVED)
        return items[item] if verb == "find" else items.pop(item) and ""

    def security(argv, stdin=None, lookup_in=None):
        assert argv[0] == "security", argv
        words = shlex.split(stdin) if argv[1] == "-i" else argv[1:]
        flags = dict(zip(words[1::2], words[2::2], strict=False))
        assert flags["-s"] == service
        verb = words[0].removesuffix("-generic-password")
        assert verb in {"add", "find", "delete"}, words
        assert (verb == "add") == (argv == ["security", "-i"]), "secret on stdin only"
        assert (lookup_in == "keychain") == (verb == "find")
        return answer(verb, flags["-a"], flags.get("-w"))

    def secret_tool(argv, stdin=None, lookup_in=None):
        tool, verb, *rest = argv
        assert tool == "secret-tool", argv
        if verb == "store":
            assert rest[:2] == ["--label", service]
            rest = rest[2:]
        assert rest[:3] == ["service", service, "account"], argv
        assert len(rest) == 4, "the secret is never an argument"
        assert (lookup_in == "secret-service") == (verb == "lookup")
        verbs = {"store": "add", "lookup": "find", "clear": "delete"}
        return answer(verbs[verb], rest[3], stdin)

    run = security if kind == "keychain" else secret_tool
    monkeypatch.setattr(device_key, "_native", lambda: kind)
    monkeypatch.setattr(device_key, "store_name", lambda: kind)
    monkeypatch.setattr(device_key, "_tool_run", run)
    return items


class _Reply:
    """What ``httpx.Response`` offers the CLI: ``status_code`` and ``json()``."""

    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeBackend:
    """One backend of a desktop: its release, its lock state and how it answers.

    ``mode``: ``"up"`` (has the vault routes), ``"old"`` (a release before them: every
    vault route is 404), ``"dead"`` (its process is gone), ``"silent"`` (no answer),
    ``"refuses"`` (answers ``409`` to a key)."""

    def __init__(
        self, version, *, mode="up", unlocked=False, expires_in=None, vault="own"
    ):
        self.version, self.mode = version, mode
        self.vault = vault  # "own": the CLI's file; anything else: another one
        self.unlocked, self.expires_in = unlocked, expires_in
        self.keys: list[dict] = []

    def answer(self, method, path, body):
        from stealth_chrome_devtools_mcp.embedded import vault_routes as routes

        if self.mode == "old":
            return _Reply(404, {})
        if path == routes.CALLER_PYTHON_PATH:
            return _Reply(200, {"ran": None})
        if path == routes.STATUS_PATH:
            return _Reply(
                200,
                {
                    "exists": True,
                    "unlocked": self.unlocked,
                    "expires_in": self.expires_in,
                    "vault": vault_store.vault_id()
                    if self.vault == "own"
                    else self.vault,
                },
            )
        if path == routes.UNLOCK_PATH:
            if self.mode == "refuses":
                return _Reply(
                    409, {"error": "this backend has run create_dynamic_hook"}
                )
            self.keys.append(body)
            self.unlocked, self.expires_in = True, body["ttl_seconds"]
            return _Reply(200, {"unlocked": True, "entries": 1})
        if path == routes.LOCK_PATH:
            self.unlocked = False
            return _Reply(200, {"unlocked": False})
        return _Reply(404, {})


def fake_fleet(monkeypatch, backends):
    """Register *backends* (``{port: FakeBackend}``) as the registry's census and
    answer each from its own state. Returns the list of ``(port, method, path)``
    requests made. The one-backend ``_request`` stays what the test made it."""
    from stealth_chrome_devtools_mcp import cli_login

    entries = [{"port": p, "version": b.version, "pid": p} for p, b in backends.items()]
    sent: list[tuple[int, str, str]] = []

    def census():
        return [dict(e) for e in entries], []

    def ask_one(entry, path, method="GET", body=None):
        port = entry["port"]
        sent.append((port, method, path))
        backend = backends[port]
        if backend.mode == "dead":
            return None
        if backend.mode == "silent":
            return (
                f"the backend on port {port} (release {backend.version}) did not "
                "answer (ReadTimeout)"
            )
        return cli_login._Answer(port, entry, backend.answer(method, path, body))

    monkeypatch.setattr(cli_login, "_census", census)
    monkeypatch.setattr(cli_login, "_ask_one", ask_one)
    return sent


async def refusal(attempt):
    """The ``ToolError`` a login attempt (an awaitable) raised: THE place for a "the login
    must refuse" check (the older ``pytest.raises(ToolError)`` blocks around
    ``login_flow.run`` in other files move here when next touched). A login that RETURNED
    did not refuse, and the failure says how it ended: its outcome, detail and trace,
    which are scrubbed of the secret and the username already (T-25800)."""
    try:
        result = await attempt
    except ToolError as error:
        return error
    trace = login_trace.compact(result.get("trace") or [])
    pytest.fail(
        f"the sealed login did not refuse: it returned {result['outcome']}: "
        f"{result['detail']} [trace: {trace}]"
    )


def hidden_form(page):
    """``page`` with ``__HIDDEN__`` and ``__REVEAL__`` filled in (T-25800): a test page
    whose script attaches handlers (to the field, or to the page around it) starts its
    form ``display:none`` and reveals it as the script's LAST statement. The login's probe
    counts only visible fields, so it cannot find the form, and so cannot type, while the
    handlers are still attaching; a form in the document ahead of its script let the first
    keys land before a ``keydown`` handler existed, and a login that should have refused
    returned (measured with a slow script ahead of the page's own). The form is the
    element ``id=f``."""
    return page.replace("__HIDDEN__", 'style="display:none"').replace(
        "__REVEAL__", "f.style.display = '';"
    )
