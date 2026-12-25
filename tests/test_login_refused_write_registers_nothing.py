"""A write the vault refused leaves nothing behind in ``secret_registry`` (review F8).

``add_login`` and ``edit_login`` registered the password they were given as the FIRST
thing they did, so that every later line (a log, an error) masks it. But the registry is
process-wide and lives until the vault is locked, so a call that was refused (a locked
vault, a taken label, a bad site) kept the string registered for good: with the vault
locked, ``add_login("a.com", "u", "instance_id")`` made every later tool answer in the
shared backend carry ``[vault-secret]`` where its ``instance_id`` key stood, for any
string of four characters (a nuisance for every other client, and a guess oracle: a
string that comes back masked is in some answer).

Now the password is masked for the length of the call only, on every way out, and kept
only when the vault wrote it. A password too short to mask or too long to be one is
refused first, in a sentence that carries no value. The vault is a temp one with fake
credentials.
"""

from __future__ import annotations

import json

import pytest
from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from fakes import FakeBrowserManager, call_tool
from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    secret_registry,
    vault_crypto,
    vault_routes,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import password_entry, reset, unlocked_vault

# a word a caller guesses a page or a log may carry (not a word of the server's own
# answers: those are refused up front, see ``PROTOCOL_WORDS`` below)
GUESS = "guessable-word"
USER = "writer@example.test"
GOOD = "Gd-a-good-password-1"
TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    monkeypatch.setenv("STEALTH_MCP_LOG_DIR", str(tmp_path / "logs"))
    get_settings.cache_clear()
    reset()
    yield
    reset()
    get_settings.cache_clear()


@pytest.fixture
def server_mod(patched_server):
    return patched_server(browser_manager=FakeBrowserManager())


@pytest.fixture
def client():
    server = FastMCP("vault-writes")
    vault_routes.install(server)
    app = server.http_app(
        path="/mcp/",
        middleware=[Middleware(backend_token.BearerTokenMiddleware, token=TOKEN)],
    )
    return TestClient(app)


def stored():
    document = vault_crypto.read_file(vault_store.VAULT_PATH)
    key = vault_crypto.derive_key("correct horse", document)
    return vault_crypto.open_sealed(key, document)["entries"]


def untouched() -> None:
    """The registry holds nothing of the guess, and an answer that carries it is not
    changed."""
    answer = json.dumps({GUESS: "i-1", "note": f"the {GUESS} key"})
    assert secret_registry.redact(answer) == answer
    assert secret_registry.MASK not in secret_registry.redact(GUESS)


# ------------------------------------------------------------------- the reviewer's


async def test_a_refused_add_login_does_not_keep_its_password_masked(server_mod):
    with pytest.raises(ToolError, match="locked"):
        await call_tool(
            server_mod, "add_login", site="a.com", username="u", password=GUESS
        )
    untouched()


async def test_every_refusal_of_a_write_leaves_the_registry_as_it_was(server_mod):
    unlocked_vault({"work": password_entry()})
    before = secret_registry._needles
    refusals = [
        ("add_login", {"site": "work", "username": USER}),  # a label, not a site
        ("add_login", {"site": "a.example", "label": "work", "username": USER}),
        ("add_login", {"site": "a.example", "hosts": ["evil.other"], "username": USER}),
        ("edit_login", {"label": "nowhere"}),
        ("edit_login", {"label": "work", "hosts": ["evil.example"]}),
    ]
    for tool, arguments in refusals:
        with pytest.raises(ToolError) as caught:
            await call_tool(server_mod, tool, password=GUESS, **arguments)
        assert GUESS not in str(caught.value), tool
        assert secret_registry._needles == before, (tool, arguments)
    untouched()


async def test_a_write_the_vault_kept_stays_masked_and_the_vault_is_what_holds_it(
    server_mod,
):
    unlocked_vault({"work": password_entry()})
    await call_tool(
        server_mod, "add_login", site="a.example", username=USER, password=GOOD
    )
    assert secret_registry.redact(f"x {GOOD} y") == "x [vault-secret] y"
    vault_store.lock()  # locking forgets it, as it forgets every vault password
    assert secret_registry.redact(GOOD) == GOOD


async def test_the_password_is_masked_in_the_refusal_of_the_call_that_held_it(
    server_mod, monkeypatch
):
    """The reason it is registered first: a refusal built DURING the call masks it."""
    unlocked_vault({"work": password_entry()})

    def leaky(*_a, **_k):
        raise ValueError(f"the site rule failed near {GOOD}")

    monkeypatch.setattr(vault_store, "add_entry", leaky)
    with pytest.raises(ToolError) as caught:
        await call_tool(
            server_mod, "add_login", site="a.example", username=USER, password=GOOD
        )
    assert GOOD not in str(caught.value)
    assert secret_registry.MASK in str(caught.value)
    assert secret_registry.redact(GOOD) == GOOD  # and it is not kept


def test_the_scope_releases_on_every_way_out_and_nests():
    with secret_registry.scoped(GOOD), secret_registry.scoped(GOOD):
        assert secret_registry.redact(GOOD) == secret_registry.MASK
    assert secret_registry.redact(GOOD) == GOOD
    with pytest.raises(RuntimeError), secret_registry.scoped(GOOD):
        raise RuntimeError("boom")
    assert secret_registry.redact(GOOD) == GOOD
    secret_registry.register(GOOD)  # one the registry held already stays held
    with secret_registry.scoped(GOOD):
        pass
    assert secret_registry.redact(GOOD) == secret_registry.MASK
    with secret_registry.scoped(None), secret_registry.scoped("abc"):  # no-ops
        assert secret_registry.redact("abc") == "abc"
    secret_registry.clear()
    with secret_registry.scoped(GOOD):
        secret_registry.clear()  # a lock inside the block: still masked until it ends
        assert secret_registry.redact(GOOD) == secret_registry.MASK
    assert secret_registry.redact(GOOD) == GOOD


