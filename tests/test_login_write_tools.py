"""``add_login``, ``edit_login`` and what stands under them (vault setup without a terminal).

Three layers, each pinned where it lives:

* ``vault_edit`` (what a login's fields MEAN, for the CLI and the backend alike);
* ``vault_store.add_entry`` / ``edit_entry`` (the ONE write made while unlocked), and
  the routes ``/_stealth/vault/edit`` and ``/_stealth/vault/list`` over it;
* the two tools, through the registry (``call_tool``), with the password's whole
  journey: it is registered before anything can fail, and an unexpected failure that
  carries it in its text comes out as a class name.

The same two tools over a real backend and a real MCP client, and every file the
backend wrote, are ``test_login_write_tools_never_leak.py``.
"""

from __future__ import annotations

import copy
import json
import logging
import secrets

import pytest
from fastmcp import FastMCP
from sentry_sdk.utils import event_from_exception
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from fakes import FakeBrowserManager, call_tool
from stealth_chrome_devtools_mcp import observability
from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    logging_setup,
    secret_registry,
    vault_crypto,
    vault_edit,
    vault_mode,
    vault_routes,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as runtime
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import password_entry, provider_entry, reset, unlocked_vault

PASSWORD = "Wr" + secrets.token_urlsafe(12)
OTHER = "Ot" + secrets.token_urlsafe(12)
USER = "writer@example.test"
TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
LOCKED = "`stealthy login unlock --passphrase-stdin`"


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


def stored():
    document = vault_crypto.read_file(vault_store.VAULT_PATH)
    key = vault_crypto.derive_key("correct horse", document)
    return vault_crypto.open_sealed(key, document)["entries"]


# ------------------------------------------------------------------- vault_edit


def test_a_new_entry_is_what_add_always_built():
    page = vault_edit.new_password_entry(
        "example.com",
        USER,
        PASSWORD,
        login_url="https://accounts.example.com/signin",
    )
    assert page["hosts"] == ["accounts.example.com"]
    assert page["login_url"] == "https://accounts.example.com/signin"
    only_site = vault_edit.new_password_entry("example.com", USER, PASSWORD)
    assert only_site["hosts"] == ["example.com", "www.example.com"]
    assert "login_url" not in only_site
    walked = vault_edit.new_password_entry(
        "example.com", USER, PASSWORD, hosts=["Login.example.com"]
    )
    assert walked["hosts"] == ["login.example.com"]  # what a walk recorded, lower-cased
    assert only_site["frozen"] is None and only_site["show_username"] is False


def test_a_change_of_the_other_kind_is_refused_by_field_name():
    with pytest.raises(vault_edit.EditError) as caught:
        vault_edit.apply_changes(provider_entry(), {"username": USER})
    assert caught.value.fields == ("username",)
    assert caught.value.kind == "provider"
    with pytest.raises(vault_edit.EditError) as caught:
        vault_edit.apply_changes(password_entry(), {"via": "work"})
    assert caught.value.fields == ("via",)
    with pytest.raises(vault_edit.EditError):
        vault_edit.apply_changes(password_entry(), {"kind": "provider"})


def test_a_site_only_logins_hosts_are_replaced_and_keep_the_site():
    entry = vault_edit.new_password_entry("example.com", USER, PASSWORD)
    vault_edit.apply_changes(entry, {"hosts": ["sso.example.com"]})
    assert entry["hosts"] == ["example.com", "www.example.com", "sso.example.com"]
    vault_edit.apply_changes(entry, {"site": "example.org"})  # forgets the old ones
    assert entry["hosts"] == ["example.org", "www.example.org"]
    vault_edit.apply_changes(entry, {"login_url": "https://a.example.org/signin"})
    assert entry["hosts"] == ["a.example.org"]


def test_unfreeze_clears_and_an_empty_home_url_clears_that():
    entry = password_entry(frozen="2026-12-01T00:00:00+00:00", home_url="https://a/")
    vault_edit.apply_changes(entry, {"unfreeze": True, "home_url": ""})
    assert entry["frozen"] is None
    assert "home_url" not in entry


