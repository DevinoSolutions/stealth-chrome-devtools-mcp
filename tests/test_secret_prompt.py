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


def keyed(keys, waiting):
    """``collect`` with a fake console: *keys* typed, and ``waiting(n)`` says whether
    another key is already waiting after *n* were read (``msvcrt.kbhit``)."""
    it, read = iter(keys), []

    def next_key():
        read.append(next(it, ""))
        return read[-1]

    return secret_prompt.collect(
        "pw: ", next_key, lambda _text: None, lambda: waiting(len(read))
    )


def test_a_typed_a_grave_is_kept_it_is_the_same_byte_as_an_arrow_prefix():
    """M6: the byte is the letter "a grave" AND the prefix of every arrow key; with
    nothing waiting behind it, it and the key after it are part of the secret."""
    assert keyed(["a", "\xe0", "b", "\r"], waiting=lambda n: False) == "a\xe0b"
    assert keyed(["\xe0", "\r"], waiting=lambda n: False) == "\xe0"


def test_an_arrow_key_with_its_code_waiting_is_still_dropped_whole():
    assert keyed(["a", "\xe0", "H", "b", "\r"], waiting=lambda n: n == 2) == "ab"
    assert keyed(["a", "\x00", ";", "b", "\r"], waiting=lambda n: n == 2) == "ab"


def test_a_lone_nul_prefix_is_never_part_of_the_secret():
    assert keyed(["a", "\x00", "b", "\r"], waiting=lambda n: False) == "ab"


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
    """A terminal as ``sys.stdin`` shows it. ``read`` is never right: a buffered read
    takes bytes the descriptor's ``select`` would then not see."""

    encoding = "utf-8"

    def __init__(self, *, tty=True):
        self._tty = tty

    def isatty(self):
        return self._tty

    def fileno(self):
        return 7

    def read(self, _n):
        raise AssertionError("a secret is read from the descriptor, not sys.stdin")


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
    keys = list("ab\x00Hc\b\r")
    fake = types.SimpleNamespace(getwch=lambda: keys.pop(0), kbhit=lambda: bool(keys))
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


def posix(monkeypatch, data: bytes):
    """A raw descriptor holding *data*: ``_read_byte`` takes ONE byte, and ``_pending``
    (``select`` on that descriptor) is true while any is left, as the real ones are."""
    termios = FakeTermios()
    left = bytearray(data)
    tty = types.SimpleNamespace(setraw=lambda fd: termios.calls.append(("raw", fd)))

    def read_byte(_fd):
        taken = bytes(left[:1])
        del left[:1]
        return taken

    monkeypatch.setitem(sys.modules, "termios", termios)
    monkeypatch.setitem(sys.modules, "tty", tty)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "stdin", Tty())
    monkeypatch.setattr(secret_prompt, "_read_byte", read_byte)
    monkeypatch.setattr(secret_prompt, "_pending", lambda _fd: bool(left))
    return termios


def test_on_posix_the_terminal_is_raw_while_typing_and_restored_after(
    monkeypatch, capsys
):
    termios = posix(monkeypatch, b"abc\x7f\r")
    assert secret_prompt.read_secret("pw: ") == "ab"
    assert termios.calls == [
        ("get", 7),
        ("raw", 7),
        ("set", 7, 1, ["saved"]),
    ]
    assert capsys.readouterr().err == "pw: ***\b \b\r\n"


def test_on_posix_ctrl_c_restores_the_terminal_and_interrupts(monkeypatch):
    termios = posix(monkeypatch, b"ab\x03")
    with pytest.raises(KeyboardInterrupt):
        secret_prompt.read_secret("pw: ")
    assert termios.calls[-1] == ("set", 7, 1, ["saved"])


def test_on_posix_an_arrow_key_that_arrives_with_its_neighbours_is_dropped_whole(
    monkeypatch, capsys
):
    """The three bytes of an arrow key come in ONE chunk with the keys around it. The
    reader must not take them through a buffer: ``[A`` would be part of the secret."""
    posix(monkeypatch, b"ab\x1b[Ac\r")
    assert secret_prompt.read_secret("pw: ") == "abc"
    assert capsys.readouterr().err == "pw: ***\r\n"


@pytest.mark.parametrize("sequence", [b"\x1b[A", b"\x1b[1;5C", b"\x1bOP", b"\x1b[3~"])
def test_on_posix_every_escape_sequence_is_dropped_whole(monkeypatch, sequence):
    posix(monkeypatch, b"a" + sequence + b"b\r")
    assert secret_prompt.read_secret("pw: ") == "ab"


def test_on_posix_multibyte_characters_are_one_character_and_one_star(
    monkeypatch, capsys
):
    posix(monkeypatch, "pä€ss".encode() + b"\r")
    assert secret_prompt.read_secret("pw: ") == "pä€ss"
    assert capsys.readouterr().err == "pw: *****\r\n"


def test_on_posix_end_of_input_is_eof_and_restores_the_terminal(monkeypatch):
    termios = posix(monkeypatch, b"ab")
    with pytest.raises(EOFError):
        secret_prompt.read_secret("pw: ")
    assert termios.calls[-1] == ("set", 7, 1, ["saved"])


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")
@pytest.mark.parametrize(
    ("typed", "secret", "echo"),
    [
        (b"ab\x1b[Ac\r", "abc", "pw: ***\r\n"),  # an arrow key in the same chunk
        (b"abc\x7fd\r", "abd", "pw: ***\b \b*\r\n"),
        ("néo\r".encode(), "néo", "pw: ***\r\n"),
    ],
)
def test_on_a_real_pseudo_terminal_the_whole_chunk_is_read_correctly(
    monkeypatch, capsys, typed, secret, echo
):
    """The real descriptor, the real ``select`` and a buffered ``sys.stdin``: bytes the
    terminal delivers in one chunk, as a paste or an arrow key does."""
    import os
    import pty
    import termios
    import threading
    import time

    master, slave = pty.openpty()
    stdin = os.fdopen(slave, "r", encoding="utf-8", closefd=False)

    def type_once_raw():
        for _ in range(500):  # the terminal is raw once ICANON is off
            if not termios.tcgetattr(slave)[3] & termios.ICANON:
                break
            time.sleep(0.01)
        os.write(master, typed)

    monkeypatch.setattr(sys, "stdin", stdin)
    typist = threading.Thread(target=type_once_raw)
    try:
        typist.start()
        assert secret_prompt.read_secret("pw: ") == secret
        typist.join()
        assert capsys.readouterr().err == echo
        assert termios.tcgetattr(slave)[3] & termios.ICANON  # restored
    finally:
        stdin.detach()
        os.close(master)
        os.close(slave)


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
