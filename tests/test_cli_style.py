"""``cli_style``: the ONE place the vault CLI decides whether to use colour (T-22231).

Colour is a property of the stream: only a terminal gets it, ``NO_COLOR`` and
``TERM=dumb`` switch it off, and on Windows the console must accept
virtual-terminal processing first. A pipe or a file always gets plain text.
"""

from __future__ import annotations

import io
import sys
import types

import pytest

from stealth_chrome_devtools_mcp import cli_style

REAL_TERMINAL_READY = cli_style._terminal_ready


class Stream(io.StringIO):
    """A stream that says whether it is a terminal."""

    def __init__(self, *, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture(autouse=True)
def terminal_ready(monkeypatch):
    """Every platform's console accepts escape codes here; the Windows test below
    is the one that asks."""
    monkeypatch.setattr(cli_style, "_terminal_ready", lambda _stream: True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


def test_a_pipe_or_a_file_gets_plain_text():
    pipe = Stream(tty=False)
    assert cli_style.enabled(pipe) is False
    for paint in (cli_style.ok, cli_style.warn, cli_style.dim, cli_style.bold):
        assert paint("added", pipe) == "added"


def test_a_stream_that_cannot_say_is_not_a_terminal():
    class NoIsatty:
        pass

    class Closed:
        def isatty(self):
            raise ValueError("I/O operation on closed file")

    assert cli_style.enabled(NoIsatty()) is False  # type: ignore[arg-type]
    assert cli_style.enabled(Closed()) is False  # type: ignore[arg-type]


def test_a_terminal_gets_the_colour_of_each_kind_of_line():
    tty = Stream(tty=True)
    assert cli_style.enabled(tty) is True
    assert cli_style.ok("added", tty) == "\x1b[32madded\x1b[0m"
    assert cli_style.warn("refused", tty) == "\x1b[33mrefused\x1b[0m"
    assert cli_style.dim("note", tty) == "\x1b[2mnote\x1b[0m"
    assert cli_style.bold("amazon", tty) == "\x1b[1mamazon\x1b[0m"


def test_error_is_red_and_follows_stderr(monkeypatch):
    out, err = Stream(tty=False), Stream(tty=True)
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    assert cli_style.error("error:") == "\x1b[31merror:\x1b[0m"
    # the default stream of every other helper is stdout, looked up at call time
    assert cli_style.ok("added") == "added"
    monkeypatch.setattr(sys, "stdout", Stream(tty=True))
    assert cli_style.ok("added") == "\x1b[32madded\x1b[0m"
    monkeypatch.setattr(sys, "stderr", Stream(tty=False))
    assert cli_style.error("error:") == "error:"


@pytest.mark.parametrize("value", ["1", "0", "anything", "no"])
def test_no_color_set_to_anything_turns_colour_off(monkeypatch, value):
    monkeypatch.setenv("NO_COLOR", value)
    tty = Stream(tty=True)
    assert cli_style.enabled(tty) is False
    assert cli_style.ok("added", tty) == "added"


def test_an_empty_no_color_does_not_count(monkeypatch):
    """no-color.org: the variable counts when it is present AND not empty."""
    monkeypatch.setenv("NO_COLOR", "")
    assert cli_style.enabled(Stream(tty=True)) is True


def test_a_dumb_terminal_gets_plain_text(monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    assert cli_style.enabled(Stream(tty=True)) is False


def test_there_is_no_force_color(monkeypatch):
    """A second switch that turns colour ON is a second way to put escape codes in a
    file, and nothing else in this tool has that convention."""
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert cli_style.enabled(Stream(tty=False)) is False


def test_a_pipe_never_loads_the_settings(monkeypatch):
    def boom():
        raise AssertionError("a pipe asked the settings")

    monkeypatch.setattr("stealth_chrome_devtools_mcp.settings.get_settings", boom)
    assert cli_style.enabled(Stream(tty=False)) is False


class Kernel32:
    """The three console calls, scripted: ``mode`` is the console's current mode."""

    def __init__(self, mode: int, *, get_ok: bool = True, set_ok: bool = True) -> None:
        self.mode, self.get_ok, self.set_ok = mode, get_ok, set_ok
        self.handles: list[int] = []
        self.set_to: int | None = None
        # The Win32 names, bound as attributes (a method named so would not be
        # snake_case, and a suppression for it needs an owner for no reason).
        self.GetStdHandle = self._get_std_handle
        self.GetConsoleMode = self._get_console_mode
        self.SetConsoleMode = self._set_console_mode

    def _get_std_handle(self, which):
        self.handles.append(which)
        return 7

    def _get_console_mode(self, _handle, out):
        out.value = self.mode
        return 1 if self.get_ok else 0

    def _set_console_mode(self, _handle, mode):
        self.set_to = mode
        return 1 if self.set_ok else 0


def windows(monkeypatch, kernel: Kernel32) -> None:
    """Make ``_terminal_ready`` believe it runs on Windows with *kernel* as kernel32."""
    monkeypatch.setattr(cli_style, "_terminal_ready", REAL_TERMINAL_READY)
    monkeypatch.setattr(sys, "platform", "win32")
    fake = types.SimpleNamespace(
        windll=types.SimpleNamespace(kernel32=kernel),
        c_uint32=lambda: types.SimpleNamespace(value=0),
        byref=lambda box: box,
    )
    monkeypatch.setitem(sys.modules, "ctypes", fake)


def test_windows_turns_virtual_terminal_processing_on(monkeypatch):
    kernel = Kernel32(mode=0x0003)
    windows(monkeypatch, kernel)
    assert cli_style._terminal_ready(sys.stdout) is True
    assert kernel.set_to == 0x0003 | 0x0004
    assert kernel.handles == [-11]  # stdout


def test_windows_asks_the_handle_of_the_stream_it_paints(monkeypatch):
    kernel = Kernel32(mode=0x0007)
    windows(monkeypatch, kernel)
    assert cli_style._terminal_ready(sys.stderr) is True
    assert kernel.handles == [-12]  # stderr
    assert kernel.set_to is None  # already on: nothing to set


def test_windows_console_that_refuses_gets_plain_text(monkeypatch):
    for kernel in (Kernel32(0, get_ok=False), Kernel32(0, set_ok=False)):
        windows(monkeypatch, kernel)
        assert cli_style._terminal_ready(sys.stdout) is False


def test_windows_without_ctypes_support_gets_plain_text(monkeypatch):
    windows(monkeypatch, Kernel32(0))
    monkeypatch.setitem(sys.modules, "ctypes", types.SimpleNamespace())  # no windll
    assert cli_style._terminal_ready(sys.stdout) is False


def test_other_platforms_need_nothing_more(monkeypatch):
    monkeypatch.setattr(cli_style, "_terminal_ready", REAL_TERMINAL_READY)
    monkeypatch.setattr(sys, "platform", "linux")
    assert cli_style._terminal_ready(sys.stdout) is True
