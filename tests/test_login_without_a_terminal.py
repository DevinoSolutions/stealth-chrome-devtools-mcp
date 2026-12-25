"""``stealthy login add | edit | list`` with NO terminal, through the unlocked backend.

The owner's rule: an agent must be able to help set the vault up. The password is still
never returned to an agent or written to a log; what is dropped is the rule that only a
person at a terminal can put one in. The passphrase is unchanged: a person types it, once
(``stealthy login unlock``), and the backend then holds the vault open.

What these nodes pin is the COMMAND, not a function: a real ``stealthy`` process with a
pipe for stdin (no terminal), against a real backend process, both under an isolated
home. The first version of this file was written against the defect: with no terminal
``add`` fell to ``getpass`` which, on Windows, reads the CONSOLE and not the pipe, so the
process blocked forever with no output. Every run therefore has a hard timeout, so a
hang is a FAILURE of the node and never a stuck suite.

Isolation: ``release_gate_harness._isolated_env`` moves ``Path.home()`` (and with it
``~/.stealth-mcp``, the vault, the token and the registry) into ``tmp_path``. Nothing here
opens the real vault; the credentials are made up.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vault_helpers import PASSPHRASE, password_entry
from vault_world import World

#: What a REFUSAL may take: it must not wait for anything.
REFUSAL_TIMEOUT_S = 30

PASSWORD = "Zq7-fake-Pa55w0rd-marker"
NEW_PASSWORD = "Rt9-other-fake-Pa55-marker"
USER = "shopper@example.com"
UNLOCK_SENTENCE = "stealthy login unlock"


def _stamp(path: Path) -> tuple[int, int] | None:
    """Size and mtime only: the real vault is never opened, not even to compare."""
    try:
        seen = path.stat()
    except OSError:
        return None
    return seen.st_size, seen.st_mtime_ns


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    real_state = Path.home() / ".stealth-mcp"
    real_vault = real_state / "vault.json"
    before = _stamp(real_vault)
    made = World(tmp_path_factory.mktemp("noterm"))
    made.make_vault({"work": password_entry()})
    made.start_backend()
    try:
        yield made
    finally:
        made.stop_backend()
    assert before == _stamp(real_vault)  # the real vault was never touched


@pytest.fixture
def unlocked(world):
    """A fresh vault, held unlocked by the backend (as `stealthy login unlock` leaves it)."""
    world.lock()
    world.make_vault({"work": password_entry()})
    world.unlock()
    return world


@pytest.fixture
def locked(world):
    world.lock()
    world.make_vault({"work": password_entry()})
    return world


def _hidden_nothing(*streams: str) -> None:
    for text in streams:
        assert PASSWORD not in text
        assert NEW_PASSWORD not in text
        assert USER not in text


# ---------------------------------------------------------------------------- add


def test_add_with_the_password_on_stdin_ends_without_a_terminal(unlocked):
    code, out, err, _took = unlocked.cli(
        "add", "shop.example", "--user", USER, "--password-stdin", stdin=PASSWORD + "\n"
    )
    assert code == 0, (out, err)
    assert "added" in out and "shop" in out
    stored = unlocked.entries()["shop"]
    assert stored["password"] == PASSWORD
    assert stored["username"] == USER
    assert stored["site"] == "shop.example"
    assert unlocked.entries()["work"] == password_entry()  # nothing else moved
    _hidden_nothing(out, err)


def test_add_with_a_sign_in_page_needs_no_question_either(unlocked):
    page = "https://accounts.shop.example/signin"
    code, out, err, _took = unlocked.cli(
        "add",
        "shop.example",
        "--login-url",
        page,
        "--user",
        USER,
        "--password-stdin",
        stdin=PASSWORD + "\n",
    )
    assert code == 0, (out, err)
    assert unlocked.entries()["shop"]["login_url"] == page


def test_add_into_a_taken_label_is_refused_at_once_without_asking_for_another(
    unlocked,
):
    code, out, err, took = unlocked.cli(
        "add",
        "work",
        "--site",
        "example.com",
        "--user",
        USER,
        "--password-stdin",
        stdin=PASSWORD + "\n",
    )
    assert code != 0
    assert "already exists" in err
    assert took < REFUSAL_TIMEOUT_S
    assert unlocked.entries()["work"] == password_entry()
    _hidden_nothing(out, err)


def test_add_when_the_vault_is_locked_is_refused_at_once_naming_what_a_person_does(
    locked,
):
    code, out, err, took = locked.cli(
        "add", "shop.example", "--user", USER, "--password-stdin", stdin=PASSWORD + "\n"
    )
    assert code != 0
    assert UNLOCK_SENTENCE in err
    assert took < REFUSAL_TIMEOUT_S
    assert "shop" not in locked.entries()
    _hidden_nothing(out, err)


def test_add_without_the_user_names_the_flag_instead_of_waiting(unlocked):
    code, out, err, took = unlocked.cli(
        "add", "shop.example", "--password-stdin", stdin=PASSWORD + "\n"
    )
    assert code != 0
    assert "--user" in err
    assert took < REFUSAL_TIMEOUT_S
    _hidden_nothing(out, err)


def test_add_without_a_password_source_names_the_flag_instead_of_waiting(unlocked):
    code, out, err, took = unlocked.cli("add", "shop.example", "--user", USER)
    assert code != 0
    assert "--password-stdin" in err
    assert took < REFUSAL_TIMEOUT_S
    assert "shop" not in unlocked.entries()


def test_a_bare_add_names_what_it_needs_instead_of_asking(unlocked):
    code, _out, err, took = unlocked.cli("add")
    assert code != 0
    assert "SITE" in err
    assert took < REFUSAL_TIMEOUT_S


def test_add_asking_for_the_passphrase_without_a_terminal_is_refused_not_hung(
    unlocked,
):
    code, _out, err, took = unlocked.cli(
        "add",
        "shop.example",
        "--user",
        USER,
        "--password-stdin",
        "--ask-passphrase",
        stdin=PASSWORD + "\n",
    )
    assert code != 0
    assert "terminal" in err
    assert took < REFUSAL_TIMEOUT_S


# --------------------------------------------------------------------------- edit


def test_edit_the_password_ends_without_a_terminal(unlocked):
    code, out, err, _took = unlocked.cli(
        "edit", "work", "--password-stdin", stdin=NEW_PASSWORD + "\n"
    )
    assert code == 0, (out, err)
    assert "updated" in out
    stored = unlocked.entries()["work"]
    assert stored["password"] == NEW_PASSWORD
    assert stored["username"] == password_entry()["username"]
    _hidden_nothing(out, err)


def test_edit_clears_a_frozen_login_and_changes_the_username(unlocked):
    unlocked.lock()
    unlocked.make_vault({"work": password_entry(frozen="2026-12-01T00:00:00+00:00")})
    unlocked.unlock()
    code, out, err, _took = unlocked.cli("edit", "work", "--user", USER)
    assert code == 0, (out, err)
    stored = unlocked.entries()["work"]
    assert stored["frozen"] is None
    assert stored["username"] == USER


def test_edit_of_a_login_that_is_not_there_is_refused(unlocked):
    code, _out, err, took = unlocked.cli("edit", "nowhere", "--user", USER)
    assert code != 0
    assert "nowhere" in err
    assert took < REFUSAL_TIMEOUT_S


def test_edit_when_the_vault_is_locked_is_refused_at_once(locked):
    code, out, err, took = locked.cli(
        "edit", "work", "--password-stdin", stdin=NEW_PASSWORD + "\n"
    )
    assert code != 0
    assert UNLOCK_SENTENCE in err
    assert took < REFUSAL_TIMEOUT_S
    assert locked.entries()["work"] == password_entry()
    _hidden_nothing(out, err)


def test_edit_asking_for_a_password_without_a_terminal_names_the_stdin_flag(unlocked):
    code, _out, err, took = unlocked.cli("edit", "work", "--password")
    assert code != 0
    assert "--password-stdin" in err
    assert took < REFUSAL_TIMEOUT_S


def test_an_edit_that_moves_where_the_stored_password_is_typed_needs_the_passphrase(
    unlocked,
):
    """The password is never returned to an agent, and neither may it be SENT somewhere
    the agent chooses: pointing a login at another host is a person's change."""
    code, _out, err, took = unlocked.cli(
        "edit",
        "work",
        "--login-url",
        "https://evil.example/signin",
        "--host",
        "evil.example",
    )
    assert code != 0
    assert took < REFUSAL_TIMEOUT_S
    assert "passphrase" in err
    assert unlocked.entries()["work"] == password_entry()


