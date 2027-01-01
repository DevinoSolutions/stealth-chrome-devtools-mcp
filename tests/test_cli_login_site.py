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

#: ``add``'s question about how the login signs in (``cli_login_method``); Enter, the
#: first choice, is a login with its own username and password.
HOW = "choice (1-5; Enter is 1): "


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
    assert add(term, "amazon.ca", typed=["", USER]) == 0
    assert "\nadded amazon (amazon.ca)" in term.out
    # how it signs in, the passphrase, then the username, then the password twice
    assert term.order == ["visible", "hidden", "visible", "hidden", "hidden"]
    assert term.asked == [HOW, "username: "]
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
        "hosts": ["amazon.ca", "www.amazon.ca"],  # T-23723: written, never implied
        "frozen": None,
    }  # no login_url: the gate is the site, www., and what a person recorded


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
        hidden=[PASSPHRASE], stdin=FakeStdin(PASSWORD + "\n", tty=False),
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


def test_a_label_with_no_site_asks_for_the_site_and_never_for_a_page(term):
    init(term)
    code = term.run(
        "add", "work", "--user", "u",
        hidden=[PASSPHRASE, PASSWORD, PASSWORD], typed=["example.com"],
    )  # fmt: skip
    assert code == 0
    assert term.asked == ["site this login is for (example.com): "]
    assert "login_url" not in decrypted()["work"]  # discovery, unless --login-url


# ------------------------------------------------------------------ the label


