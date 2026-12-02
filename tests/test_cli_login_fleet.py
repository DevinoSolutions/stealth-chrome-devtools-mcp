"""``unlock``, ``status``, ``lock`` and the re-key after a write reach EVERY backend.

Found live (T-22231): ``unlock`` opened a 2.1.69 backend while the session ran 2.1.71,
because the CLI used the ONE backend ``singleton`` resolves. The backends here are fakes
registered in the census (``vault_helpers.fake_fleet``); ``cli_login._request``, the
single-backend path, fails the test if anything asks it.
"""

from __future__ import annotations

import base64
import json
from typing import ClassVar

import httpx
import pytest

from stealth_chrome_devtools_mcp import cli_login, cli_login_fleet
from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    singleton,
    vault_crypto,
    vault_routes,
    vault_store,
)
from test_cli_login import PASSWORD, Terminal, init
from vault_helpers import (
    PASSPHRASE,
    FakeBackend,
    fake_fleet,
    make_vault,
    password_entry,
    reset,
)

OWN = "2.1.71"
REAL_REQUEST = cli_login._request  # the autouse fixture below replaces it


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    monkeypatch.setattr(singleton, "_server_version", lambda: OWN)
    reset()

    def not_the_resolved_one(*_a, **_k):
        pytest.fail("a command used the ONE backend singleton resolves")

    monkeypatch.setattr(cli_login, "_request", not_the_resolved_one)
    yield
    reset()


@pytest.fixture
def term(monkeypatch, capsys):
    return Terminal(monkeypatch, capsys)


def desktop():
    """The reviewer's desktop: a dead 2.1.47, 2.1.69, 2.1.70 and two 2.1.71."""
    return {
        1: FakeBackend("2.1.47", mode="dead"),
        39114: FakeBackend("2.1.69"),
        2: FakeBackend("2.1.70"),
        62132: FakeBackend(OWN),
        3: FakeBackend(OWN),
    }


def unlock(term, *argv):
    return term.run("unlock", *argv, hidden=[PASSPHRASE])


def posts(sent, path=vault_routes.UNLOCK_PATH):
    return sorted(port for port, method, p in sent if method == "POST" and p == path)


@pytest.fixture(autouse=True)
def _terminal(monkeypatch):
    monkeypatch.setattr(cli_login, "_require_terminal", lambda _what: None)


# ------------------------------------------------------------------ unlock


def test_unlock_reaches_every_backend_of_every_release(term, monkeypatch):
    make_vault({"work": password_entry()})
    backends = desktop()
    sent = fake_fleet(monkeypatch, backends)
    assert unlock(term) == 0, term.err
    assert posts(sent) == [1, 2, 3, 39114, 62132]  # the dead one is asked, skipped
    assert all(b.unlocked for p, b in backends.items() if p != 1)
    # every backend answered the same, so ONE line says it; no line per backend
    assert term.out == "unlocked 4 backends (1 login) until it exits\n"
    assert "2.1.47" not in term.out  # a dead backend is not a backend


def test_unlock_prints_no_secret_and_sends_the_same_key_to_all(term, monkeypatch):
    make_vault({"work": password_entry()})
    backends = desktop()
    fake_fleet(monkeypatch, backends)
    assert unlock(term, "--for", "8h") == 0
    bodies = [b.keys[0] for p, b in backends.items() if b.keys]
    assert len({b["key"] for b in bodies}) == 1
    assert len(base64.b64decode(bodies[0]["key"])) == 32
    assert {b["ttl_seconds"] for b in bodies} == {28800}
    everything = term.out + term.err
    assert PASSPHRASE not in everything and bodies[0]["key"] not in everything
    assert "for 28800s" in term.out


def test_a_silent_a_refusing_and_an_old_backend_do_not_stop_the_others(
    term, monkeypatch
):
    make_vault({"work": password_entry()})
    backends = {
        1: FakeBackend("2.1.60", mode="silent"),
        2: FakeBackend("2.1.50", mode="old"),
        3: FakeBackend("2.1.70", mode="refuses"),
        4: FakeBackend(OWN),
    }
    fake_fleet(monkeypatch, backends)
    monkeypatch.setattr(
        cli_login, "_backend_problems", list
    )  # the gate is its own test
    assert unlock(term) == 0, term.err
    assert backends[4].unlocked
    assert "2.1.60 port 1: unreachable (the backend on port 1" in term.out
    assert "2.1.50 port 2: refused (too old: it has no vault routes (HTTP 404))" in (
        term.out
    )
    assert "2.1.70 port 3: refused (it refused the key: this backend has run" in (
        term.out
    )
    assert f"{OWN} port 4: unlocked" in term.out
    assert "unlocked 1 of 4 backends" in term.out