def test_an_edit_that_moves_the_host_is_a_persons_even_with_a_new_password(unlocked):
    """A new password does not lift the rule (review F3): a host left behind by an edit
    that swapped in a junk password would get the real one when its owner restored it."""
    page = "https://accounts2.example.com/signin"
    code, out, err, _took = unlocked.cli(
        "edit",
        "work",
        "--login-url",
        page,
        "--host",
        "accounts2.example.com",
        "--password-stdin",
        stdin=NEW_PASSWORD + "\n",
    )
    assert code != 0, (out, err)
    assert "--ask-passphrase" in err
    assert unlocked.entries()["work"] == password_entry()


# --------------------------------------------------------------------------- list


def test_list_is_answered_by_the_unlocked_backend_without_a_terminal(unlocked):
    code, out, err, _took = unlocked.cli("list")
    assert code == 0, (out, err)
    assert "work" in out
    assert "example.com" in out
    assert (
        "hosts accounts.example.com" in out
    )  # where it is typed, so a planted one shows
    assert "sign-in page accounts.example.com" in out
    _hidden_nothing(out, err)
    assert password_entry()["password"] not in out + err
    assert password_entry()["username"] not in out + err


def test_list_when_the_vault_is_locked_is_refused_at_once(locked):
    code, _out, err, took = locked.cli("list")
    assert code != 0
    assert UNLOCK_SENTENCE in err
    assert took < REFUSAL_TIMEOUT_S