def test_an_error_never_carries_a_value():
    secret = {"password": PASSWORD, "via": "x"}
    with pytest.raises(vault_edit.EditError) as caught:
        vault_edit.apply_changes(provider_entry(), secret)
    assert PASSWORD not in str(caught.value)


# ------------------------------------------------------------------ edit_entry


def test_edit_entry_writes_through_the_one_path_and_audits_names_only():
    unlocked_vault({"work": password_entry()})
    fields = vault_store.edit_entry(
        "work", {"password": PASSWORD, "username": USER, "unfreeze": True}
    )
    assert fields == ["password", "unfreeze", "username"]
    assert stored()["work"]["password"] == PASSWORD
    rows = [json.loads(x) for x in vault_store.AUDIT_PATH.read_text().splitlines()]
    assert rows[-1]["outcome"] == "edited"
    assert rows[-1]["detail"] == "fields: password, unfreeze, username"
    assert PASSWORD not in json.dumps(rows) and USER not in json.dumps(rows)
    assert secret_registry.redact(f"x {PASSWORD} y") == "x [vault-secret] y"


def test_edit_entry_takes_no_field_the_backend_may_not_change():
    unlocked_vault({"work": password_entry()})
    for field, value in (("site", "other.example"), ("show_username", True)):
        with pytest.raises(vault_edit.EditError):
            vault_store.edit_entry("work", {field: value})
    with pytest.raises(vault_edit.EditError):
        vault_store.edit_entry("work", {})
    assert stored()["work"] == password_entry()


def test_edit_entry_refuses_to_move_a_stored_password_to_a_new_host():
    unlocked_vault({"work": password_entry()})
    widen = {"login_url": "https://evil.example/signin", "hosts": ["evil.example"]}
    with pytest.raises(vault_store.HostsWidenedError):
        vault_store.edit_entry("work", widen)
    assert stored()["work"] == password_entry()
    # a host the login already allows, or a narrower one, is a plain edit
    vault_store.edit_entry(
        "work",
        {"login_url": "https://accounts.example.com/other", "home_url": ""},
    )
    assert stored()["work"]["login_url"] == "https://accounts.example.com/other"


def test_edit_entry_with_a_new_password_may_not_move_either():
    """A new password does not lift the rule (review F3, ``test_login_hosts_cannot_be_
    planted``): the move is refused whatever the same call does to the password."""
    unlocked_vault({"work": password_entry()})
    moves = {
        "password": PASSWORD,
        "login_url": "https://sso.example.com/signin",
        "hosts": ["sso.example.com"],
    }
    with pytest.raises(vault_store.HostsWidenedError):
        vault_store.edit_entry("work", moves)
    elsewhere = {**moves, "password": OTHER}
    elsewhere.update(login_url="https://evil.example/signin", hosts=["evil.example"])
    with pytest.raises(vault_store.HostsWidenedError):
        vault_store.edit_entry("work", elsewhere)
    assert stored()["work"] == password_entry()  # neither refused edit was written


def test_edit_entry_names_a_missing_login_and_a_locked_vault():
    with pytest.raises(vault_store.VaultLocked):
        vault_store.edit_entry("work", {"username": USER})
    unlocked_vault({"work": password_entry()})
    with pytest.raises(vault_store.LabelMissingError):
        vault_store.edit_entry("nowhere", {"username": USER})


def test_edit_entry_is_refused_after_caller_python_ran(monkeypatch):
    unlocked_vault({"work": password_entry()})
    monkeypatch.setattr(vault_mode, "ran", lambda: "execute_python_in_browser")
    with pytest.raises(vault_mode.CallerError):
        vault_store.edit_entry("work", {"username": USER})
    with pytest.raises(vault_mode.CallerError):
        vault_store.add_entry("new", password_entry(site="new.example"))
    assert stored() == {"work": password_entry()}


# ----------------------------------------------------------------------- routes


