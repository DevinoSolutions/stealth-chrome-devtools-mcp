"""``stealthy vault add SITE --provider google --account EMAIL``: a login that stores no
password (``cli_login_account``), through ``cli.main`` with the scripted terminal of
``test_cli_login``, and through the real backend routes of ``test_cli_login_unlocked``.
Synthetic accounts only; the vault is a file under a temporary directory.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp import cli_login
from stealth_chrome_devtools_mcp.embedded import vault_crypto, vault_routes, vault_store
from test_cli_login import FakeStdin, Terminal, _no_backend, decrypted, init
from test_cli_login_unlocked import Fleet, own
from vault_helpers import PASSPHRASE, make_vault, password_entry, provider_entry, reset

ACCOUNT = "owner@example.com"
MENU = "choice (1-5; Enter is 1): "
ENTRY = {
    "kind": "provider",
    "site": "shop.example",
    "provider": "google",
    "account": ACCOUNT,
    "allow_consent": False,
}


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


def passphrase_only():
    return [PASSPHRASE]


# ------------------------------------------------------------- the flags, no backend


def test_provider_and_account_store_a_login_with_no_password(term):
    init(term)
    code = term.run(
        "add", "shop.example", "--provider", "google", "--account", ACCOUNT,
        hidden=passphrase_only(),
    )  # fmt: skip
    assert code == 0, term.err
    assert term.prompts == ["vault passphrase: "]  # nothing else is secret
    assert decrypted()["shop"] == ENTRY
    assert "added shop (shop.example)" in term.out
    assert f"signs in with google as {ACCOUNT}" in term.out
    assert "no password is stored" in term.out


def test_consent_and_a_sign_in_page_are_kept(term):
    init(term)
    code = term.run(
        "add", "shop.example", "--provider", "google", "--account", ACCOUNT,
        "--allow-consent", "--login-url", "https://accounts.shop.example/login",
        hidden=passphrase_only(),
    )  # fmt: skip
    assert code == 0, term.err
    assert decrypted()["shop"] == {
        **ENTRY,
        "allow_consent": True,
        "login_url": "https://accounts.shop.example/login",
    }


@pytest.mark.parametrize(
    "extra, flag",
    [
        (["--user", "someone"], "--user"),
        (["--via", "work"], "--via"),
        (["--host", "shop.example"], "--host"),
        (["--home-url", "https://shop.example/home"], "--home-url"),
        (["--show-username"], "--show-username"),
        (["--password-stdin"], "--password-stdin"),
        (["--with", "google"], "--with"),
    ],
)
def test_a_flag_of_a_password_login_is_refused_by_name_before_the_passphrase(
    term, extra, flag
):
    init(term)
    code = term.run(
        "add", "shop.example", "--provider", "google", "--account", ACCOUNT, *extra,
        hidden=[],
    )  # fmt: skip
    assert code == 2
    assert flag in term.err or "--provider, --account do not apply" in term.err
    assert term.prompts == []
    assert "shop" not in decrypted()


@pytest.mark.parametrize("provider", ["microsoft", "linkedin", "apple", "Google"])
def test_a_provider_that_is_not_read_is_refused_naming_the_one_that_is(term, provider):
    init(term)
    code = term.run(
        "add", "shop.example", "--provider", provider, "--account", ACCOUNT, hidden=[]
    )
    assert code == 2
    assert "google" in term.err and provider in term.err
    assert "shop" not in decrypted()


def test_a_bad_account_is_refused_before_the_passphrase(term):
    init(term)
    code = term.run(
        "add",
        "shop.example",
        "--provider",
        "google",
        "--account",
        "two words",
        hidden=[],
    )
    assert code == 2
    assert "--account" in term.err
    assert term.prompts == []


def test_without_a_terminal_both_flags_are_needed_and_nothing_is_asked(term):
    init(term)
    for argv, missing in (
        (["--provider", "google"], "--account"),
        (["--account", ACCOUNT], "--provider"),
    ):
        code = term.run(
            "add", "shop.example", *argv, hidden=[], stdin=FakeStdin(tty=False)
        )
        assert code == 2, argv
        assert missing in term.err
        assert term.asked == []
    assert "shop" not in decrypted()


def test_a_taken_label_is_refused_and_the_other_login_is_kept(term):
    init(term)
    assert (
        term.run(
            "add",
            "shop.example",
            "--user",
            "u@x.test",
            hidden=[PASSPHRASE, "pw-xx-yy-zz-1", "pw-xx-yy-zz-1"],
            typed=["1"],
        )
        == 0
    )
    before = decrypted()["shop"]
    code = term.run(
        "add", "shop.example", "--provider", "google", "--account", ACCOUNT,
        hidden=passphrase_only(), stdin=FakeStdin(tty=False),
    )  # fmt: skip
    assert code != 0
    assert decrypted()["shop"] == before


# ------------------------------------------------------------------- the question


def test_the_question_has_a_last_choice_that_stores_no_password(term):
    init(term)
    code = term.run(
        "add", "shop.example", typed=["5", ACCOUNT], hidden=passphrase_only()
    )
    assert code == 0, term.err
    assert term.asked == [MENU, "the google account (email) to pick: "]
    assert (
        "5  Google, already signed in in this browser (no password stored)" in term.out
    )
    assert "1  username and password" in term.out  # the first four are where they were
    assert "4  LinkedIn" in term.out
    assert term.prompts == ["vault passphrase: "]
    assert decrypted()["shop"] == ENTRY


def test_the_last_choice_is_named_by_its_word_too(term):
    init(term)
    code = term.run(
        "add", "shop.example", typed=["signed-in", ACCOUNT], hidden=passphrase_only()
    )
    assert code == 0, term.err
    assert decrypted()["shop"] == ENTRY


def test_a_command_line_that_names_the_provider_is_not_asked_the_question(term):
    init(term)
    code = term.run(
        "add", "shop.example", "--provider", "google", typed=[ACCOUNT],
        hidden=passphrase_only(),
    )  # fmt: skip
    assert code == 0, term.err
    assert term.asked == ["the google account (email) to pick: "]
    assert decrypted()["shop"] == ENTRY


# ------------------------------------------------------- through an unlocked backend


@pytest.fixture
def fleet(monkeypatch):
    return Fleet(monkeypatch, {1: own()})


def unlocked(entries=None):
    key = make_vault({"work": password_entry()} if entries is None else entries)
    vault_store.unlock(key, None)
    return key


def test_an_unlocked_backend_takes_it_without_the_passphrase(term, fleet):
    unlocked()
    code = term.run(
        "add", "shop.example", "--provider", "google", "--account", ACCOUNT, hidden=[]
    )
    assert code == 0, term.err
    assert term.prompts == []
    assert fleet.adds() == [1]
    assert "vault is unlocked, no passphrase needed" in term.out
    assert decrypted()["shop"] == ENTRY
    assert decrypted()["work"] == password_entry()


def test_without_a_terminal_an_unlocked_backend_takes_it_and_nothing_is_asked(
    term, fleet
):
    unlocked()
    code = term.run(
        "add", "shop.example", "--provider", "google", "--account", ACCOUNT,
        hidden=[], stdin=FakeStdin(tty=False),
    )  # fmt: skip
    assert code == 0, term.err
    assert term.asked == [] and term.prompts == []
    assert decrypted()["shop"] == ENTRY


def test_a_backend_that_declines_leaves_the_passphrase_path(term, fleet):
    unlocked()
    fleet.add_reply = (409, {"reason": "locked"})
    code = term.run(
        "add", "shop.example", "--provider", "google", "--account", ACCOUNT,
        hidden=passphrase_only(),
    )  # fmt: skip
    assert code == 0, term.err
    assert term.prompts == ["vault passphrase: "]
    assert decrypted()["shop"] == ENTRY
    assert [m for _p, m, path in fleet.sent if path == vault_routes.ADD_PATH] == [
        "POST"
    ]


# ---------------------------------------------------------------------- edit, list


def test_edit_changes_the_account_and_consent_through_the_backend(term, fleet):
    unlocked({"shop": dict(ENTRY)})
    code = term.run("edit", "shop", "--account", "other@example.com", "--allow-consent")
    assert code == 0, term.err
    assert term.prompts == []
    assert decrypted()["shop"] == {
        **ENTRY, "account": "other@example.com", "allow_consent": True
    }  # fmt: skip


def test_edit_changes_it_with_the_passphrase_too(term):
    init(term)
    assert (
        term.run(
            "add",
            "shop.example",
            "--provider",
            "google",
            "--account",
            ACCOUNT,
            hidden=passphrase_only(),
        )
        == 0
    )
    code = term.run(
        "edit", "shop", "--account", "other@example.com", hidden=passphrase_only()
    )
    assert code == 0, term.err
    assert decrypted()["shop"]["account"] == "other@example.com"


def test_edit_refuses_a_password_logins_flag_on_it_by_name(term):
    init(term)
    assert (
        term.run(
            "add",
            "shop.example",
            "--provider",
            "google",
            "--account",
            ACCOUNT,
            hidden=passphrase_only(),
        )
        == 0
    )
    code = term.run("edit", "shop", "--user", "u@x.test", hidden=passphrase_only())
    assert code == 2
    assert "do not apply to a provider login" in term.err
    assert decrypted()["shop"] == ENTRY


def test_edit_refuses_the_account_flag_on_a_password_login(term):
    init(term)
    assert (
        term.run(
            "add",
            "shop.example",
            "--user",
            "u@x.test",
            typed=["1"],
            hidden=[PASSPHRASE, "pw-xx-yy-zz-1", "pw-xx-yy-zz-1"],
        )
        == 0
    )
    code = term.run("edit", "shop", "--account", ACCOUNT, hidden=passphrase_only())
    assert code == 2
    assert "do not apply to a password login" in term.err


def test_naming_via_turns_it_into_a_login_through_another(term):
    init(term)
    assert (
        term.run(
            "add",
            "shop.example",
            "--provider",
            "google",
            "--account",
            ACCOUNT,
            hidden=passphrase_only(),
        )
        == 0
    )
    entries = decrypted()
    entries["work"] = password_entry()
    key = vault_crypto.derive_key(
        PASSPHRASE, vault_crypto.read_file(vault_store.VAULT_PATH)
    )
    document = vault_crypto.read_file(vault_store.VAULT_PATH)
    vault_crypto.write_file(
        vault_store.VAULT_PATH,
        vault_crypto.seal(key, document, {"entries": entries}),
        expect=document.get("nonce"),
    )
    code = term.run("edit", "shop", "--via", "work", hidden=passphrase_only())
    assert code == 0, term.err
    assert decrypted()["shop"] == {
        "kind": "provider", "site": "shop.example", "via": "work", "allow_consent": False
    }  # fmt: skip


def test_list_shows_the_provider_and_the_account(term):
    init(term)
    assert (
        term.run(
            "add",
            "shop.example",
            "--provider",
            "google",
            "--account",
            ACCOUNT,
            hidden=passphrase_only(),
        )
        == 0
    )
    assert term.run("list", "--ask-passphrase", hidden=passphrase_only()) == 0
    assert f"google as {ACCOUNT}" in term.out
    assert "via " not in term.out


def test_list_through_the_backend_shows_it_too(term, fleet):
    unlocked(
        {
            "work": password_entry(),
            "shop": dict(ENTRY),
            "gh": provider_entry(via="work"),
        }
    )
    assert term.run("list") == 0, term.err
    lines = {line.split()[0]: line for line in term.out.splitlines() if line.strip()}
    assert f"google as {ACCOUNT}" in lines["shop"]
    assert "via work" in lines["gh"]
