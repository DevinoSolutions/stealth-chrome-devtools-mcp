"""A person typing an ORDINARY password at a terminal is accepted and told once.

The tools and routes refuse such a password at the door (``password_problem``). The
passphrase path of ``stealthy login add`` / ``edit`` does not call it: a person may keep
``monkey`` or ``Element``. Once stored, the backend masks it as a substring wherever it
appears in an answer, so ONE warning line says so (naming no value).
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp import cli_login
from stealth_chrome_devtools_mcp.embedded import vault_crypto, vault_store
from test_cli_login import PASSWORD, URL, FakeStdin, Terminal, decrypted, init
from vault_helpers import PASSPHRASE, make_vault, password_entry, reset

WARNING = "will be masked wherever it appears in tool answers"


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    reset()

    def no_backend(*_a, **_k):
        raise cli_login._NoBackendError("no backend")

    monkeypatch.setattr(cli_login, "_request", no_backend)
    yield
    reset()


@pytest.fixture
def term(monkeypatch, capsys):
    return Terminal(monkeypatch, capsys)


def _add(term, password, **extra):
    return term.run(
        "add", "work", "--site", "example.com", "--login-url", URL, "--user", "a@b.co",
        hidden=[PASSPHRASE, password, password], **extra,
    )  # fmt: skip


@pytest.mark.parametrize("password", ["monkey", "JSON", "https"])
def test_add_keeps_an_ordinary_password_and_says_it_will_be_masked(term, password):
    init(term)

    assert _add(term, password) == 0

    assert decrypted()["work"]["password"] == password
    assert (term.out + term.err).count(WARNING) == 1
    warned = [line for line in (term.out + term.err).splitlines() if WARNING in line]
    assert password not in warned[0]  # it names no value


def test_add_through_password_stdin_says_it_too(term):
    init(term)
    code = term.run(
        "add", "work", "--site", "example.com", "--login-url", URL, "--user", "a@b.co",
        "--password-stdin", hidden=[PASSPHRASE], stdin=FakeStdin("monkey\n", tty=False),
    )  # fmt: skip

    assert code == 0
    assert (term.out + term.err).count(WARNING) == 1


def test_edit_to_an_ordinary_password_says_it_too(term):
    make_vault({"work": password_entry()})

    code = term.run(
        "edit", "work", "--password", hidden=[PASSPHRASE, "monkey", "monkey"]
    )

    assert code == 0
    assert decrypted()["work"]["password"] == "monkey"
    assert (term.out + term.err).count(WARNING) == 1
    assert "monkey" not in term.out + term.err


def test_a_strong_password_gets_no_warning(term):
    init(term)

    assert _add(term, PASSWORD) == 0

    assert WARNING not in term.out + term.err


def test_an_edit_that_keeps_the_password_gets_no_warning(term):
    make_vault({"work": password_entry(password="monkey")})

    assert (
        term.run("edit", "work", "--site", "renamed.example", hidden=[PASSPHRASE]) == 0
    )

    assert WARNING not in term.out + term.err
