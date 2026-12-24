"""A provider login that holds NO password: the site, the provider and the account.

``{"kind": "provider", "site", "provider": "google", "account": "owner@example.com",
"allow_consent"}`` records only WHO the browser is signed in as at the provider (a
person did that by hand, once). It is the other half of ``via`` (a provider login that
signs in through a password login the vault holds), and an entry names exactly one of
the two. Pinned here, layer by layer: what the provider data trusts, what the vault
accepts, what an edit means, the backend's passphrase-less write, its routes and the
three tools. The page-driving is ``test_e2e_login_bed.py``'s.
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
    login_providers,
    vault_crypto,
    vault_edit,
    vault_routes,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import (
    PASSPHRASE,
    password_entry,
    provider_entry,
    reset,
    unlocked_vault,
)

ACCOUNT = "owner@example.com"
TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def account_entry(**overrides):
    """What ``add`` builds for a Continue-with-Google login that stores no password."""
    entry = {
        "kind": "provider",
        "site": "shop.example",
        "provider": "google",
        "account": ACCOUNT,
        "allow_consent": False,
    }
    entry.update(overrides)
    return entry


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
    server = FastMCP("provider-account-test")
    vault_routes.install(server)
    app = server.http_app(
        path="/mcp/",
        middleware=[Middleware(backend_token.BearerTokenMiddleware, token=TOKEN)],
    )
    return TestClient(app)


def stored():
    document = vault_crypto.read_file(vault_store.VAULT_PATH)
    key = vault_crypto.derive_key(PASSPHRASE, document)
    return vault_crypto.open_sealed(key, document)["entries"]


def rule_error(entries):
    with pytest.raises(ValueError) as caught:
        vault_store.validate(entries)
    return str(caught.value)


# ------------------------------------------------- the provider data (what is trusted)


def test_only_google_is_a_provider_this_knows_how_to_read():
    assert list(login_providers.PROVIDERS) == ["google"]
    assert login_providers.names() == ["google"]
    assert login_providers.provider_problem("google") is None
    for other in ("microsoft", "apple", "github", "linkedin", "facebook", "Google"):
        why = login_providers.provider_problem(other)
        assert why and "google" in why, other


@pytest.mark.parametrize(
    "url",
    [
        "https://accounts.google.com/o/oauth2/v2/auth?client_id=x",
        "https://accounts.google.com/v3/signin/identifier",
        "https://accounts.google.com:443/",
    ],
)
def test_google_is_recognised_on_its_own_sign_in_origin_only(url):
    assert login_providers.owns(login_providers.PROVIDERS["google"], url)


@pytest.mark.parametrize(
    "url",
    [
        "http://accounts.google.com/",  # not https
        "https://accounts.google.com:8443/",  # another service
        "https://accounts.google.com.evil.example/",  # a suffix trick
        "https://evil.example/accounts.google.com",  # a path
        "https://accounts.google.com@evil.example/",  # user-info
        "https://myaccount.google.com/",  # a sibling, not the chooser
        "https://google.com/",
        "https://127.0.0.1/",
        "about:blank",
        "",
    ],
)
def test_nothing_else_is_taken_for_google(url):
    assert not login_providers.owns(login_providers.PROVIDERS["google"], url)


def test_a_test_provider_is_matched_by_origin_so_a_port_tells_it_from_the_site():
    fake = login_providers.PROVIDERS["google"]._replace(
        name="Fakegle", origins=("http://127.0.0.1:5001",)
    )
    assert login_providers.owns(fake, "http://127.0.0.1:5001/authorize?x=1")
    assert not login_providers.owns(fake, "http://127.0.0.1:5002/authorize")
    assert not login_providers.owns(fake, "https://127.0.0.1:5001/authorize")


@pytest.mark.parametrize("account", ["owner@example.com", "someone", "a.b+c@d.example"])
def test_an_account_is_the_email_or_name_the_provider_shows(account):
    assert login_providers.account_problem(account) is None


@pytest.mark.parametrize(
    "account", ["", "   ", "two words", "a\nb", "x" * 255, None, 5]
)
def test_an_account_that_cannot_be_picked_by_is_refused(account):
    assert login_providers.account_problem(account)


def test_accounts_are_compared_whole_and_without_regard_to_case():
    same = login_providers.same_account
    assert same("Owner@Example.com", " owner@example.com ")
    assert not same("owner@example.com", "owner@example.co")
    assert not same("owner@example.com", "xowner@example.com")
    assert not same("owner@example.com", "owner@example.com.evil")


# --------------------------------------------------------------------- validation


def test_an_account_entry_with_no_password_is_valid():
    vault_store.validate({"shop": account_entry()})
    vault_store.validate({"shop": account_entry(allow_consent=True)})
    vault_store.validate(
        {"shop": account_entry(login_url="https://accounts.shop.example/login")}
    )
    # a via entry keeps working, beside it
    vault_store.validate({"work": password_entry(), "gh": provider_entry(via="work")})


def test_an_entry_names_via_or_a_provider_account_never_both_never_neither():
    both = rule_error({"w": password_entry(), "s": account_entry(via="w")})
    assert "either" in both and "via" in both and "account" in both
    neither = rule_error({"s": {"kind": "provider", "site": "shop.example"}})
    assert "via" in neither and "provider" in neither and "account" in neither
    only_one = rule_error(
        {"s": {"kind": "provider", "site": "shop.example", "provider": "google"}}
    )
    assert "provider and account" in only_one
    only_account = rule_error(
        {"s": {"kind": "provider", "site": "shop.example", "account": ACCOUNT}}
    )
    assert "provider and account" in only_account


def test_a_provider_this_cannot_read_is_refused_by_name_with_the_ones_it_can():
    message = rule_error({"s": account_entry(provider="microsoft")})
    assert "microsoft" in message and "google" in message


@pytest.mark.parametrize("account", ["", "  ", "a b", 7])
def test_a_bad_account_is_refused(account):
    assert "account" in rule_error({"s": account_entry(account=account)})


@pytest.mark.parametrize("secret", ["password", "username"])
def test_an_account_entry_holds_no_secret_and_no_username(secret):
    message = rule_error({"s": account_entry(**{secret: "x" * 12})})
    assert "no secret" in message


def test_an_account_entry_needs_a_site_a_person_could_sign_in_at():
    assert "site" in rule_error({"s": account_entry(site="co.uk")})
    assert "site" in rule_error({"s": account_entry(site="localhost")})
    assert "allow_consent" in rule_error({"s": account_entry(allow_consent="yes")})


def test_a_sign_in_page_of_an_account_entry_is_https_and_on_its_site():
    for bad in ("http://shop.example/login", "https://user:pw@shop.example/", 5):
        assert "login_url" in rule_error({"s": account_entry(login_url=bad)})
    assert "site" in rule_error(
        {"s": account_entry(login_url="https://evil.example/login")}
    )


def test_a_via_entry_has_no_sign_in_page_of_its_own():
    message = rule_error(
        {
            "w": password_entry(),
            "g": provider_entry(via="w", login_url="https://x.example/"),
        }
    )
    assert "login_url" in message


# ------------------------------------------------------------------ what a list shows


def test_the_list_shows_the_provider_and_the_account_and_never_hides_a_via():
    unlocked_vault(
        {
            "work": password_entry(),
            "shop": account_entry(login_url="https://accounts.shop.example/login"),
            "gh": provider_entry(via="work"),
        }
    )
    rows = {row["label"]: row for row in vault_store.public_entries()}
    assert rows["shop"] == {
        "label": "shop",
        "kind": "provider",
        "site": "shop.example",
        "provider": "google",
        "account": ACCOUNT,
        "allow_consent": False,
        "login_url_host": "accounts.shop.example",
        "frozen": None,
    }
    assert rows["gh"] == {
        "label": "gh",
        "kind": "provider",
        "site": "shop.example",
        "via": "work",
        "frozen": None,
    }
    assert "provider" not in rows["gh"] and "via" not in rows["shop"]


# ------------------------------------------------------------------ what an edit means


def test_a_new_account_entry_is_what_add_builds():
    entry = vault_edit.new_provider_entry("shop.example", "google", ACCOUNT)
    assert entry == account_entry()
    page = vault_edit.new_provider_entry(
        "shop.example",
        "google",
        ACCOUNT,
        login_url="https://accounts.shop.example/login",
        allow_consent=True,
    )
    assert page["login_url"] == "https://accounts.shop.example/login"
    assert page["allow_consent"] is True


def test_an_edit_changes_the_account_and_the_consent_of_an_account_entry():
    entry = account_entry()
    vault_edit.apply_changes(
        entry, {"account": "other@example.com", "allow_consent": True}
    )
    assert entry["account"] == "other@example.com" and entry["allow_consent"] is True
    vault_edit.apply_changes(
        entry, {"login_url": "https://accounts.shop.example/login"}
    )
    assert entry["login_url"] == "https://accounts.shop.example/login"


def test_naming_via_turns_an_account_entry_into_a_via_entry_and_back():
    entry = account_entry(login_url="https://accounts.shop.example/login")
    vault_edit.apply_changes(entry, {"via": "work"})
    assert entry == {
        "kind": "provider",
        "site": "shop.example",
        "via": "work",
        "allow_consent": False,
    }
    vault_edit.apply_changes(entry, {"provider": "google", "account": ACCOUNT})
    assert entry == account_entry()


@pytest.mark.parametrize(
    "field", ["username", "password", "hosts", "home_url", "show_username"]
)
def test_a_password_logins_field_is_refused_by_name_on_an_account_entry(field):
    with pytest.raises(vault_edit.EditError) as caught:
        vault_edit.apply_changes(account_entry(), {field: "x"})
    assert caught.value.fields == (field,) and caught.value.kind == "provider"


@pytest.mark.parametrize("field", ["account", "provider"])
def test_an_account_field_is_refused_by_name_on_a_password_login(field):
    with pytest.raises(vault_edit.EditError) as caught:
        vault_edit.apply_changes(password_entry(), {field: "x"})
    assert caught.value.fields == (field,)


# ------------------------------------------------- the backend's passphrase-less write


def test_the_backend_adds_an_account_entry_without_the_passphrase_and_audits_it():
    unlocked_vault({"work": password_entry()})
    count = vault_store.add_entry("shop", account_entry())
    assert count == 2
    assert stored()["shop"] == account_entry()
    lines = vault_store.AUDIT_PATH.read_text(encoding="utf-8").splitlines()
    added = json.loads(lines[-1])
    assert (added["label"], added["outcome"]) == ("shop", "added")
    assert "google" in added["detail"] and ACCOUNT in added["detail"]


def test_the_backend_still_adds_no_via_entry_and_replaces_nothing():
    unlocked_vault({"work": password_entry()})
    with pytest.raises(ValueError):  # a via entry is added with a passphrase, not here
        vault_store.add_entry("gh", provider_entry(via="work"))
    with pytest.raises(vault_store.LabelTakenError):
        vault_store.add_entry("work", account_entry())
    assert set(stored()) == {"work"}


@pytest.mark.parametrize(
    "bad",
    [
        {"site": "co.uk"},
        {"site": "localhost"},
        {"login_url": "https://evil.example/login"},
        {"provider": "microsoft"},
        {"account": "two words"},
    ],
)
def test_the_backend_refuses_an_account_entry_the_vault_would_not_hold(bad):
    unlocked_vault({"work": password_entry()})
    with pytest.raises(ValueError):
        vault_store.add_entry("shop", account_entry(**bad))
    assert set(stored()) == {"work"}


def test_the_backend_edits_an_account_entry_and_never_widens_anything():
    unlocked_vault({"shop": account_entry()})
    fields = vault_store.edit_entry(
        "shop", {"account": "other@example.com", "allow_consent": True}
    )
    assert fields == ["account", "allow_consent"]
    assert stored()["shop"]["account"] == "other@example.com"
    with pytest.raises(ValueError, match="site"):
        vault_store.edit_entry("shop", {"login_url": "https://evil.example/login"})
    assert stored()["shop"]["account"] == "other@example.com"


# ---------------------------------------------------------------------------- routes


def test_the_add_route_takes_an_account_entry_and_still_no_other_provider(client):
    unlocked_vault({"work": password_entry()})
    reply = client.post(
        vault_routes.ADD_PATH,
        json={"label": "shop", "entry": account_entry()},
        headers=AUTH,
    )
    assert reply.status_code == 200
    assert reply.json() == {
        "added": True,
        "entries": 2,
        "provider": "google",
        "account": ACCOUNT,
        "allow_consent": False,
        "login_url_host": None,
    }
    assert stored()["shop"] == account_entry()
    for refused in (
        provider_entry(via="work"),
        account_entry(frozen="2026-01-01T00:00:00+00:00"),
        account_entry(hosts=["shop.example"]),
        account_entry(password="x" * 12),
        {"kind": "provider", "site": "shop.example", "provider": "google"},
    ):
        reply = client.post(
            vault_routes.ADD_PATH,
            json={"label": "again", "entry": refused},
            headers=AUTH,
        )
        assert reply.status_code == 400, refused
    assert set(stored()) == {"work", "shop"}


def test_the_edit_route_changes_an_account_entry(client):
    unlocked_vault({"shop": account_entry()})
    reply = client.post(
        vault_routes.EDIT_PATH,
        json={"label": "shop", "changes": {"account": "other@example.com"}},
        headers=AUTH,
    )
    assert reply.status_code == 200
    assert reply.json()["fields"] == ["account"]
    assert reply.json()["account"] == "other@example.com"
    assert stored()["shop"]["account"] == "other@example.com"
    bad = client.post(
        vault_routes.EDIT_PATH,
        json={"label": "shop", "changes": {"account": "two words"}},
        headers=AUTH,
    )
    assert (bad.status_code, bad.json()["reason"]) == (409, "invalid")


def test_the_list_route_shows_the_account(client):
    unlocked_vault({"shop": account_entry()})
    reply = client.get(vault_routes.LIST_PATH, headers=AUTH)
    assert reply.json() == {"logins": vault_store.public_entries()}
    assert reply.json()["logins"][0]["account"] == ACCOUNT


# ---------------------------------------------------------------------------- tools


async def test_add_login_adds_a_provider_login_with_no_password(server_mod):
    unlocked_vault({"work": password_entry()})
    result = await call_tool(
        server_mod, "add_login", site="shop.example", provider="google", account=ACCOUNT
    )
    assert result == {
        "added": True,
        "label": "shop",
        "site": "shop.example",
        "provider": "google",
        "account": ACCOUNT,
        "allow_consent": False,
        "login_url_host": None,
        "logins": 2,
    }
    assert stored()["shop"] == account_entry()


async def test_add_login_reads_a_sign_in_page_and_takes_consent_and_a_label(server_mod):
    unlocked_vault({"work": password_entry()})
    result = await call_tool(
        server_mod,
        "add_login",
        site="https://accounts.shop.example/login",
        provider="google",
        account=ACCOUNT,
        label="seller",
        allow_consent=True,
    )
    assert result["site"] == "accounts.shop.example" and result["label"] == "seller"
    assert result["login_url_host"] == "accounts.shop.example"
    assert stored()["seller"]["login_url"] == "https://accounts.shop.example/login"
    assert stored()["seller"]["allow_consent"] is True


@pytest.mark.parametrize(
    "arguments, words",
    [
        ({"provider": "google"}, "account"),  # a provider needs its account
        ({"account": ACCOUNT}, "provider"),
        ({"provider": "apple", "account": ACCOUNT}, "google"),
        (
            {"provider": "google", "account": ACCOUNT, "password": "x" * 12},
            "do not apply",
        ),
        ({"provider": "google", "account": ACCOUNT, "username": "u"}, "do not apply"),
        (
            {"provider": "google", "account": ACCOUNT, "hosts": ["shop.example"]},
            "do not apply",
        ),
        (
            {
                "provider": "google",
                "account": ACCOUNT,
                "home_url": "https://shop.example/",
            },
            "do not apply",
        ),
        (
            {"provider": "google", "account": ACCOUNT, "show_username": True},
            "do not apply",
        ),
        ({"provider": "google", "account": "two words"}, "account"),
        ({"provider": "google", "account": ACCOUNT, "label": "Bad Label"}, "label"),
        ({"provider": "google", "account": ACCOUNT, "site": "co.uk"}, "public suffix"),
    ],
)
async def test_add_login_refuses_a_bad_provider_request_by_rule_and_writes_nothing(
    server_mod, arguments, words
):
    unlocked_vault({"work": password_entry()})
    given = {"site": "shop.example", **arguments}
    with pytest.raises(ToolError) as caught:
        await call_tool(server_mod, "add_login", **given)
    assert words in str(caught.value)
    assert set(stored()) == {"work"}


async def test_add_login_without_a_provider_still_needs_a_username_and_password(
    server_mod,
):
    unlocked_vault({"work": password_entry()})
    with pytest.raises(ToolError, match="username and password"):
        await call_tool(server_mod, "add_login", site="shop.example")
    with pytest.raises(ToolError, match="username and password"):
        await call_tool(
            server_mod, "add_login", site="shop.example", username="u@x.example"
        )
    assert set(stored()) == {"work"}


async def test_edit_login_changes_the_account_of_a_provider_login(server_mod):
    unlocked_vault({"shop": account_entry()})
    result = await call_tool(
        server_mod,
        "edit_login",
        label="shop",
        account="other@example.com",
        allow_consent=True,
    )
    assert result["edited"] is True and result["label"] == "shop"
    assert result["fields"] == ["account", "allow_consent"]
    assert result["account"] == "other@example.com" and result["provider"] == "google"
    assert stored()["shop"]["account"] == "other@example.com"
    assert stored()["shop"]["allow_consent"] is True


async def test_edit_login_keeps_a_password_logins_fields_off_a_provider_login(
    server_mod,
):
    unlocked_vault({"work": password_entry(), "shop": account_entry()})
    with pytest.raises(ToolError, match="do not apply to a provider login"):
        await call_tool(server_mod, "edit_login", label="shop", username="u@x.example")
    with pytest.raises(ToolError, match="do not apply to a password login"):
        await call_tool(server_mod, "edit_login", label="work", account="a@x.example")
    assert stored()["shop"] == account_entry()


async def test_list_logins_shows_the_account_it_is_picked_by(server_mod):
    unlocked_vault({"work": password_entry(), "shop": account_entry()})
    rows = {
        row["label"]: row
        for row in (await call_tool(server_mod, "list_logins"))["logins"]
    }
    assert rows["shop"]["provider"] == "google" and rows["shop"]["account"] == ACCOUNT
    assert "password" not in json.dumps(rows["shop"])
