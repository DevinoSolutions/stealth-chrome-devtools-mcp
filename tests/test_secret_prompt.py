"""The CLI's one hidden prompt: ``*`` per character, never the characters (T-22231)."""

from __future__ import annotations

import sys
import types

import pytest

from stealth_chrome_devtools_mcp import cli_login, secret_prompt


def typed(*keys):
    """A ``next_key`` that yields *keys* one by one, then end of input."""
    it = iter("".join(keys))
    return lambda: next(it, "")


def run(*keys, prompt="pw: "):
    """``(secret, exact bytes echoed)``."""
    out: list[str] = []
    secret = secret_prompt.collect(prompt, typed(*keys), out.append)
    return secret, "".join(out)


def test_each_character_is_one_star_and_enter_ends():
    assert run("abc", "\r") == ("abc", "pw: ***\n")
    assert run("abc", "\n") == ("abc", "pw: ***\n")


def test_the_real_characters_are_never_written():
    _secret, echoed = run("Tr0ub4dor&3", "\r")
    assert not any(ch.isalnum() for ch in echoed.removeprefix("pw: "))
    assert echoed == "pw: " + "*" * 11 + "\n"


def test_backspace_takes_back_one_star_and_one_character():
    assert run("abc", "\b", "d", "\r") == ("abd", "pw: ***\b \b*\n")
    assert run("ab", "\x7f", "\r") == ("a", "pw: **\b \b\n")


def test_backspace_with_nothing_typed_does_nothing():
    assert run("\b", "\x7f", "x", "\r") == ("x", "pw: *\n")


def test_pasted_text_is_one_star_per_character():
    pasted = "p@ss w0rd-ünï"
    secret, echoed = run(pasted, "\r")
    assert secret == pasted
    assert echoed == "pw: " + "*" * len(pasted) + "\n"


@pytest.mark.parametrize("prefix", ["\x00", "\xe0"])
@pytest.mark.parametrize("code", ["H", "P", "K", "M", "S"])  # up down left right delete
def test_a_two_part_key_is_dropped_whole(prefix, code):
    assert run("ab", prefix, code, "c", "\r") == ("abc", "pw: ***\n")


def test_other_control_characters_are_not_part_of_the_secret():
    assert run("a", "\t", "\x1b", "\x01", "b", "\r") == ("ab", "pw: **\n")


def test_ctrl_c_is_a_keyboard_interrupt_and_leaves_the_line():
    out: list[str] = []
    with pytest.raises(KeyboardInterrupt):
        secret_prompt.collect("pw: ", typed("ab", "\x03"), out.append)
    assert "".join(out) == "pw: **\n"


@pytest.mark.parametrize("key", ["\x04", ""])
def test_ctrl_d_and_end_of_input_are_eof(key):
    with pytest.raises(EOFError):
        secret_prompt.collect("pw: ", typed("ab", key), lambda _t: None)


def test_an_empty_secret_is_empty():
    assert run("\r") == ("", "pw: \n")


# ------------------------------------------------------------------ the terminal paths


class Tty:
    def __init__(self, text="", *, tty=True):
        self._chars = iter(text)
        self._tty = tty

    def isatty(self):
        return self._tty

    def fileno(self):
        return 7

    def read(self, _n):
        return next(self._chars, "")


def test_without_a_terminal_it_is_getpass_exactly(monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "stdin", Tty(tty=False))
    monkeypatch.setattr(
        secret_prompt.getpass,
        "getpass",
        lambda prompt: seen.append(prompt) or "from-a-pipe",
    )
    assert secret_prompt.read_secret("pw: ") == "from-a-pipe"
    assert seen == ["pw: "]


def test_on_windows_the_keys_come_from_getwch_and_go_to_stderr(monkeypatch, capsys):
    keys = iter("ab\x00Hc\b\r")
    fake = types.SimpleNamespace(getwch=lambda: next(keys))
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdin", Tty())
    assert secret_prompt.read_secret("pw: ") == "ab"
    captured = capsys.readouterr()
    assert captured.err == "pw: ***\b \b\n"
    assert captured.out == ""


class FakeTermios:
    TCSADRAIN = 1

    def __init__(self):
        self.calls = []

    def tcgetattr(self, fd):
        self.calls.append(("get", fd))
        return ["saved"]

    def tcsetattr(self, fd, when, attrs):
        self.calls.append(("set", fd, when, attrs))


def posix(monkeypatch, text):
    termios = FakeTermios()
    tty = types.SimpleNamespace(setraw=lambda fd: termios.calls.append(("raw", fd)))
    monkeypatch.setitem(sys.modules, "termios", termios)
    monkeypatch.setitem(sys.modules, "tty", tty)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "stdin", Tty(text))
    monkeypatch.setattr(secret_prompt, "_pending", lambda _fd: False)
    return termios


def test_on_posix_the_terminal_is_raw_while_typing_and_restored_after(
    monkeypatch, capsys
):
    termios = posix(monkeypatch, "abc\x7f\r")
    assert secret_prompt.read_secret("pw: ") == "ab"
    assert termios.calls == [
        ("get", 7),
        ("raw", 7),
        ("set", 7, 1, ["saved"]),
    ]
    assert capsys.readouterr().err == "pw: ***\b \b\r\n"


def test_on_posix_ctrl_c_restores_the_terminal_and_interrupts(monkeypatch):
    termios = posix(monkeypatch, "ab\x03")
    with pytest.raises(KeyboardInterrupt):
        secret_prompt.read_secret("pw: ")
    assert termios.calls[-1] == ("set", 7, 1, ["saved"])


def test_on_posix_an_arrow_key_is_dropped_whole(monkeypatch):
    posix(monkeypatch, "a\x1b[Ab\r")
    pending = iter([True, True, False])  # "[" and "A" follow the escape
    monkeypatch.setattr(secret_prompt, "_pending", lambda _fd: next(pending, False))
    assert secret_prompt.read_secret("pw: ") == "ab"


# ------------------------------------------------------------------ the one caller


def test_the_clis_hidden_prompt_is_this_prompt(monkeypatch):
    monkeypatch.setattr(secret_prompt, "read_secret", lambda prompt: f"<{prompt}>")
    assert cli_login._hidden("x: ") == "<x: >"


def test_no_other_code_reads_a_secret_with_getpass():
    import pathlib

    src = pathlib.Path(secret_prompt.__file__).parent
    users = [
        str(p.relative_to(src))
        for p in src.rglob("*.py")
        if "getpass.getpass" in p.read_text(encoding="utf-8")
    ]
    assert users == ["secret_prompt.py"]