def test_the_exit_code_says_whether_a_backend_of_this_release_was_unlocked(
    term, monkeypatch
):
    """The incident: only the older backend took the key. That is not a success."""
    make_vault({"work": password_entry()})
    backends = {
        39114: FakeBackend("2.1.69"),
        62132: FakeBackend(OWN, mode="refuses"),
    }
    fake_fleet(monkeypatch, backends)
    monkeypatch.setattr(cli_login, "_backend_problems", list)
    assert unlock(term) == 1
    assert backends[39114].unlocked  # it did take it, and the line says so
    assert "2.1.69 port 39114: unlocked" in term.out
    assert f"none is release {OWN}" in term.err
    assert "shell's own" in term.err


def test_nothing_unlocked_is_exit_1_and_says_why(term, monkeypatch):
    make_vault({"work": password_entry()})
    fake_fleet(monkeypatch, {1: FakeBackend(OWN, mode="refuses")})
    monkeypatch.setattr(cli_login, "_backend_problems", list)
    assert unlock(term) == 1
    assert "no backend was unlocked" in term.err
    assert "this backend has run create_dynamic_hook" in term.err


def test_no_registered_backend_is_exit_3_as_before(term, monkeypatch):
    make_vault({"work": password_entry()})
    fake_fleet(monkeypatch, {1: FakeBackend("2.1.47", mode="dead")})
    assert unlock(term) == 3
    assert "no backend is registered" in term.err


def test_a_wrong_passphrase_sends_no_key_to_any_backend(term, monkeypatch):
    make_vault({"work": password_entry()})
    sent = fake_fleet(monkeypatch, desktop())
    assert term.run("unlock", hidden=["wrong"]) == 1
    assert posts(sent) == []


def test_the_census_gate_still_stops_unlock_when_a_backend_ran_caller_python(
    term, monkeypatch
):
    """Unchanged: a backend that cannot vouch for itself stops the key going out."""
    make_vault({"work": password_entry()})
    sent = fake_fleet(
        monkeypatch, {1: FakeBackend(OWN), 2: FakeBackend("2.1.50", mode="old")}
    )
    assert unlock(term) == 1
    assert "nothing was unlocked" in term.err
    assert posts(sent) == []


def test_the_census_is_checked_again_after_the_passphrase_before_the_key_goes_out(
    term, monkeypatch
):
    """L1: the first check is made before the prompt; a backend that ran caller Python
    (or appeared) while the passphrase was typed must stop the key just the same."""
    make_vault({"work": password_entry()})
    sent = fake_fleet(monkeypatch, {1: FakeBackend(OWN)})
    answers = iter([[], ["a backend that ran caller Python"]])
    monkeypatch.setattr(cli_login, "_backend_problems", lambda: next(answers))
    assert unlock(term) == 1
    assert "nothing was unlocked" in term.err
    assert posts(sent) == []


# ------------------------------------------------------------------ the re-key


def test_the_rekey_after_add_reaches_every_unlocked_backend(term, monkeypatch):
    init(term)
    backends = {
        39114: FakeBackend("2.1.69", unlocked=True, expires_in=600.0),
        62132: FakeBackend(OWN, unlocked=True, expires_in=None),
        3: FakeBackend(OWN),  # locked: never handed a key
        4: FakeBackend("2.1.47", mode="dead"),
        5: FakeBackend("2.1.50", mode="old"),
    }
    sent = fake_fleet(monkeypatch, backends)
    code = term.run(
        "add",
        "amazon.ca",
        "--user",
        "me@example.test",
        "--ask-passphrase",  # the re-key follows a write made with the passphrase
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )
    assert code == 0, term.err
    assert posts(sent) == [39114, 62132]
    assert backends[39114].keys[0]["ttl_seconds"] == 600.0  # a limit stays a limit
    assert backends[62132].keys[0]["ttl_seconds"] is None
    assert backends[3].unlocked is False and backends[3].keys == []
    assert term.err == ""  # success is silent, as before