# --------------------------------------------------- a password of a sane length


@pytest.mark.parametrize("password", ["abc", "", "p" * 1025, "p" * 100_000])
async def test_a_password_too_short_or_too_long_is_refused_by_length(
    server_mod, password
):
    unlocked_vault({"work": password_entry()})
    before = secret_registry._needles
    for tool, arguments in (
        ("add_login", {"site": "a.example", "username": USER}),
        ("edit_login", {"label": "work"}),
    ):
        with pytest.raises(ToolError, match="characters") as caught:
            await call_tool(server_mod, tool, password=password, **arguments)
        assert password not in str(caught.value) or password == ""
    assert secret_registry._needles == before
    assert set(stored()) == {"work"}
    assert stored()["work"]["password"] == password_entry()["password"]


async def test_the_longest_and_shortest_password_the_vault_takes_are_taken(server_mod):
    unlocked_vault({})
    for label, password in (("short", "Ab1!"), ("long", "p" * 1024)):
        await call_tool(
            server_mod,
            "add_login",
            site=f"{label}.example",
            username=USER,
            password=password,
        )
    assert stored()["short"]["password"] == "Ab1!"


# ------------------------------------------------------------------- the routes


def test_a_refused_edit_through_the_route_registers_nothing(client):
    reply = client.post(
        vault_routes.EDIT_PATH,
        json={"label": "work", "changes": {"password": GUESS}},
        headers=AUTH,
    )
    assert (reply.status_code, reply.json()["reason"]) == (409, "locked")
    untouched()
    unlocked_vault({"work": password_entry()})
    reply = client.post(
        vault_routes.EDIT_PATH,
        json={"label": "nowhere", "changes": {"password": GUESS}},
        headers=AUTH,
    )
    assert (reply.status_code, reply.json()["reason"]) == (409, "missing")
    untouched()


def test_a_refused_add_through_the_route_registers_nothing_and_a_kept_one_does(client):
    entry = {
        "kind": "password",
        "site": "a.example",
        "username": USER,
        "password": GUESS,
        "show_username": False,
    }
    reply = client.post(
        vault_routes.ADD_PATH, json={"label": "a", "entry": entry}, headers=AUTH
    )
    assert reply.status_code == 409
    untouched()
    unlocked_vault({})
    kept = client.post(
        vault_routes.ADD_PATH,
        json={"label": "a", "entry": {**entry, "password": GOOD}},
        headers=AUTH,
    )
    assert kept.status_code == 200 and GOOD not in kept.text
    assert secret_registry.redact(GOOD) == secret_registry.MASK


@pytest.mark.parametrize("password", ["abc", "p" * 1025])
def test_the_routes_refuse_a_password_of_the_wrong_length_before_registering_it(
    client, password
):
    unlocked_vault({"work": password_entry()})
    entry = {
        "kind": "password",
        "site": "a.example",
        "username": USER,
        "password": password,
        "show_username": False,
    }
    added = client.post(
        vault_routes.ADD_PATH, json={"label": "a", "entry": entry}, headers=AUTH
    )
    edited = client.post(
        vault_routes.EDIT_PATH,
        json={"label": "work", "changes": {"password": password}},
        headers=AUTH,
    )
    for reply in (added, edited):
        assert reply.status_code == 400 and "characters" in reply.text
        assert password not in reply.text
    assert secret_registry.redact(password) == password
    assert set(stored()) == {"work"}


# ------------------------------------- a password that is a word of the server's own answers

#: Words the server's own answers are made of. A password equal to one is masked out of
#: every answer for as long as the backend lives, so it is refused, with a sentence
#: that does not repeat it.
PROTOCOL_WORDS = ["instance_id", "tab_id", "success", "Success", "error", "status"]


@pytest.mark.parametrize("password", PROTOCOL_WORDS)
async def test_a_password_that_is_a_word_of_the_servers_answers_is_refused(
    server_mod, password
):
    unlocked_vault({"work": password_entry()})
    before = secret_registry._needles
    for tool, arguments in (
        ("add_login", {"site": "a.example", "username": USER}),
        ("edit_login", {"label": "work"}),
    ):
        with pytest.raises(ToolError, match="word this server") as caught:
            await call_tool(server_mod, tool, password=password, **arguments)
        assert password not in str(caught.value)
    assert secret_registry._needles == before
    assert set(stored()) == {"work"}
    answer = json.dumps({"instance_id": "i-1", "success": True})
    assert secret_registry.redact(answer) == answer


@pytest.mark.parametrize("password", PROTOCOL_WORDS)
def test_the_routes_refuse_such_a_password_too(client, password):
    unlocked_vault({"work": password_entry()})
    entry = {
        "kind": "password",
        "site": "a.example",
        "username": USER,
        "password": password,
        "show_username": False,
    }
    added = client.post(
        vault_routes.ADD_PATH, json={"label": "a", "entry": entry}, headers=AUTH
    )
    edited = client.post(
        vault_routes.EDIT_PATH,
        json={"label": "work", "changes": {"password": password}},
        headers=AUTH,
    )
    for reply in (added, edited):
        assert reply.status_code == 400 and "word this server" in reply.text
        assert password not in reply.json()["error"]  # (the key itself is "error")
    assert secret_registry.redact(password) == password
    assert set(stored()) == {"work"}
