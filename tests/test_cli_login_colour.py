"""The vault CLI's colour, end to end (T-22231): what each verb prints on a pipe, on a
terminal, and under ``NO_COLOR``. The decision itself is ``cli_style``'s, tested in
``test_cli_style.py``; this file pins that every verb goes through it.
"""

from __future__ import annotations

import re
import sys

import pytest

from stealth_chrome_devtools_mcp import cli_login, cli_style
from stealth_chrome_devtools_mcp.embedded import (
    vault_crypto,
    vault_mode,
    vault_store,
)
from test_cli_login import PASSWORD, FakeStdin, Terminal, add_work, init
from vault_helpers import PASSPHRASE, reset

ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    reset()

    def no_backend(*_a, **_k):
        raise cli_login._NoBackendError("no backend is serving this shell")

    monkeypatch.setattr(cli_login, "_request", no_backend)
    yield
    reset()


@pytest.fixture
def term(monkeypatch, capsys):
    return Terminal(monkeypatch, capsys)


def go_to_a_terminal(monkeypatch):
    """Both output streams become terminals that take escape codes. Called from the
    test body: capture swaps the streams again between fixture setup and the call."""
    monkeypatch.setattr(cli_style, "_terminal_ready", lambda _stream: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)


def every_verb(term) -> list[tuple[str, str]]:
    """``(stdout, stderr)`` of a run that touches each kind of line: a result, a
    status block, a list, a refusal."""
    init(term)
    runs = []
    for argv in (("status",), ("status", "--verbose"), ("list",), ("remove", "nobody")):
        term.run(*argv, hidden=[PASSPHRASE])
        runs.append((term.out, term.err))
    assert add_work(term) == 0
    runs.append((term.out, term.err))
    term.run("list", hidden=[PASSPHRASE])
    runs.append((term.out, term.err))
    return runs


def test_piped_output_carries_no_escape_code(term):
    for out, err in every_verb(term):
        assert "\x1b" not in out + err


def test_no_color_keeps_a_terminal_plain(term, monkeypatch):
    go_to_a_terminal(monkeypatch)
    monkeypatch.setenv("NO_COLOR", "1")
    for out, err in every_verb(term):
        assert "\x1b" not in out + err


def test_a_dumb_terminal_stays_plain(term, monkeypatch):
    go_to_a_terminal(monkeypatch)
    monkeypatch.setenv("TERM", "dumb")
    for out, err in every_verb(term):
        assert "\x1b" not in out + err


def test_colour_only_adds_escape_codes_to_what_a_pipe_prints(term, monkeypatch, capsys):
    """Strip the codes from a terminal's output and the bytes a pipe gets remain."""
    init(term)
    assert add_work(term) == 0
    plain = {}
    for argv in (("status",), ("status", "--verbose"), ("list",), ("remove", "no")):
        term.run(*argv, hidden=[PASSPHRASE])
        plain[argv] = (term.out, term.err)
    monkeypatch.setattr(cli_style, "_terminal_ready", lambda _stream: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    coloured = 0
    for argv, (out, err) in plain.items():
        term.run(*argv, hidden=[PASSPHRASE])
        assert ESCAPE.sub("", term.out) == out
        assert ESCAPE.sub("", term.err) == err
        coloured += "\x1b" in term.out + term.err
    assert coloured == len(plain)  # every one of them has some colour


def test_add_is_green_with_a_bold_label_and_a_dim_site(term, monkeypatch):
    go_to_a_terminal(monkeypatch)
    init(term)
    assert add_work(term) == 0
    assert term.out == (
        "\x1b[32madded\x1b[0m \x1b[1mwork\x1b[0m \x1b[2m(example.com)\x1b[0m\n"
        "\x1b[2m  it may be typed on https://accounts.example.com/ only; its sign-in "
        "page is on https://accounts.example.com/\x1b[0m\n"
    )


def test_an_error_is_one_red_line_and_one_line_of_what_to_do(term, monkeypatch):
    go_to_a_terminal(monkeypatch)
    init(term)
    code = term.run("add", "w", "--site", "s.example", stdin=FakeStdin(tty=False))
    assert code == 2
    assert term.err == (
        "\x1b[31merror:\x1b[0m missing --user, --password-stdin\n"
        "  there is no terminal to ask at: pass each on the command line\n"
    )


def test_an_error_without_a_hint_is_one_line(term):
    init(term)
    assert term.run("remove", "nobody", hidden=[PASSPHRASE]) == 1
    assert len(term.err.splitlines()) == 1
    assert term.err.startswith("error: ")


def test_status_on_a_terminal_marks_vault_mode_and_dims_the_pointer(term, monkeypatch):
    go_to_a_terminal(monkeypatch)
    init(term)
    term.run("status")
    assert "vault mode: \x1b[33mON\x1b[0m \x1b[2m(some tools restricted; " in term.out
    assert "--verbose lists them)\x1b[0m\n" in term.out
    assert not any(line in term.out for line in vault_mode.describe())


def test_the_password_is_never_painted_or_printed(term, monkeypatch):
    go_to_a_terminal(monkeypatch)
    for out, err in every_verb(term):
        assert PASSWORD not in out + err


def test_a_backend_line_is_green_unlocked_yellow_unwell_and_plain_locked(
    monkeypatch,
):
    from stealth_chrome_devtools_mcp import cli_login_fleet

    monkeypatch.setattr(cli_style, "enabled", lambda _stream: True)
    report = cli_login_fleet.Report
    up = report("2.1.71", 5, "unlocked", "1 login", True)
    assert up.line() == "  2.1.71 port 5: \x1b[32munlocked\x1b[0m (1 login)"
    timed = report("2.1.71", 5, "unlocked, 90s left", "", True)
    assert timed.line() == "  2.1.71 port 5: \x1b[32munlocked, 90s left\x1b[0m"
    bad = report("2.1.50", 6, "refused", "too old", False)
    assert bad.line() == "  2.1.50 port 6: \x1b[33mrefused\x1b[0m (too old)"
    gone = report("2.1.60", 7, "unreachable", "", False)
    assert gone.line() == "  2.1.60 port 7: \x1b[33munreachable\x1b[0m"
    assert report("2.1.71", 8, "locked", "", True).line() == "  2.1.71 port 8: locked"
    for one in (up, timed, bad, gone):
        assert "\x1b" not in one.text()  # the plain form is what a pipe gets