def test_the_rekey_names_a_backend_that_did_not_take_the_new_vault(term, monkeypatch):
    init(term)
    refusing = FakeBackend(OWN, unlocked=True, mode="refuses")  # unlocked, key refused
    fine = FakeBackend("2.1.69", unlocked=True)
    sent = fake_fleet(monkeypatch, {1: refusing, 2: fine})
    code = term.run(
        "add", "amazon.ca", "--user", "u@example.test", "--ask-passphrase",
        hidden=[PASSPHRASE, "p", "p"],
    )  # fmt: skip
    assert code == 0
    assert posts(sent) == [1, 2]  # the other one was still handed the key
    assert len(fine.keys) == 1
    assert f"note: the backend {OWN} on port 1 did not take the new vault" in term.err
    assert "(HTTP 409)" in term.err
    assert "stealthy login unlock" in term.err


# ------------------------------------------------------------------ status, lock


def test_status_lists_every_backend_with_its_lock_state(term, monkeypatch):
    make_vault({"work": password_entry()})
    fake_fleet(
        monkeypatch,
        {
            1: FakeBackend("2.1.47", mode="dead"),
            39114: FakeBackend("2.1.69", unlocked=True),
            62132: FakeBackend(OWN, unlocked=True, expires_in=90.0),
            3: FakeBackend(OWN),
            4: FakeBackend("2.1.50", mode="old"),
            5: FakeBackend("2.1.60", mode="silent"),
        },
    )
    assert term.run("status") == 0
    lines = term.out.splitlines()
    assert "  2.1.69 port 39114: unlocked until it exits" in lines
    assert f"  {OWN} port 62132: unlocked, 90s left" in lines
    assert f"  {OWN} port 3: locked" in lines
    assert any(line.startswith("  2.1.50 port 4: no vault status") for line in lines)
    assert any(line.startswith("  2.1.60 port 5: unreachable") for line in lines)
    assert "2.1.47" not in term.out


def test_lock_locks_every_backend_not_only_the_resolved_one(term, monkeypatch):
    make_vault({"work": password_entry()})
    backends = {
        1: FakeBackend("2.1.69", unlocked=True),
        2: FakeBackend(OWN, unlocked=True),
    }
    sent = fake_fleet(monkeypatch, backends)
    monkeypatch.setattr(
        cli_login,
        "_request",
        lambda *_a, **_k: (_ for _ in ()).throw(cli_login._NoBackendError("none")),
    )
    assert term.run("lock") == 0
    assert posts(sent, vault_routes.LOCK_PATH) == [1, 2]
    assert not any(b.unlocked for b in backends.values())
    assert term.out.strip() == "locked"


def test_lock_says_so_and_fails_when_a_backend_did_not_lock(term, monkeypatch):
    make_vault({"work": password_entry()})
    fake_fleet(
        monkeypatch,
        {
            1: FakeBackend("2.1.69", unlocked=True),
            2: FakeBackend("2.1.60", mode="silent"),
        },
    )
    monkeypatch.setattr(
        cli_login,
        "_request",
        lambda *_a, **_k: (_ for _ in ()).throw(cli_login._NoBackendError("none")),
    )
    assert term.run("lock") == 1
    assert "did not answer" in term.err


# ------------------------------------------------------------------ one request to one backend


class _Client:
    seen: ClassVar[list[dict]] = []
    outcome: ClassVar[object] = None

    def __init__(self, **kw):
        type(self).seen.append({"init": kw})

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def request(self, method, url, **kw):
        type(self).seen.append({"method": method, "url": url, **kw})
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.fixture
def client(monkeypatch):
    _Client.seen, _Client.outcome = [], None
    monkeypatch.setattr(httpx, "Client", _Client)
    # these tests are about the shape of the request: the proof has its own below
    monkeypatch.setattr(backend_token, "prove", lambda _client, _base, _who="": None)
    return _Client


# ------------------------------------------- the listener must prove it is ours (M7)