@pytest.fixture
def client():
    server = FastMCP("vault-writes")
    vault_routes.install(server)
    app = server.http_app(
        path="/mcp/",
        middleware=[Middleware(backend_token.BearerTokenMiddleware, token=TOKEN)],
    )
    return TestClient(app)


def post(client, body):
    return client.post(vault_routes.EDIT_PATH, json=body, headers=AUTH)


def test_the_edit_route_changes_a_login_and_answers_with_names_only(client):
    unlocked_vault({"work": password_entry()})
    reply = post(client, {"label": "work", "changes": {"password": PASSWORD}})
    assert reply.status_code == 200
    assert reply.json() == {
        "edited": True,
        "fields": ["password"],
        "hosts": ["accounts.example.com"],
        "login_url_host": "accounts.example.com",
        "subdomains": ["accounts.example.com"],
        "note": (
            "accounts.example.com is a subdomain of example.com: if example.com "
            "gives its users their own subdomains, check that it is the one meant"
        ),
    }
    assert stored()["work"]["password"] == PASSWORD
    assert PASSWORD not in reply.text


def test_the_edit_route_refuses_what_it_must_not_take(client):
    unlocked_vault({"work": password_entry()})
    bodies = [
        {"label": "work"},
        {"label": "work", "changes": {}},
        {"label": "work", "changes": {"site": "x.example"}},
        {"label": "work", "changes": {"show_username": True}},
        {"label": "work", "changes": {"password": 7}},
        {"label": "work", "changes": {"hosts": "x"}},
        {"label": "work", "changes": {"password": PASSWORD}, "extra": 1},
        ["not", "an", "object"],
    ]
    for body in bodies:
        reply = post(client, body)
        assert reply.status_code == 400, body
        assert PASSWORD not in reply.text
    big = {"label": "work", "changes": {"password": "p" * 5000}}
    assert post(client, big).status_code == 400
    assert stored()["work"] == password_entry()


def test_the_edit_route_answers_each_refusal_with_a_reason_and_no_echo(client):
    reply = post(client, {"label": "work", "changes": {"password": PASSWORD}})
    assert (reply.status_code, reply.json()["reason"]) == (409, "locked")
    unlocked_vault({"work": password_entry(), "gh": provider_entry()})
    reply = post(client, {"label": "nowhere", "changes": {"password": PASSWORD}})
    assert (reply.status_code, reply.json()["reason"]) == (409, "missing")
    reply = post(client, {"label": "gh", "changes": {"password": PASSWORD}})
    assert (reply.status_code, reply.json()["reason"]) == (409, "invalid")
    widen = {"login_url": "https://evil.example/signin", "hosts": ["evil.example"]}
    reply = post(client, {"label": "work", "changes": widen})
    assert (reply.status_code, reply.json()["reason"]) == (409, "widens")
    for text in (reply.text,):
        assert "evil.example" not in text
    assert PASSWORD not in reply.text


def test_the_list_route_is_exactly_what_the_tool_shows(client):
    reply = client.get(vault_routes.LIST_PATH, headers=AUTH)
    assert (reply.status_code, reply.json()["reason"]) == (409, "locked")
    unlocked_vault({"work": password_entry(), "gh": provider_entry(via="work")})
    reply = client.get(vault_routes.LIST_PATH, headers=AUTH)
    assert reply.status_code == 200
    assert reply.json() == {"logins": vault_store.public_entries()}
    assert password_entry()["password"] not in reply.text
    assert password_entry()["username"] not in reply.text
    assert client.get(vault_routes.LIST_PATH).status_code == 401  # the bearer token


# ------------------------------------------------------------------------ tools


async def test_add_login_adds_a_login_from_a_site_and_returns_no_secret(server_mod):
    unlocked_vault({"work": password_entry()})
    result = await call_tool(
        server_mod, "add_login", site="shop.example", username=USER, password=PASSWORD
    )
    assert result == {
        "added": True,
        "label": "shop",
        "site": "shop.example",
        "hosts": ["shop.example", "www.shop.example"],
        "login_url_host": None,
        "logins": 2,
    }
    assert stored()["shop"]["password"] == PASSWORD
    assert USER not in json.dumps(result) and PASSWORD not in json.dumps(result)


