"""The CLI's one hidden prompt: ``*`` per character, never the characters (T-22231)."""

from __future__ import annotations

import contextlib
import getpass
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


def test_without_a_terminal_it_refuses_and_reads_nothing(monkeypatch, capsys):
    """The standard library's hidden prompt reads the console, not the pipe, so with no
    terminal it blocked forever. The prompt now refuses, before anything is read."""
    monkeypatch.setattr(sys, "stdin", Tty(tty=False))
    monkeypatch.setattr(
        getpass,
        "getpass",
        lambda *_a, **_k: pytest.fail("a hidden prompt was opened with no terminal"),
    )
    with pytest.raises(secret_prompt.NoTerminalError):
        secret_prompt.read_secret("pw: ")
    assert capsys.readouterr() == ("", "")  # not even the prompt was written


def test_the_clis_passphrase_prompt_without_a_terminal_names_what_a_person_does(
    monkeypatch,
):
    """`stealthy login add` with a pipe for stdin used to wait for ever on a console
    no pipe can answer. The prompt now ends the command, and says who types what."""
    monkeypatch.setattr(sys, "stdin", Tty(tty=False))
    with pytest.raises(cli_login._RefusedError) as raised:
        cli_login._passphrase("vault passphrase: ")
    assert raised.value.code == 2
    assert "stealthy login unlock" in str(raised.value)
    assert "no terminal" in str(raised.value)


def test_the_clis_password_prompt_without_a_terminal_names_the_stdin_flag(monkeypatch):
    monkeypatch.setattr(sys, "stdin", Tty(tty=False))
    with pytest.raises(cli_login._RefusedError) as raised:
        cli_login._hidden("password for shop: ")
    assert raised.value.code == 2
    assert raised.value.hint == "give it on stdin: --password-stdin"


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


def test_no_code_reads_a_secret_with_getpass():
    """``getpass`` blocks on a console no pipe can answer (the hang this refusal ends),
    so nothing may open one: every secret goes through ``read_secret``."""
    import pathlib

    src = pathlib.Path(secret_prompt.__file__).parent
    users = [
        str(p.relative_to(src))
        for p in src.rglob("*.py")
        if "import getpass" in p.read_text(encoding="utf-8")
    ]
    assert users == []


# ------------------------------------------------- a Windows console (T-22231, N5)


def _press(char="", *, virtual=0, repeat=1):
    """The two records one key press leaves in a console's input queue."""
    return [(True, repeat, virtual, char), (False, 1, virtual, char)]


def _typed(text):
    return [record for char in text for record in _press(char)]


ENTER = _press("\r", virtual=0x0D)
LEFT = _press("", virtual=0x25)  # an arrow: a key, and no character
SHIFT = _press("", virtual=0x10)


class Console:
    """What a Windows console shows ``read_secret``: records one at a time, and the
    mode switches around the read."""

    def __init__(self, records):
        self.records, self.events = list(records), []

    def read(self, _handle):
        return self.records.pop(0) if self.records else None


@pytest.fixture
def console(monkeypatch):
    """``read_secret`` at a console (the seams are the handle, the mode and the
    records), with the C runtime's reads ALSO faked from the same keystrokes, so a read
    that still goes through them (``msvcrt``) is seen, not hidden."""

    def make(records, *, crt=""):
        fake = Console(records)
        keys = list(crt)
        crt_fake = types.SimpleNamespace(
            getwch=lambda: keys.pop(0) if keys else "",
            kbhit=lambda: bool(keys),
        )
        monkeypatch.setitem(sys.modules, "msvcrt", crt_fake)
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(sys, "stdin", Tty())
        monkeypatch.setattr(secret_prompt, "_console_handle", lambda: 5, raising=False)
        monkeypatch.setattr(secret_prompt, "_read_record", fake.read, raising=False)

        @contextlib.contextmanager
        def raw(handle):
            fake.events.append(("raw", handle))
            try:
                yield True
            finally:
                fake.events.append(("restored", handle))

        monkeypatch.setattr(secret_prompt, "_raw_console", raw, raising=False)
        return fake

    return make