def test_list_with_usernames_needs_the_passphrase_and_says_so(unlocked):
    code, out, err, took = unlocked.cli("list", "--usernames")
    assert code != 0
    assert "--usernames" in err
    assert took < REFUSAL_TIMEOUT_S
    assert password_entry()["username"] not in out + err


# ------------------------------------------------- the verbs that never ask for one


@pytest.mark.parametrize("verb", ["status", "audit", "why"])
def test_the_read_only_verbs_that_need_no_passphrase_end_without_a_terminal(
    unlocked, verb
):
    args = ["why", "work"] if verb == "why" else [verb]
    code, out, err, _took = unlocked.cli(*args)
    assert code in (0, 1), (out, err)  # `why` of a login never tried may say so
    assert "no terminal" not in err


@pytest.mark.parametrize(
    "argv",
    [
        ("pin", "work"),
        ("remove", "work"),
        ("try", "--watch", "work"),
        ("unlock",),
        ("init",),
        ("bind",),
        ("export", "out.json"),
        ("destroy",),
    ],
)
def test_a_verb_that_is_a_persons_alone_is_refused_at_once_without_a_terminal(
    unlocked, argv
):
    code, _out, err, took = unlocked.cli(*argv)
    assert code != 0
    assert "terminal" in err
    assert took < REFUSAL_TIMEOUT_S


def test_nothing_ever_reads_the_pipe_for_a_passphrase(unlocked):
    """A password line on stdin must never be taken for the passphrase: a refusal that
    came from reading it would leave the vault opened by the wrong secret."""
    code, _out, err, _took = unlocked.cli(
        "add",
        "shop.example",
        "--user",
        USER,
        "--password-stdin",
        "--ask-passphrase",
        stdin=PASSPHRASE + "\n" + PASSWORD + "\n",
    )
    assert code != 0
    assert "shop" not in unlocked.entries()
    assert json.dumps(unlocked.entries()).count(PASSPHRASE) == 0