async def test_add_login_reads_its_site_as_login_add_reads_its_first_word(server_mod):
    unlocked_vault({"work": password_entry()})
    result = await call_tool(
        server_mod,
        "add_login",
        site="https://sso.example.org/signin",
        username=USER,
        password=PASSWORD,
        label="org",
        show_username=True,
    )
    assert result["site"] == "sso.example.org" and result["hosts"] == [
        "sso.example.org"
    ]
    assert stored()["org"]["login_url"] == "https://sso.example.org/signin"
    shown = (await call_tool(server_mod, "list_logins"))["logins"]
    assert {"label": "org", "username": USER}.items() <= next(
        row for row in shown if row["label"] == "org"
    ).items()


@pytest.mark.parametrize(
    "arguments",
    [
        {"site": "work"},  # a label, not a site
        {"site": "co.uk"},  # a public suffix
        {"site": "shop.example", "label": "Bad Label"},
        {"site": "shop.example", "hosts": ["evil.other"]},  # not of the site
        {"site": "shop.example", "home_url": "http://shop.example/"},
        {"site": "https://shop.example/signin", "login_url": "https://x.example/"},
    ],
)
async def test_add_login_refuses_a_bad_request_by_rule_and_writes_nothing(
    server_mod, arguments
):
    unlocked_vault({"work": password_entry()})
    with pytest.raises(ToolError) as caught:
        await call_tool(
            server_mod, "add_login", username=USER, password=PASSWORD, **arguments
        )
    assert PASSWORD not in str(caught.value) and USER not in str(caught.value)
    assert set(stored()) == {"work"}


async def test_add_login_into_a_taken_label_points_at_edit_login(server_mod):
    unlocked_vault({"work": password_entry()})
    with pytest.raises(ToolError, match="edit_login"):
        await call_tool(
            server_mod,
            "add_login",
            site="shop.example",
            label="work",
            username=USER,
            password=PASSWORD,
        )
    assert stored() == {"work": password_entry()}


async def test_the_writers_say_what_a_person_does_when_the_vault_is_locked(server_mod):
    with pytest.raises(ToolError, match="locked") as caught:
        await call_tool(
            server_mod, "add_login", site="a.example", username=USER, password=PASSWORD
        )
    assert LOCKED in str(caught.value)
    with pytest.raises(ToolError) as caught:
        await call_tool(server_mod, "edit_login", label="work", password=PASSWORD)
    assert LOCKED in str(caught.value)
    # a refused write keeps nothing registered (review F8): the vault is locked, so
    # it holds no password and the registry holds none of the caller's
    assert secret_registry.redact(f"{PASSWORD}") == PASSWORD


async def test_edit_login_changes_a_password_and_clears_a_frozen_login(server_mod):
    frozen = password_entry(frozen="2026-12-01T00:00:00+00:00")
    unlocked_vault({"work": frozen})
    result = await call_tool(server_mod, "edit_login", label="work", password=PASSWORD)
    assert result == {
        "edited": True,
        "label": "work",
        "fields": ["password", "unfreeze"],
        "hosts": ["accounts.example.com"],
        "login_url_host": "accounts.example.com",
        "subdomains": ["accounts.example.com"],
        "note": (
            "accounts.example.com is a subdomain of example.com: if example.com "
            "gives its users their own subdomains, check that it is the one meant"
        ),
    }
    assert stored()["work"]["password"] == PASSWORD
    assert stored()["work"]["frozen"] is None


async def test_edit_login_unfreeze_alone_clears_a_frozen_login(server_mod):
    unlocked_vault({"work": password_entry(frozen="2026-12-01T00:00:00+00:00")})
    result = await call_tool(server_mod, "edit_login", label="work", unfreeze=True)
    assert result["fields"] == ["unfreeze"]
    assert stored()["work"]["frozen"] is None
    before = copy.deepcopy(stored()["work"])
    with pytest.raises(ToolError, match="nothing to change"):
        await call_tool(server_mod, "edit_login", label="work")
    assert stored()["work"] == before