def test_an_a_grave_followed_by_a_key_already_waiting_is_kept_with_that_key(
    console, capsys
):
    """N5: ``"pàss1"`` typed fast, or pasted. The C runtime reads the a grave (the byte of
    an arrow key's prefix), sees a key waiting, and eats it with the letter: ``"ps1"``."""
    fake = console(_typed("pàss1") + ENTER, crt="pàss1\r")
    assert secret_prompt.read_secret("pw: ") == "pàss1"
    assert capsys.readouterr().err == "pw: *****\n"
    assert fake.events == [("raw", 5), ("restored", 5)]


def test_an_arrow_key_and_a_modifier_are_dropped_wherever_they_come(console):
    records = SHIFT + _typed("a") + LEFT + _typed("b") + LEFT + SHIFT + ENTER
    console(records, crt="a\x00Kb\r")
    assert secret_prompt.read_secret("pw: ") == "ab"


def test_a_pasted_password_with_accents_is_every_character_and_one_star_each(
    console, capsys
):
    pasted = "Pàssé-wörd_ñ0123456789"[:20]
    assert len(pasted) == 20
    console(_typed(pasted) + ENTER, crt=pasted + "\r")
    assert secret_prompt.read_secret("pw: ") == pasted
    assert capsys.readouterr().err == "pw: " + "*" * 20 + "\n"


def test_backspace_enter_and_a_held_key_are_read_as_keys(console):
    console(
        _typed("ab")
        + _press("\b", virtual=0x08)
        + _press("c", repeat=3)
        + _press("", virtual=0x0D),  # Enter that types no character: still Enter
        crt="",
    )
    assert secret_prompt.read_secret("pw: ") == "accc"


def test_a_character_outside_the_basic_plane_is_one_character_and_one_star(
    console, capsys
):
    high, low = "\ud83d", "\ude00"  # U+1F600 as UTF-16
    console(_typed("a") + _press(high) + _press(low) + ENTER)
    assert secret_prompt.read_secret("pw: ") == "a\U0001f600"
    assert capsys.readouterr().err == "pw: **\n"


def test_ctrl_c_is_a_key_here_and_the_console_is_given_back(console):
    fake = console(_typed("ab") + _press("\x03", virtual=0x43))
    with pytest.raises(KeyboardInterrupt):
        secret_prompt.read_secret("pw: ")
    assert fake.events == [("raw", 5), ("restored", 5)]


def test_records_that_are_not_keys_and_a_lost_console_are_handled(console):
    not_a_key = [(False, 0, 0, "")]
    console(not_a_key + _typed("a") + not_a_key)  # then the console is gone
    with pytest.raises(EOFError):
        secret_prompt.read_secret("pw: ")


def test_stdin_that_is_not_a_console_still_reads_through_the_c_runtime(monkeypatch):
    keys = list("ab\x00Hc\r")
    fake = types.SimpleNamespace(getwch=lambda: keys.pop(0), kbhit=lambda: bool(keys))
    monkeypatch.setitem(sys.modules, "msvcrt", fake)  # no get_osfhandle: not a console
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdin", Tty())
    assert secret_prompt.read_secret("pw: ") == "abc"


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="the Win32 layout exists on Windows only: elsewhere wintypes.DWORD is 8 bytes"
    " and WCHAR 4, and the records are only ever read from a Windows console",
)
def test_the_console_records_have_the_layout_the_win32_calls_write():
    import ctypes

    key, record = secret_prompt._record_types()
    assert ctypes.sizeof(key) == 16 and ctypes.sizeof(record) == 20
    offsets = {name: getattr(key, name).offset for name, *_ in key._fields_}
    assert offsets == {
        "down": 0,
        "repeat": 4,
        "virtual_key": 6,
        "scan": 8,
        "char": 10,
        "state": 12,
    }
    assert record.event.offset == 4


def test_an_alt_numpad_character_arrives_on_the_alt_release_and_is_kept(console):
    """2.8: Alt+0233 types e-acute as ONE record, the key-UP of Alt (VK_MENU) with the
    character on it. A rule that drops every release lost it."""
    alt_numpad = [(True, 1, 0x12, ""), (False, 1, 0x12, "\u00e9")]
    console(_typed("a") + alt_numpad + _typed("b") + ENTER)
    assert secret_prompt.read_secret("pw: ") == "a\u00e9b"


