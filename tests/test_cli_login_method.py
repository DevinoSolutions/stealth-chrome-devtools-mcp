"""``stealthy vault add``: how a login signs in is ASKED (``cli_login_method``).

Driven through ``cli.main`` with the scripted terminal of ``test_cli_login``. Synthetic
credentials only; the vault is a file under a temporary directory.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp import cli_login
from stealth_chrome_devtools_mcp.embedded import vault_crypto, vault_store
from test_cli_login import PASSWORD, FakeStdin, Terminal, _no_backend, decrypted, init
from vault_helpers import PASSPHRASE, reset

USER = "someone@example.test"
GMAIL = "person@gmail.test"
MENU = "choice (1-5; Enter is 1): "
ONE_ACCOUNT = "choice (1-2; Enter is 1): "  # the account, and "another account"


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


def google(term, label="google", user=GMAIL):
    """A Google account login, added the long way."""
    code = term.run(
        "add", "google.com", "--label", label, "--user", user,
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )  # fmt: skip
    assert code == 0


# ------------------------------------------------------------- the question


def test_a_site_asks_how_it_signs_in_before_any_secret(term):
    init(term)
    code = term.run(
        "add", "amazon.ca", typed=["", USER], hidden=[PASSPHRASE, PASSWORD, PASSWORD]
    )
    assert code == 0
    assert term.asked == [MENU, "username: "]
    assert term.order == ["visible", "hidden", "visible", "hidden", "hidden"]
    out = term.out
    assert "how do you sign in to amazon.ca?" in out
    for line in (
        "1  username and password",
        "2  Google",
        "3  Microsoft",
        "4  LinkedIn",
    ):
        assert line in out
    assert decrypted()["amazon"]["kind"] == "password"  # Enter is the first


@pytest.mark.parametrize("answer", ["1", "password", "p"])
def test_the_first_choice_is_the_login_it_always_was(term, answer):
    init(term)
    code = term.run(
        "add", "amazon.ca", typed=[answer, USER],
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )  # fmt: skip
    assert code == 0
    assert decrypted()["amazon"]["username"] == USER


@pytest.mark.parametrize(
    "argv",
    [
        ("--user", USER),
        ("--login-url", "https://www.amazon.ca/ap/signin", "--user", USER),
        ("--with", "password", "--user", USER),
    ],
)
def test_a_command_line_that_already_says_is_not_asked(term, argv):
    init(term)
    code = term.run("add", "amazon.ca", *argv, hidden=[PASSPHRASE, PASSWORD, PASSWORD])
    assert code == 0
    assert term.asked == []


def test_without_a_terminal_nothing_is_asked(term):
    init(term)
    code = term.run("add", "amazon.ca", hidden=[PASSPHRASE], stdin=FakeStdin(tty=False))
    assert code == 2
    assert term.asked == []
    assert "missing --user" in term.err


def test_an_answer_that_is_no_choice_is_asked_again(term):
    init(term)
    google(term)
    code = term.run("add", "amazon.ca", typed=["9", "x", "2", ""], hidden=[PASSPHRASE])
    assert code == 0
    assert term.asked == [MENU, MENU, MENU, ONE_ACCOUNT]
    assert "choose a number from 1 to 5" in term.out


# ---------------------------------------------------- an account that is there


@pytest.mark.parametrize("answer", ["2", "google", "g", "GOOGLE"])
def test_google_offers_the_one_google_account_first_and_asks_nothing_else(term, answer):
    init(term)
    google(term)
    code = term.run("add", "amazon.ca", typed=[answer, ""], hidden=[PASSPHRASE])
    assert code == 0
    assert term.asked == [MENU, ONE_ACCOUNT]  # Enter is the account itself
    assert "1  google  (" + GMAIL + ")" in term.out
    assert "2  another Google account" in term.out
    assert term.prompts == ["vault passphrase: "]  # no password: the account has it
    assert decrypted()["amazon"] == {
        "kind": "provider",
        "site": "amazon.ca",
        "via": "google",
        "allow_consent": False,
    }
    assert "added amazon (amazon.ca)" in term.out
    assert "signs in with Google, through the login 'google'" in term.out


def test_an_account_is_known_by_its_site_not_by_its_label(term):
    init(term)
    code = term.run(
        "add", "accounts.google.com", "--label", "work-id", "--user", GMAIL,
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )  # fmt: skip
    assert code == 0
    code = term.run(
        "add", "amazon.ca", "--with", "google", typed=[""], hidden=[PASSPHRASE]
    )
    assert code == 0
    assert decrypted()["amazon"]["via"] == "work-id"


def test_several_accounts_are_listed_with_their_emails_to_choose_from(term):
    init(term)
    google(term)
    google(term, label="google-work", user="me@work.test")
    code = term.run("add", "amazon.ca", typed=["2", "2"], hidden=[PASSPHRASE])
    assert code == 0
    assert "which Google account?" in term.out
    assert f"1  google  ({GMAIL})" in term.out
    assert "2  google-work  (me@work.test)" in term.out
    assert "3  another Google account" in term.out
    assert decrypted()["amazon"]["via"] == "google-work"


def test_a_login_of_another_site_is_not_offered_as_an_account(term):
    init(term)
    google(term)
    code = term.run(
        "add", "notgoogle.com", "--user", USER, hidden=[PASSPHRASE, PASSWORD, PASSWORD]
    )
    assert code == 0
    code = term.run(
        "add", "amazon.ca", "--with", "google", typed=[""], hidden=[PASSPHRASE]
    )
    assert code == 0
    assert (
        decrypted()["amazon"]["via"] == "google"
    )  # the only Google one, Enter picks it


# ------------------------------------------------- an account that is not there


def test_google_with_no_account_asks_for_it_and_stores_both(term):
    init(term)
    code = term.run(
        "add", "amazon.ca", typed=["2", GMAIL], hidden=[PASSPHRASE, PASSWORD, PASSWORD]
    )
    assert code == 0
    assert term.asked == [MENU, "Google email: "]
    assert term.prompts == [
        "vault passphrase: ",
        "password for google: ",
        "password for google (again): ",
    ]
    entries = decrypted()
    assert entries["google"] == {
        "kind": "password",
        "site": "google.com",
        "hosts": ["google.com", "www.google.com", "accounts.google.com"],
        "username": GMAIL,
        "password": PASSWORD,
        "show_username": False,
        "frozen": None,
    }
    assert entries["amazon"]["via"] == "google"
    assert "added google (google.com)" in term.out
    assert "added amazon (amazon.ca)" in term.out


def test_the_next_site_reuses_the_account_that_was_added(term):
    init(term)
    term.run(
        "add", "amazon.ca", typed=["2", GMAIL], hidden=[PASSPHRASE, PASSWORD, PASSWORD]
    )
    code = term.run("add", "shop.example", typed=["2", ""], hidden=[PASSPHRASE])
    assert code == 0
    assert term.asked == [MENU, ONE_ACCOUNT]
    assert decrypted()["shop"]["via"] == "google"


def test_another_account_is_added_under_a_label_that_is_asked_for(term):
    init(term)
    google(term)
    google(term, label="google-work", user="me@work.test")
    code = term.run(
        "add", "amazon.ca", "--with", "google",
        typed=["3", "google-home", "home@gmail.test"],
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )  # fmt: skip
    assert code == 0
    entries = decrypted()
    assert entries["google-home"]["username"] == "home@gmail.test"
    assert entries["amazon"]["via"] == "google-home"


@pytest.mark.parametrize(
    ("name", "site", "extra"),
    [
        ("microsoft", "microsoft.com", ["login.microsoftonline.com", "login.live.com"]),
        ("linkedin", "linkedin.com", []),
    ],
)
def test_microsoft_and_linkedin_are_accounts_too(term, name, site, extra):
    init(term)
    code = term.run(
        "add", "amazon.ca", "--with", name, typed=["me@work.test"],
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )  # fmt: skip
    assert code == 0
    entries = decrypted()
    assert entries[name]["site"] == site
    assert entries[name]["hosts"] == [site, f"www.{site}", *extra]
    assert entries["amazon"]["via"] == name


def test_the_one_account_can_be_passed_over_for_another(term):
    init(term)
    google(term)
    code = term.run(
        "add", "amazon.ca", "--with", "google",
        typed=["2", "google-home", "home@gmail.test"],
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )  # fmt: skip
    assert code == 0
    assert term.asked[0] == ONE_ACCOUNT
    assert decrypted()["amazon"]["via"] == "google-home"


def test_without_a_terminal_the_only_account_is_used_unasked(term):
    init(term)
    google(term)
    code = term.run(
        "add", "amazon.ca", "--with", "google",
        hidden=[PASSPHRASE], stdin=FakeStdin(tty=False),
    )  # fmt: skip
    assert code == 0
    assert term.asked == []
    assert decrypted()["amazon"]["via"] == "google"


# ------------------------------------------------- an account that lacks a host


def test_an_account_without_the_sign_in_host_is_warned_about_and_left_alone(term):
    init(term)
    google(term)  # `vault add google.com`: google.com and www.google.com only
    before = decrypted()["google"]
    code = term.run("add", "amazon.ca", typed=["2", ""], hidden=[PASSPHRASE])
    assert code == 0
    assert "accounts.google.com" in term.out
    assert (
        "stealthy login edit google --host google.com --host www.google.com "
        "--host accounts.google.com"
    ) in term.out
    assert decrypted()["google"] == before  # nothing was changed
    assert decrypted()["amazon"]["via"] == "google"


def test_an_account_that_has_the_sign_in_host_is_not_warned_about(term):
    init(term)
    term.run(
        "add", "amazon.ca", typed=["2", GMAIL], hidden=[PASSPHRASE, PASSWORD, PASSWORD]
    )
    code = term.run("add", "shop.example", typed=["2", ""], hidden=[PASSPHRASE])
    assert code == 0
    assert "--host" not in term.out


# ------------------------------------------------------------------ refusals


def test_with_password_and_via_exclude_each_other(term):
    init(term)
    google(term)
    code = term.run("add", "amazon.ca", "--with", "password", "--via", "google")
    assert code == 2
    assert "--with password" in term.err
    assert "--via" in term.err
    assert term.prompts == []  # refused before the passphrase
    assert term.asked == []
    assert "amazon" not in decrypted()


def test_input_that_ends_at_the_account_menu_chooses_nothing(term):
    init(term)
    google(term)
    google(term, label="google-work", user="me@work.test")
    code = term.run(
        "add", "amazon.ca", "--with", "google",
        typed=[EOFError], hidden=[PASSPHRASE],
    )  # fmt: skip
    assert code == 1
    assert "--via LABEL" in term.err
    assert "amazon" not in decrypted()


def test_input_that_ends_at_the_menu_of_the_one_account_chooses_nothing(term):
    init(term)
    google(term)
    code = term.run(
        "add", "amazon.ca", "--with", "google", typed=[EOFError], hidden=[PASSPHRASE]
    )
    assert code == 1
    assert "amazon" not in decrypted()


def test_with_a_provider_refuses_the_flags_of_a_password_login(term):
    init(term)
    code = term.run("add", "amazon.ca", "--with", "google", "--user", USER)
    assert code == 2
    assert "--user do not apply to a login that signs in with Google" in term.err
    assert term.prompts == []  # refused before the passphrase


def test_without_a_terminal_a_missing_account_names_the_command_that_adds_it(term):
    init(term)
    code = term.run(
        "add", "amazon.ca", "--with", "google",
        hidden=[PASSPHRASE], stdin=FakeStdin(tty=False),
    )  # fmt: skip
    assert code == 1
    assert "the vault has no Google account" in term.err
    assert "stealthy vault add google.com" in term.err
    assert "amazon" not in decrypted()


def test_without_a_terminal_several_accounts_name_via(term):
    init(term)
    google(term)
    google(term, label="google-work", user="me@work.test")
    code = term.run(
        "add", "amazon.ca", "--with", "google",
        hidden=[PASSPHRASE], stdin=FakeStdin(tty=False),
    )  # fmt: skip
    assert code == 1
    assert "google, google-work" in term.err
    assert "--via LABEL" in term.err


def test_a_wrong_passphrase_stops_before_the_account_is_asked_for(term):
    init(term)
    code = term.run("add", "amazon.ca", typed=["2"], hidden=["not the passphrase"])
    assert code == 1
    assert term.asked == [MENU]
    assert decrypted() == {}


def test_an_account_whose_two_passwords_differ_writes_nothing(term):
    init(term)
    code = term.run(
        "add", "amazon.ca", typed=["2", GMAIL], hidden=[PASSPHRASE, PASSWORD, "other"]
    )
    assert code == 1
    assert decrypted() == {}
