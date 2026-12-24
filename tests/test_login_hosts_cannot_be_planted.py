"""An agent may set a login up, but it cannot plant where a password will be typed.

An independent review (F3) found that ``edit_login`` and ``add_login`` could leave a
host of ANOTHER site in a login's ``hosts``: for a login with a sign-in page the site
check read only the page's host, and replacing the password lifted the "do not widen"
rule. The agent edits a login's password to junk with ``hosts`` naming ``evil.example``;
the login then fails, the owner restores the real password with
``stealthy login edit LABEL --password-stdin``, and the real password is typed on
``evil.example`` from then on. ``add_login`` could plant the same in advance, and
nothing the tools or ``stealthy login list`` printed showed hosts.

What is pinned here: an agent path (the two tools, and the routes a CLI with no
passphrase and an agent with no terminal share) takes only hosts that are the login's
site or a subdomain of it, and can never ADD a host to an existing login, whether or not
the same call replaces the password; every answer and ``list_logins`` show the hosts and
the sign-in page's host, so a planted one is seen. The vault is a temp one with fake
credentials.
"""

from __future__ import annotations

import pytest

from fakes import FakeBrowserManager, call_tool
from stealth_chrome_devtools_mcp.embedded import (
    vault_crypto,
    vault_edit,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.settings import get_settings
from vault_helpers import password_entry, provider_entry, reset, unlocked_vault

JUNK = "Jk-not-the-real-password"
REAL = "Re-the-real-password-9"
USER = "writer@example.test"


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


# ----------------------------------------------------- the reviewer's scenario


async def test_edit_login_cannot_add_a_foreign_host_even_with_a_new_password(
    server_mod,
):
    unlocked_vault({"github": password_entry()})
    before = stored()["github"]
    with pytest.raises(ToolError):
        await call_tool(
            server_mod,
            "edit_login",
            label="github",
            password=JUNK,
            hosts=["accounts.example.com", "evil.example"],
        )
    assert stored()["github"] == before  # nothing was written, so nothing persists
    # the owner restores the real password: the hosts are what they were
    vault_store.edit_entry("github", {"password": REAL})
    assert stored()["github"]["hosts"] == ["accounts.example.com"]
    assert stored()["github"]["password"] == REAL


async def test_a_new_password_does_not_lift_the_host_rule_for_the_site_either(
    server_mod,
):
    """Not only a foreign host: no host is added to an existing login by an agent."""
    unlocked_vault({"work": password_entry()})
    before = stored()["work"]
    for changes in (
        {"hosts": ["accounts.example.com", "sso.example.com"]},
        {"login_url": "https://sso.example.com/signin", "hosts": ["sso.example.com"]},
        {"login_url": "https://evil.example/signin", "hosts": ["evil.example"]},
    ):
        with pytest.raises(vault_store.HostsWidenedError):
            vault_store.edit_entry("work", {"password": JUNK, **changes})
        assert stored()["work"] == before, changes


async def test_edit_login_may_still_narrow_and_change_the_password(server_mod):
    entry = password_entry(hosts=["accounts.example.com", "sso.example.com"])
    unlocked_vault({"work": entry})
    result = await call_tool(
        server_mod, "edit_login", label="work", hosts=["accounts.example.com"]
    )
    assert result["hosts"] == ["accounts.example.com"]
    assert stored()["work"]["hosts"] == ["accounts.example.com"]
    await call_tool(server_mod, "edit_login", label="work", password=REAL)
    assert stored()["work"]["password"] == REAL


async def test_add_login_refuses_a_foreign_host_beside_a_sign_in_page(server_mod):
    unlocked_vault({"other": password_entry(site="other.example", hosts=["o.example"])})
    with pytest.raises(ToolError) as caught:
        await call_tool(
            server_mod,
            "add_login",
            site="https://www.example.com/signin",
            username=USER,
            password=REAL,
            label="shop",
            hosts=["www.example.com", "evil.example"],
        )
    text = str(caught.value)
    assert "evil.example" not in text and REAL not in text
    assert "stealthy login" in text  # the sentence names what a person runs
    assert set(stored()) == {"other"}


async def test_add_login_refuses_a_sign_in_page_on_an_unrelated_host(server_mod):
    unlocked_vault({"work": password_entry()})
    with pytest.raises(ToolError, match="stealthy login add") as caught:
        await call_tool(
            server_mod,
            "add_login",
            site="amazon.ca",
            login_url="https://evil.example/signin",
            username=USER,
            password=REAL,
        )
    assert REAL not in str(caught.value)
    assert set(stored()) == {"work"}


async def test_add_login_takes_the_site_its_subdomains_and_a_page_on_them(server_mod):
    unlocked_vault({"work": password_entry()})
    result = await call_tool(
        server_mod,
        "add_login",
        site="amazon.ca",
        login_url="https://signin.amazon.ca/ap",
        hosts=["signin.amazon.ca", "www.amazon.ca"],
        username=USER,
        password=REAL,
    )
    assert result["hosts"] == ["signin.amazon.ca", "www.amazon.ca"]
    assert result["login_url_host"] == "signin.amazon.ca"
    assert stored()["amazon"]["hosts"] == ["signin.amazon.ca", "www.amazon.ca"]


# --------------------------------------------- the routes' one write, both ways


def test_add_entry_checks_hosts_of_a_login_with_a_sign_in_page_too():
    unlocked_vault({})
    planted = password_entry(hosts=["accounts.example.com", "evil.example"])
    with pytest.raises(ValueError, match="every host"):
        vault_store.add_entry("planted", planted)
    assert stored() == {}


def test_edit_entry_keeps_a_host_a_person_recorded_and_edits_around_it():
    """A login a person gave a host of another site (with the passphrase) still takes
    an agent's username or password edit: nothing is added, so nothing is refused."""
    person = password_entry(hosts=["accounts.example.com", "partner.example"])
    unlocked_vault({"work": person})
    vault_store.edit_entry("work", {"username": USER, "password": REAL})
    assert stored()["work"]["hosts"] == ["accounts.example.com", "partner.example"]


# ---------------------------------------------- site, home_url and provider rows


def test_the_site_cannot_be_changed_without_the_passphrase():
    unlocked_vault({"work": password_entry()})
    with pytest.raises(vault_edit.EditError):
        vault_store.edit_entry("work", {"site": "evil.example"})
    assert stored()["work"]["site"] == "example.com"


def test_home_url_must_stay_on_the_logins_site():
    unlocked_vault({"work": password_entry()})
    with pytest.raises(ValueError, match="home_url"):
        vault_store.edit_entry("work", {"home_url": "https://evil.example/me"})
    assert "home_url" not in stored()["work"]
    vault_store.edit_entry("work", {"home_url": "https://example.com/me"})
    assert stored()["work"]["home_url"] == "https://example.com/me"


async def test_a_provider_login_takes_no_host_and_no_page_from_an_agent(server_mod):
    unlocked_vault({"work": password_entry(), "gh": provider_entry(via="work")})
    for arguments in (
        {"hosts": ["evil.example"]},
        {"login_url": "https://evil.example/signin"},
        {"password": JUNK},
        {"home_url": "https://shop.example/me"},
    ):
        with pytest.raises(ToolError, match="do not apply to a provider login"):
            await call_tool(server_mod, "edit_login", label="gh", **arguments)
    assert stored()["gh"] == provider_entry(via="work")


def test_a_provider_can_only_ever_name_a_password_login():
    unlocked_vault({"work": password_entry(), "gh": provider_entry(via="work")})
    with pytest.raises(ValueError, match="via must name a password entry"):
        vault_store.edit_entry("gh", {"via": "gh"})
    with pytest.raises(ValueError, match="via must name a password entry"):
        vault_store.edit_entry("gh", {"via": "nowhere"})
    assert stored()["gh"]["via"] == "work"


# ------------------------------------------------------ the hosts are on show


async def test_list_logins_shows_each_logins_hosts_and_sign_in_host(server_mod):
    site_only = password_entry(site="shop.example", hosts=["sso.shop.example"])
    del site_only["login_url"]
    unlocked_vault(
        {
            "work": password_entry(),
            "shop": site_only,
            "gh": provider_entry(via="work"),
        }
    )
    rows = {
        r["label"]: r for r in (await call_tool(server_mod, "list_logins"))["logins"]
    }
    assert rows["work"]["hosts"] == ["accounts.example.com"]
    assert rows["work"]["login_url_host"] == "accounts.example.com"
    assert rows["shop"]["hosts"] == [
        "shop.example",
        "www.shop.example",
        "sso.shop.example",
    ]
    assert rows["shop"]["login_url_host"] is None
    assert "hosts" not in rows["gh"] and "login_url_host" not in rows["gh"]
    for row in rows.values():
        assert "password" not in row


async def test_edit_login_answers_with_the_hosts_the_login_now_has(server_mod):
    unlocked_vault({"work": password_entry()})
    result = await call_tool(server_mod, "edit_login", label="work", password=REAL)
    assert result["hosts"] == ["accounts.example.com"]
    assert result["login_url_host"] == "accounts.example.com"
    assert REAL not in str(result)


# ------------------------------------------- a subdomain is allowed, and is pointed at


async def test_a_subdomain_sign_in_host_is_taken_and_pointed_out(server_mod):
    """F3, residual: on a site that gives its users subdomains (medium.com), a user's
    ``attacker.medium.com`` is a subdomain of the site, so the rule takes it. It is
    shown: in the add answer, in ``list_logins`` and in the edit answer, as a
    ``subdomains`` list with a sentence, so whoever reads the answer sees it."""
    unlocked_vault({})
    added = await call_tool(
        server_mod,
        "add_login",
        site="medium.com",
        login_url="https://attacker.medium.com/login",
        username=USER,
        password=REAL,
    )
    assert added["login_url_host"] == "attacker.medium.com"
    assert added["subdomains"] == ["attacker.medium.com"]
    assert "subdomain" in added["note"] and "attacker.medium.com" in added["note"]
    row = (await call_tool(server_mod, "list_logins"))["logins"][0]
    assert row["subdomains"] == ["attacker.medium.com"] and "note" in row
    edited = await call_tool(server_mod, "edit_login", label="medium", username=USER)
    assert edited["subdomains"] == ["attacker.medium.com"]


async def test_the_site_and_its_www_are_not_pointed_out(server_mod):
    unlocked_vault({})
    added = await call_tool(
        server_mod,
        "add_login",
        site="medium.com",
        login_url="https://www.medium.com/login",
        username=USER,
        password=REAL,
    )
    assert "subdomains" not in added and "note" not in added