def test_an_ordinary_alt_release_adds_nothing(console):
    alt = [(True, 1, 0x12, ""), (False, 1, 0x12, "")]
    nul = [(False, 1, 0x12, "\x00")]
    released_other = [(False, 1, 0x41, "z")]  # any other release is still no key
    console(_typed("a") + alt + nul + released_other + _typed("b") + ENTER)
    assert secret_prompt.read_secret("pw: ") == "ab"


def test_the_console_mode_has_virtual_terminal_input_cleared_and_is_restored(
    monkeypatch,
):
    """2.8: with ENABLE_VIRTUAL_TERMINAL_INPUT (0x200) already on, an arrow arrives as
    ``ESC [ A`` and ``[A`` was in the secret. The mode set while typing has it off too,
    and the mode the console had is the one given back."""
    import ctypes

    original = 0x0007 | 0x0200 | 0x0080 | 0x0040  # line/echo/ctrl-c, VT input, others
    modes = [original]

    def get_mode(_handle, mode):
        mode._obj.value = modes[-1]
        return 1

    def set_mode(_handle, mode):
        modes.append(mode)
        return 1

    kernel32 = types.SimpleNamespace(GetConsoleMode=get_mode, SetConsoleMode=set_mode)
    monkeypatch.setattr(
        ctypes, "windll", types.SimpleNamespace(kernel32=kernel32), raising=False
    )
    with secret_prompt._raw_console(5):
        raw = modes[-1]
        assert raw == 0x0080 | 0x0040  # nothing but the bits that were not ours
        assert not raw & 0x0200 and not raw & 0x0007
    assert modes[-1] == original


def _fake_kernel32(monkeypatch, *, set_mode_ok):
    """A kernel32 whose ``SetConsoleMode`` succeeds or fails; the modes it was given."""
    import ctypes

    modes = [0x0007 | 0x0200 | 0x0080]

    def get_mode(_handle, mode):
        mode._obj.value = modes[0]
        return 1

    def set_mode(_handle, mode):
        modes.append(mode)
        return 1 if set_mode_ok else 0

    kernel32 = types.SimpleNamespace(GetConsoleMode=get_mode, SetConsoleMode=set_mode)
    monkeypatch.setattr(
        ctypes, "windll", types.SimpleNamespace(kernel32=kernel32), raising=False
    )
    return modes


def test_a_console_that_will_not_go_raw_says_so_and_changes_nothing(monkeypatch):
    """N6: ``SetConsoleMode`` is checked. It was not, so a refusal left virtual-terminal
    input on and an arrow key became ``[A`` in the secret."""
    modes = _fake_kernel32(monkeypatch, set_mode_ok=False)
    with secret_prompt._raw_console(5) as raw:
        assert raw is False
    assert modes == [
        0x0007 | 0x0200 | 0x0080,
        0x0080,
    ]  # asked once, nothing to give back


def test_a_console_that_will_not_go_raw_is_not_read_as_records(monkeypatch):
    """N6: the secret is read through the C runtime, as from a pipe, and never from the
    console's records, whose arrow keys would be characters while virtual-terminal
    input is on."""
    _fake_kernel32(monkeypatch, set_mode_ok=False)
    keys = list("ab\x00Hc\r")
    crt = types.SimpleNamespace(getwch=lambda: keys.pop(0), kbhit=lambda: bool(keys))
    monkeypatch.setitem(sys.modules, "msvcrt", crt)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdin", Tty())
    monkeypatch.setattr(secret_prompt, "_console_handle", lambda: 5, raising=False)

    def not_read(_handle):
        raise AssertionError("the console's records were read, and it is not raw")

    monkeypatch.setattr(secret_prompt, "_read_record", not_read, raising=False)
    assert secret_prompt.read_secret("pw: ") == "abc"


def test_a_console_that_goes_raw_gives_the_mode_back(monkeypatch):
    modes = _fake_kernel32(monkeypatch, set_mode_ok=True)
    with secret_prompt._raw_console(5) as raw:
        assert raw is True
    assert modes == [0x0007 | 0x0200 | 0x0080, 0x0080, 0x0007 | 0x0200 | 0x0080]
