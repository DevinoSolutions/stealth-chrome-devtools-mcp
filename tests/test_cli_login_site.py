"""``stealthy vault add amazon.ca``: ``add`` by site (T-22231).

Driven through ``cli.main`` with the scripted terminal of ``test_cli_login``. Synthetic
credentials only; the vault is a file under a temporary directory.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp import cli_login
from stealth_chrome_devtools_mcp.embedded import vault_crypto, vault_store
from test_cli_login import (
    PASSWORD,
    URL,
    FakeStdin,
    Terminal,
    _no_backend,
    decrypted,
    init,
)
from vault_helpers import PASSPHRASE, reset

USER = "someone@example.test"


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    reset()
    monkeypatch.setattr(cli_login, "_request", _no_backend)
    yield
    reset()


@pytest.fixture
def term(monkeypatch, capsys):
    return Terminal(monkeypatch, capsys)


def add(term, *argv, typed=(), stdin=None):
    return term.run(
        "add", *argv, hidden=[PASSPHRASE, PASSWORD, PASSWORD], typed=typed, stdin=stdin
    )


# ------------------------------------------------------------------ a site


def test_a_site_asks_for_the_username_and_the_password_and_nothing_else(term):
    init(term)
    assert add(term, "amazon.ca", typed=[USER]) == 0
    assert term.out.strip().endswith("added amazon")
    # the passphrase first, then the username, then the password twice
    assert term.order == ["hidden", "visible", "hidden", "hidden"]
    assert term.asked == ["username: "]
    assert term.prompts == [
        "vault passphrase: ",
        "password for amazon: ",
        "password for amazon (again): ",
    ]
    assert decrypted()["amazon"] == {
        "kind": "password",
        "site": "amazon.ca",
        "username": USER,
        "password": PASSWORD,
        "show_username": False,
        "frozen": None,
    }  # no login_url and no hosts: the site is the gate


def test_with_the_username_given_a_site_asks_nothing_visible(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    assert term.asked == []
    assert decrypted()["amazon"]["username"] == USER


def test_the_site_is_lower_cased_and_the_label_is_its_name(term):
    init(term)
    assert add(term, "WWW.Amazon.CA", "--user", USER) == 0
    assert decrypted()["amazon"]["site"] == "amazon.ca"  # www. is never part of a site


def test_a_site_under_a_two_part_suffix_is_named_for_its_owner(term):
    init(term)
    assert add(term, "login.bbc.co.uk", "--user", USER) == 0
    assert "bbc" in decrypted()


def test_label_names_the_login_when_the_first_word_is_a_site(term):
    init(term)
    assert add(term, "amazon.ca", "--label", "shop", "--user", USER) == 0
    assert set(decrypted()) == {"shop"}
    assert decrypted()["shop"]["site"] == "amazon.ca"


def test_a_site_may_also_come_with_a_login_url(term):
    init(term)
    assert add(term, "amazon.ca", "--login-url", URL, "--user", USER) == 0
    entry = decrypted()["amazon"]
    assert entry["site"] == "amazon.ca"
    assert entry["login_url"] == URL
    assert entry["hosts"] == ["accounts.example.com"]  # exactly as for any entry


def test_a_url_is_the_sign_in_page_and_its_host_is_the_site(term):
    init(term)
    url = "https://www.amazon.ca/ap/signin"
    assert add(term, url, "--user", USER) == 0
    entry = decrypted()["amazon"]
    assert entry["site"] == "amazon.ca"  # www. dropped
    assert entry["login_url"] == url
    assert entry["hosts"] == ["www.amazon.ca"]


def test_a_site_may_be_given_a_provider_to_sign_in_through(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    code = term.run(
        "add", "amazon.ca", "--label", "az", "--via", "amazon", hidden=[PASSPHRASE]
    )
    assert code == 0
    assert decrypted()["az"]["via"] == "amazon"


def test_the_password_can_come_from_stdin(term):
    init(term)
    code = term.run(
        "add", "amazon.ca", "--user", USER, "--password-stdin",
        hidden=[PASSPHRASE], stdin=FakeStdin(PASSWORD + "\n"),
    )  # fmt: skip
    assert code == 0
    assert decrypted()["amazon"]["password"] == PASSWORD


def test_the_old_full_form_is_unchanged(term):
    init(term)
    code = term.run(
        "add", "work", "--site", "example.com", "--login-url", URL, "--user", "u",
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )  # fmt: skip
    assert code == 0
    assert decrypted()["work"] == {
        "kind": "password",
        "site": "example.com",
        "login_url": URL,
        "hosts": ["accounts.example.com"],
        "username": "u",
        "password": PASSWORD,
        "show_username": False,
        "frozen": None,
    }


def test_a_label_with_no_site_still_asks_for_the_site_and_the_page(term):
    init(term)
    code = term.run(
        "add", "work", "--user", "u",
        hidden=[PASSPHRASE, PASSWORD, PASSWORD], typed=["example.com", URL],
    )  # fmt: skip
    assert code == 0
    assert term.asked == [
        "site this login is for (example.com): ",
        "sign-in page, https://... (empty: sign in through another login): ",
    ]
    assert decrypted()["work"]["login_url"] == URL


# ------------------------------------------------------------------ the label


def test_a_derived_label_that_is_taken_is_refused_and_names_label(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    before = vault_store.VAULT_PATH.read_bytes()
    assert add(term, "www.amazon.ca", "--user", USER) == 1
    assert "--label" in term.err
    assert "'amazon' already exists" in term.err
    assert "amazon.ca" in term.err  # whose it is
    assert PASSWORD not in term.err
    assert vault_store.VAULT_PATH.read_bytes() == before  # nothing overwritten
    assert set(decrypted()) == {"amazon"}  # and nothing suffixed
    assert add(term, "www.amazon.ca", "--label", "amazon-www", "--user", USER) == 0
    assert set(decrypted()) == {"amazon", "amazon-www"}


def test_a_given_label_that_is_taken_keeps_its_old_refusal(term):
    init(term)
    assert add(term, "amazon.ca", "--label", "shop", "--user", USER) == 0
    assert add(term, "other.ca", "--label", "shop", "--user", USER) == 1
    assert "already exists; `stealthy login edit`" in term.err


def test_a_label_that_cannot_be_derived_asks_for_label(term):
    init(term)
    assert add(term, "http://127.0.0.1/x", "--user", USER) == 2
    assert "--label NAME" in term.err
    assert term.prompts == []


# ------------------------------------------------------------------ refusals


@pytest.mark.parametrize(
    ("argv", "says"),
    [
        (["co.uk"], "public suffix"),
        (["github.io"], "public suffix"),
        (["amazon.ca/signin"], "bare host"),
        (["amazon.ca:8443"], "bare host"),
        (["me@amazon.ca"], "bare host"),
        (["1.2.3.4"], "IP address"),
        (["http://amazon.ca/signin"], "https://"),
        (["https://me:pw@amazon.ca/signin"], "credentials"),
        (["amazon.ca", "--site", "other.com"], "site is given twice"),
        (["amazon.ca", "--host", "x.amazon.ca"], "--login-url"),
        (["work", "--label", "other"], "label is given twice"),
        (["https://amazon.ca/s", "--login-url", URL], "given twice"),
        (["https://amazon.ca/s", "--via", "work"], "exclude each other"),
    ],
)
def test_a_bad_first_word_or_flag_is_refused_before_anything_is_asked(term, argv, says):
    init(term)
    before = vault_store.VAULT_PATH.read_bytes()
    code = term.run("add", *argv, "--user", USER, hidden=[PASSPHRASE], typed=[])
    assert code == 2
    assert says in term.err
    assert term.prompts == [] and term.asked == []
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_without_a_terminal_a_site_names_the_username_it_still_needs(term):
    init(term)
    code = term.run("add", "amazon.ca", hidden=[PASSPHRASE], stdin=FakeStdin(tty=False))
    assert code == 2
    assert "--user" in term.err
    assert term.prompts == []


# ------------------------------------------------------------------ list and edit


def test_list_shows_the_site_of_a_site_only_login_and_never_a_secret(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    assert term.run("list", "--usernames", hidden=[PASSPHRASE]) == 0
    assert term.out.startswith("amazon  password  amazon.ca  any page of the site")
    assert PASSWORD not in term.out + term.err


def test_edit_gives_a_site_only_login_a_sign_in_page(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    code = term.run(
        "edit", "amazon", "--login-url", "https://www.amazon.ca/ap/signin",
        hidden=[PASSPHRASE],
    )  # fmt: skip
    assert code == 0
    entry = decrypted()["amazon"]
    assert entry["login_url"] == "https://www.amazon.ca/ap/signin"
    assert entry["hosts"] == ["www.amazon.ca"]


def test_edit_refuses_hosts_on_a_site_only_login(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    before = vault_store.VAULT_PATH.read_bytes()
    code = term.run("edit", "amazon", "--host", "x.amazon.ca", hidden=[PASSPHRASE])
    assert code == 1
    assert "hosts" in term.err
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_edit_site_says_where_a_site_only_login_may_now_be_typed(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    code = term.run("edit", "amazon", "--site", "www.amazon.com", hidden=[PASSPHRASE])
    assert code == 0
    assert decrypted()["amazon"]["site"] == "www.amazon.com"
    assert "https://amazon.com/ and https://www.amazon.com/ only" in term.out


def test_edit_site_of_a_login_with_a_page_says_nothing_about_a_gate(term):
    init(term)
    assert add(term, "amazon.ca", "--login-url", URL, "--user", USER) == 0
    code = term.run("edit", "amazon", "--site", "amazon.com", hidden=[PASSPHRASE])
    assert code == 0
    assert "only" not in term.out  # its hosts are the page's, unchanged
    assert decrypted()["amazon"]["hosts"] == ["accounts.example.com"]


def test_edit_refuses_a_site_that_cannot_limit_a_password(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    before = vault_store.VAULT_PATH.read_bytes()
    code = term.run("edit", "amazon", "--site", "co.uk", hidden=[PASSPHRASE])
    assert code == 1
    assert "public suffix" in term.err
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_audit_shows_the_host_a_sign_in_form_was_found_on(term):
    vault_store.audit("amazon", "inst-1", "agent", "logged_in", host="www.amazon.ca")
    vault_store.audit("work", "inst-1", "agent", "logged_in")
    assert term.run("audit", hidden=[]) == 0
    first, second = term.out.splitlines()
    assert first.endswith("logged_in  form on www.amazon.ca")
    assert second.endswith("logged_in")


# ------------------------------------------------------------------ the order of asking


def test_the_prompts_come_in_one_order_passphrase_username_password(term):
    """Pinned: a person never types a username or a password for a vault the
    passphrase does not open."""
    init(term)
    assert add(term, "amazon.ca", typed=[USER]) == 0
    assert term.prompts[0] == "vault passphrase: "
    assert term.asked == ["username: "]
    assert term.order[:2] == ["hidden", "visible"]
    assert term.prompts[1:] == [
        "password for amazon: ",
        "password for amazon (again): ",
    ]


def test_a_wrong_passphrase_stops_before_the_username_is_asked(term):
    init(term)
    before = vault_store.VAULT_PATH.read_bytes()
    code = term.run(
        "add",
        "amazon.ca",
        hidden=["not the passphrase", PASSWORD, PASSWORD],
        typed=[USER],
    )
    assert code == 1
    assert term.asked == []  # the username was never asked
    assert term.prompts == ["vault passphrase: "]  # nor the password
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_a_taken_label_stops_before_the_username_is_asked(term):
    init(term)
    assert add(term, "amazon.ca", typed=[USER]) == 0
    code = term.run(
        "add", "amazon.ca", hidden=[PASSPHRASE, PASSWORD, PASSWORD], typed=[USER]
    )
    assert code == 1
    assert "--label" in term.err
    assert term.asked == []
    assert term.prompts == ["vault passphrase: "]


def test_a_refusal_that_needs_no_secret_comes_before_the_passphrase(term):
    init(term)
    for word in ("co.uk", "1.2.3.4", "amazon.ca/signin"):
        assert term.run("add", word, hidden=[PASSPHRASE], typed=[USER]) in (1, 2)
        assert term.order == [], word  # nothing was asked, not even the passphrase


def test_edit_opens_the_vault_before_it_asks_for_the_new_password(term):
    init(term)
    assert add(term, "amazon.ca", typed=[USER]) == 0
    code = term.run("edit", "amazon", "--password", hidden=[PASSPHRASE, "n3w", "n3w"])
    assert code == 0, term.err
    assert term.prompts == [
        "vault passphrase: ",
        "password for amazon: ",
        "password for amazon (again): ",
    ]