def test_a_derived_label_that_is_taken_is_refused_and_names_label(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    before = vault_store.VAULT_PATH.read_bytes()
    piped = FakeStdin(PASSWORD + "\n", tty=False)
    assert (
        add(term, "www.amazon.ca", "--user", USER, "--password-stdin", stdin=piped) == 1
    )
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
    assert term.out.startswith(
        "amazon  password  amazon.ca  hosts amazon.ca,www.amazon.ca"
    )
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


def test_edit_host_records_a_host_of_the_site_on_a_site_only_login(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    code = term.run("edit", "amazon", "--host", "Signin.Amazon.CA", hidden=[PASSPHRASE])
    assert code == 0
    assert decrypted()["amazon"]["hosts"] == [
        "amazon.ca",
        "www.amazon.ca",
        "signin.amazon.ca",
    ]
    assert "https://signin.amazon.ca/ only" in term.out


def test_edit_host_may_name_a_host_of_another_site_because_a_person_chose_it(term):
    """Where a password may go is the person's call: `edit --host` is how a sign-in
    that lives on a partner domain is allowed, exactly as for a login with a page."""
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    assert term.run("edit", "amazon", "--host", "sso.partner.example",
                    hidden=[PASSPHRASE]) == 0  # fmt: skip
    assert decrypted()["amazon"]["hosts"] == [
        "amazon.ca",
        "www.amazon.ca",
        "sso.partner.example",
    ]


def test_edit_host_refuses_a_host_that_is_not_a_hostname(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    before = vault_store.VAULT_PATH.read_bytes()
    code = term.run("edit", "amazon", "--host", "a b;c", hidden=[PASSPHRASE])
    assert code == 1
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_edit_site_says_where_a_site_only_login_may_now_be_typed(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    code = term.run("edit", "amazon", "--site", "www.amazon.com", hidden=[PASSPHRASE])
    assert code == 0
    assert decrypted()["amazon"]["site"] == "www.amazon.com"
    assert "https://amazon.com/, https://www.amazon.com/ only" in term.out
    # the hosts recorded for the old site are not carried to the new one
    assert decrypted()["amazon"]["hosts"] == ["amazon.com", "www.amazon.com"]


def test_edit_site_of_a_login_with_a_page_says_where_it_is_typed(term):
    init(term)
    assert add(term, "amazon.ca", "--login-url", URL, "--user", USER) == 0
    code = term.run("edit", "amazon", "--site", "amazon.com", hidden=[PASSPHRASE])
    assert code == 0
    # its hosts are the page's, unchanged, and an edit says them (review F3)
    assert "typed on https://accounts.example.com/ only" in term.out
    assert "sign-in page is on https://accounts.example.com/" in term.out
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
    assert add(term, "amazon.ca", typed=["", USER]) == 0
    assert term.prompts[0] == "vault passphrase: "
    assert term.asked == [HOW, "username: "]
    assert term.order[:3] == ["visible", "hidden", "visible"]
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
        typed=["", USER],
    )
    assert code == 1
    assert term.asked == [HOW]  # the username was never asked
    assert term.prompts == ["vault passphrase: "]  # nor the password
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_a_taken_label_stops_before_the_username_is_asked(term):
    init(term)
    assert add(term, "amazon.ca", typed=["", USER]) == 0
    code = term.run(
        "add", "amazon.ca", "--user", USER, "--password-stdin", hidden=[PASSPHRASE],
        stdin=FakeStdin(PASSWORD + "\n", tty=False),
    )  # fmt: skip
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
    assert add(term, "amazon.ca", typed=["", USER]) == 0
    code = term.run("edit", "amazon", "--password", hidden=[PASSPHRASE, "n3w", "n3w"])
    assert code == 0, term.err
    assert term.prompts == [
        "vault passphrase: ",
        "password for amazon: ",
        "password for amazon (again): ",
    ]


# --------------------------------------------- a bare `add`, and --via (the owner's session)

ASK = "site or sign-in page (amazon.ca or https://...): "


def test_a_bare_add_asks_one_question_then_the_passphrase_then_the_username(term):
    """Found live: a bare `add` asked label, site and a sign-in page, and an empty
    page led to "label of the login to sign in through". One question now."""
    init(term)
    assert add(term, typed=["newegg.com", "", USER]) == 0
    assert term.asked == [ASK, HOW, "username: "]
    assert term.order == ["visible"] * 2 + ["hidden", "visible", "hidden", "hidden"]
    assert term.prompts[0] == "vault passphrase: "
    entry = decrypted()["newegg"]  # the label is made from the site, not asked for
    assert (entry["site"], entry["username"]) == ("newegg.com", USER)
    assert "login_url" not in entry and "via" not in entry


def test_a_bare_add_takes_a_sign_in_page_as_the_answer(term):
    init(term)
    url = "https://www.amazon.ca/ap/signin"
    assert add(term, typed=[url, USER]) == 0
    assert term.asked == [ASK, "username: "]
    assert decrypted()["amazon"]["login_url"] == url


def test_a_bare_add_answered_with_a_label_asks_for_the_site_only(term):
    init(term)
    assert add(term, typed=["newegg", "newegg.com", "", USER]) == 0
    assert term.asked == [
        ASK,
        "site this login is for (example.com): ",
        HOW,
        "username: ",
    ]
    assert not any("sign-in page," in question for question in term.asked)
    assert decrypted()["newegg"]["site"] == "newegg.com"


def test_a_bare_add_asks_again_for_an_answer_that_cannot_be_stored(term):
    init(term)
    assert add(term, typed=["co.uk", "newegg.com", "", USER]) == 0
    assert term.asked == [ASK, ASK, HOW, "username: "]
    assert "public suffix" in term.out
    assert term.order.index("hidden") == 3  # still before the passphrase


def test_a_bare_add_without_a_terminal_names_what_it_needs(term):
    init(term)
    assert term.run("add", stdin=FakeStdin(tty=False)) == 2
    assert (
        "error: missing SITE (amazon.ca or https://...), --user, --password-stdin\n"
        in term.err
    )
    assert term.order == []


def test_a_taken_label_is_asked_for_again_at_a_terminal_after_the_passphrase(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    assert add(term, "www.amazon.ca", typed=["", "amazon-uk", USER]) == 0
    assert term.asked == [
        HOW,
        "label for this one (a-z, 0-9 and '-'): ",
        "username: ",
    ]
    assert term.order[:2] == ["visible", "hidden"]  # the passphrase before the label
    assert "a login named 'amazon' already exists (for amazon.ca)" in term.out
    assert set(decrypted()) == {"amazon", "amazon-uk"}


def test_via_that_names_no_login_says_which_logins_exist(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    assert add(term, "newegg.com", "--user", USER) == 0
    code = term.run("add", "shop.example", "--via", "nope", hidden=[PASSPHRASE])
    assert code == 1
    assert "error: no login named nope; logins: amazon, newegg" in term.err
    assert term.order == ["hidden"]  # after the passphrase, before anything else
    assert set(decrypted()) == {"amazon", "newegg"}  # nothing written


def test_via_that_names_a_provider_login_is_not_a_password_login(term):
    init(term)
    assert add(term, "amazon.ca", "--user", USER) == 0
    assert term.run("add", "a.example", "--via", "amazon", hidden=[PASSPHRASE]) == 0
    code = term.run("add", "b.example", "--via", "a", hidden=[PASSPHRASE])
    assert code == 1
    assert "a is not a password login; logins: amazon" in term.err


@pytest.mark.parametrize(
    ("via", "says"),
    [("Bad Label", "cannot be the login to sign in through"), ("shop", "itself")],
)
def test_via_that_cannot_be_a_login_is_refused_before_the_passphrase(term, via, says):
    init(term)
    code = term.run(
        "add", "shop", "--site", "s.example", "--via", via, hidden=[PASSPHRASE]
    )
    assert code == 2
    assert says in term.err
    assert term.order == []


def test_a_login_url_is_never_asked_for_only_given(term):
    init(term)
    assert add(term, "newegg.com", "--user", USER) == 0
    assert not any("sign-in page," in q for q in term.asked)
    assert (
        add(term, "newegg.com", "--label", "n2", "--login-url", URL, "--user", USER)
        == 0
    )
    assert decrypted()["n2"]["login_url"] == URL


def test_host_given_to_a_site_only_add_names_the_edit_command_with_the_hosts_it_has(
    term,
):
    """``--host`` REPLACES what is recorded, so the command that is printed for later
    carries the site and ``www.`` too."""
    init(term)
    code = term.run(
        "add", "amazon.ca", "--host", "x.amazon.ca", "--user", USER,
        hidden=[PASSPHRASE], typed=[],
    )  # fmt: skip
    assert code == 2
    assert (
        "`stealthy login edit LABEL --host amazon.ca --host www.amazon.ca --host HOST`"
        in term.err
    )