async def test_edit_login_will_not_widen_where_a_stored_password_is_typed(server_mod):
    unlocked_vault({"work": password_entry()})
    with pytest.raises(ToolError) as caught:
        await call_tool(
            server_mod,
            "edit_login",
            label="work",
            login_url="https://evil.example/signin",
            hosts=["evil.example"],
        )
    assert "--ask-passphrase" in str(caught.value)
    assert stored()["work"] == password_entry()
    with pytest.raises(ToolError, match="no login named 'nowhere'"):
        await call_tool(server_mod, "edit_login", label="nowhere", password=PASSWORD)


async def test_a_provider_login_is_not_a_password_logins_edit(server_mod):
    unlocked_vault({"work": password_entry(), "gh": provider_entry(via="work")})
    with pytest.raises(ToolError, match="do not apply to a provider login") as caught:
        await call_tool(server_mod, "edit_login", label="gh", password=PASSWORD)
    assert PASSWORD not in str(caught.value)


# --------------------------------------- an unexpected failure that holds the password


async def test_an_unexpected_failure_carrying_the_password_comes_out_as_a_class(
    server_mod, monkeypatch, tmp_path
):
    """The worst case: a code path that puts the password in an exception's text. The
    caller learns the class and nothing else, and every other sink masks it."""
    unlocked_vault({"work": password_entry()})
    role = f"write{secrets.token_hex(3)}"
    log_path = logging_setup.configure_logging(role)
    logger = logging.getLogger(f"stealth.{role}")
    raised: list[BaseException] = []

    def boom(*_a, **_k):
        raised.append(RuntimeError(f"the vault went wrong near {PASSWORD}"))
        raise raised[-1]

    monkeypatch.setattr(vault_store, "add_entry", boom)
    monkeypatch.setattr(vault_store, "edit_entry", boom)
    caught: list[str] = []
    for tool, arguments in (
        ("add_login", {"site": "z.example", "username": USER, "password": PASSWORD}),
        ("edit_login", {"label": "work", "password": PASSWORD}),
    ):
        with pytest.raises(ToolError) as error:
            await call_tool(server_mod, tool, **arguments)
        caught.append(str(error.value))
        assert "RuntimeError" in str(error.value)

    # The call is over, and a refused or failed write keeps nothing registered (review
    # F8). What the call itself wrote, while it ran, was masked (the debug ring above);
    # the sinks below stand for the logging a failing call does as it runs, so they
    # are written inside the same scope.
    with secret_registry.scoped(PASSWORD):
        original = raised[0]
        logger.error("write failed", exc_info=original)
        logger.warning("password was %s", PASSWORD)
        runtime.debug_logger.log_error("leak-test", "failure", original)
        event, _hint = event_from_exception(
            (type(original), original, original.__traceback__),
            mechanism={"type": "logging", "handled": True},
        )
        event["message"] = f"write failed: {PASSWORD}"
        event["extra"] = {"arguments": {"password": PASSWORD}}
        sentry = json.dumps(observability._scrub_event(event, {}), default=str)
        for handler in logger.handlers:
            handler.flush()
        where = {
            "errors": " ".join(caught),
            "sentry": sentry,
            "log file": log_path.read_text(encoding="utf-8"),
            "debug view": json.dumps(
                await call_tool(server_mod, "get_debug_view"), default=str
            ),
            "audit": vault_store.AUDIT_PATH.read_text()
            if vault_store.AUDIT_PATH.exists()
            else "",
        }
        assert [name for name, text in where.items() if PASSWORD in text] == []
        assert secret_registry.MASK in where["sentry"]  # the canary came out masked
        assert secret_registry.MASK in where["log file"]
        for handler in list(logger.handlers):
            handler.close()
            logger.removeHandler(handler)