@pytest.fixture
def strangers_listener(monkeypatch):
    """A real loopback listener (a thread) that answers everything, as whatever bound a
    dead backend's port would, and records what reached it. It never learns a token."""
    import http.server
    import threading

    got: list[tuple[str, dict, bytes]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def _any(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            got.append((self.path, dict(self.headers), body))
            payload = b'{"unlocked": true, "exists": true, "entries": 1}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    Handler.do_GET = Handler.do_POST = (
        Handler._any
    )  # the names http.server dispatches on

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(backend_token, "read", lambda path=None: "T" * 43)
    monkeypatch.setattr(backend_token, "read_proof", lambda path=None: "P" * 43)
    monkeypatch.setattr(
        backend_token, "auth_headers", lambda path=None: {"authorization": "Bearer X"}
    )
    yield server.server_port, got
    server.shutdown()
    server.server_close()


def test_nothing_secret_is_sent_to_a_listener_that_cannot_prove_it_holds_the_token(
    strangers_listener, monkeypatch
):
    """M7: it answers 'unlocked' to anything. The key, the password and the bearer
    token must not reach it: the proof request is the only thing it ever sees, and it
    carries a random nonce and no Authorization header."""
    port, got = strangers_listener
    answer = cli_login._ask_one(
        {"port": port, "version": OWN},
        vault_routes.UNLOCK_PATH,
        "POST",
        {"key": "SECRET-KEY", "password": "SECRET-PW"},
    )
    assert isinstance(answer, str) and "could not be shown to be this user's" in answer
    assert "nothing was sent to it" in answer
    assert [path.split("?")[0] for path, _h, _b in got] == [backend_token.PROOF_PATH]
    assert all("authorization" not in {k.lower() for k in h} for _p, h, _b in got)
    assert all(b == b"" for _p, _h, b in got)


def test_a_request_to_a_listener_that_cannot_prove_it_is_refused_by_request_too(
    strangers_listener, monkeypatch, tmp_path
):
    """The REAL probe finds the port (``_probe_backend_status`` is not stubbed, so what
    it sends is seen): the stranger gets no bearer token from it either, because the
    probe that finds the port is made without one."""
    import os

    from fakes_harness import pretend_display_context, v2_record

    port, got = strangers_listener
    record = tmp_path / "server.json"
    record.write_text(
        json.dumps(
            v2_record(win_session_1={"port": port, "pid": os.getpid(), "version": OWN})
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(singleton, "SERVER_STATE_FILE", record)
    pretend_display_context(monkeypatch, "win-session-1")
    monkeypatch.setattr(cli_login, "_request", REAL_REQUEST)
    with pytest.raises(cli_login._NoBackendError) as caught:
        cli_login._request("POST", vault_routes.UNLOCK_PATH, {"key": "SECRET-KEY"})
    assert "nothing was sent to it" in str(caught.value)
    assert got  # the probe and the proof request did reach it ...
    assert all("authorization" not in {k.lower() for k in h} for _p, h, _b in got)
    assert all(b"SECRET-KEY" not in b for _p, _h, b in got)  # ... and nothing else


def test_try_proves_the_backend_again_just_before_it_sends_the_token(
    strangers_listener, monkeypatch
):
    """L1: the census entry was proven when it was asked, but the tool calls and the
    trace polling carry the bearer token later: they are guarded at the send too."""
    import argparse

    from stealth_chrome_devtools_mcp import cli_login_try

    port, got = strangers_listener
    monkeypatch.setattr(cli_login, "_require_terminal", lambda _verb: None)
    monkeypatch.setattr(
        cli_login_fleet, "unlocked_backend", lambda: {"port": port, "version": OWN}
    )
    with pytest.raises(cli_login._RefusedError) as caught:
        cli_login_try.cmd_try(argparse.Namespace(label="work", share=False))
    assert "nothing was sent to it" in str(caught.value)
    assert [path.split("?")[0] for path, _h, _b in got] == [backend_token.PROOF_PATH]


def test_the_proof_is_made_by_the_real_middleware_and_checked_by_the_client(
    monkeypatch,
):
    """The honest side: the middleware answers the nonce with the HMAC of the PROOF
    SECRET (not the token) and its own port, unauthenticated; a client holding that
    secret accepts it, one holding another does not, and a bad nonce is a 400."""
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.testclient import TestClient

    token, secret = "t" * 43, "s" * 43
    app = Starlette(
        middleware=[
            Middleware(backend_token.BearerTokenMiddleware, token=token, proof=secret)
        ]
    )
    with TestClient(app, base_url="http://127.0.0.1:9") as ours:
        monkeypatch.setattr(backend_token, "read_proof", lambda path=None: secret)
        assert backend_token.prove(ours, "http://127.0.0.1:9") is None
        monkeypatch.setattr(backend_token, "read_proof", lambda path=None: "u" * 43)
        assert "not this user's" in backend_token.prove(ours, "http://127.0.0.1:9")
        monkeypatch.setattr(backend_token, "read_proof", lambda path=None: token)
        assert "not this user's" in backend_token.prove(ours, "http://127.0.0.1:9")
        monkeypatch.setattr(backend_token, "read_proof", lambda path=None: None)
        assert "no backend proof secret" in backend_token.prove(
            ours, "http://127.0.0.1:9"
        )
        bad = ours.get(backend_token.PROOF_PATH, params={"nonce": "../x"})
        assert bad.status_code == 400
        other = ours.get("/anything")
        assert other.status_code == 401  # everything else still needs the token


def test_a_request_to_a_backend_keeps_the_token_and_trust_env_off(client, monkeypatch):
    monkeypatch.setattr(backend_token, "auth_headers", lambda: {"Authorization": "t"})
    client.outcome = type("R", (), {"status_code": 200, "json": lambda self: {}})()
    got = cli_login._ask_one(
        {"port": 4242, "version": OWN}, vault_routes.UNLOCK_PATH, "POST", {"key": "k"}
    )
    assert isinstance(got, cli_login._Answer) and got.port == 4242
    init_kw, call = client.seen
    assert init_kw["init"]["trust_env"] is False
    assert call["headers"] == {"Authorization": "t"}
    assert call["json"] == {"key": "k"}
    assert call["url"].endswith(vault_routes.UNLOCK_PATH)
    assert call["method"] == "POST"


def test_a_request_without_a_body_sends_none(client):
    client.outcome = type("R", (), {"status_code": 200, "json": lambda self: {}})()
    cli_login._ask_one({"port": 1, "version": OWN}, vault_routes.STATUS_PATH)
    assert "json" not in client.seen[1]


def test_a_backend_that_does_not_answer_is_a_sentence_naming_its_release(
    client, monkeypatch
):
    client.outcome = httpx.ReadTimeout("slow")
    got = cli_login._ask_one({"port": 7, "version": "2.1.69"}, "/x")
    assert got == "the backend on port 7 (release 2.1.69) did not answer (ReadTimeout)"


@pytest.mark.parametrize(("gone", "dead"), [(True, True), (False, False)])
def test_a_refused_connection_is_dead_or_a_running_process_that_will_not_answer(
    client, monkeypatch, gone, dead
):
    client.outcome = httpx.ConnectError("refused")
    monkeypatch.setattr(cli_login, "_backend_gone", lambda _entry: gone)
    got = cli_login._ask_one({"port": 7, "version": "2.1.69", "pid": 9}, "/x")
    if dead:
        assert got is None
    else:
        assert "refused a connection but its process is still running" in got
        assert "release 2.1.69" in got and "pid 9" in got


def test_the_census_is_the_registry_with_a_port(monkeypatch, tmp_path):
    from stealth_chrome_devtools_mcp.embedded import backend_registry

    monkeypatch.setattr(backend_registry, "SERVER_STATE_FILE", tmp_path / "s.json")
    monkeypatch.setattr(
        backend_registry,
        "read_backends",
        lambda _p: [{"port": 5, "version": "a"}, {"version": "no port"}],
    )
    entries, problems = cli_login._census()
    assert entries == [{"port": 5, "version": "a"}] and problems == []


def test_no_command_but_lock_asks_the_one_resolved_backend():
    """The shape of the fix: of the three verbs the incident touched, none may reach for
    ``_request``; only ``_lock_everywhere``'s belt-and-braces call does."""
    import ast
    import inspect

    users = [
        node.name
        for node in ast.walk(ast.parse(inspect.getsource(cli_login)))
        if isinstance(node, ast.FunctionDef)
        and any(isinstance(n, ast.Name) and n.id == "_request" for n in ast.walk(node))
    ]
    assert users == ["_lock_everywhere"]
    assert "_request" not in inspect.getsource(cli_login_fleet)
