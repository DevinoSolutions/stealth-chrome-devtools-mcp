"""THE one hidden prompt of the CLI: a secret typed at a terminal, one ``*`` per key.

``cli_login._hidden`` (the passphrase, its confirmation, a site password) is the only
caller. At a terminal each character shows as ``*`` and Backspace takes one back; the
characters themselves are never written anywhere. Without a terminal it is
``getpass.getpass`` exactly as it always was. Enter ends; Ctrl+C raises
``KeyboardInterrupt`` and Ctrl+D (or end of input) raises ``EOFError``, as ``getpass``
does. Pasted text is one ``*`` per character. A key that arrives in two parts (a Windows
arrow key is ``\\x00`` or ``\\xe0`` and a code; a POSIX one is an escape sequence) is
dropped whole and never becomes part of the secret. On Windows the byte ``\\xe0`` is
ALSO the letter "a grave": the code of an arrow key is already waiting when its
prefix is read (``msvcrt.kbhit``) and a typed one has nothing behind it, so only a
prefix with a code behind it is a key to drop; otherwise it is the letter and is
kept.
"""

from __future__ import annotations

import getpass
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

#: Windows sends these first for a function or arrow key; the next key is its code.
_TWO_PART = ("\x00", "\xe0")
_ENTER = ("\r", "\n")
_ERASE = ("\b", "\x7f")
_ECHO = "*"
_CTRL_C = "\x03"
_CTRL_D = "\x04"
_ESC = "\x1b"
_ESC_WAIT_S = 0.05


def _always() -> bool:
    return True


def collect(
    prompt: str,
    next_key: Callable[[], str],
    write: Callable[[str], None],
    pending: Callable[[], bool] = _always,
) -> str:
    """Read keys until Enter, echoing ``*`` per character through *write*. *next_key*
    returns one character (``""`` is end of input). *pending* says whether another
    key is already waiting: a two-part prefix with none behind it is a letter."""
    write(prompt)
    secret: list[str] = []
    try:
        while True:
            key = next_key()
            if key in ("", _CTRL_D):
                raise EOFError
            if key == _CTRL_C:
                raise KeyboardInterrupt
            if key in _ENTER:
                return "".join(secret)
            if key in _TWO_PART and pending():
                next_key()  # its code: part of the same key press
            elif (
                key == "\xe0"
            ):  # "a grave": a prefix with no code behind it is a letter
                secret.append(key)
                write(_ECHO)
            elif key in _TWO_PART:  # a lone "\x00" is no character
                continue
            elif key in _ERASE:
                if secret:
                    secret.pop()
                    write("\b \b")
            elif key >= " ":  # any other control character is not part of a secret
                secret.append(key)
                write(_ECHO)
    finally:
        write("\n")


def _windows_key() -> str:
    import msvcrt

    return msvcrt.getwch()


def _windows_pending() -> bool:
    import msvcrt

    return bool(msvcrt.kbhit())


def _read_byte(fd: int) -> bytes:
    import os

    return os.read(fd, 1)


def _pending(fd: int) -> bool:
    import select

    return bool(select.select([fd], [], [], _ESC_WAIT_S)[0])


def _read_posix(prompt: str, write: Callable[[str], None]) -> str:
    """Raw-mode read straight from the descriptor. ``sys.stdin.read`` is NOT used: its
    buffer takes every byte that has arrived (an arrow key's three come together), so
    the ``select`` that asks whether more of the key is coming would see nothing and
    the rest of the key would become part of the secret."""
    import codecs
    import termios
    import tty

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    decoder = codecs.getincrementaldecoder(sys.stdin.encoding or "utf-8")("replace")

    def char() -> str:
        while True:  # feed bytes until they make one character (UTF-8 is multibyte)
            data = _read_byte(fd)
            if not data:
                return ""
            text = decoder.decode(data)
            if text:
                return text

    def key() -> str:
        first = char()
        if first != _ESC:
            return first
        if not _pending(fd):  # a lone Escape: no key to drop but itself
            return key()
        lead = char()  # a key that sends more: drop exactly its own bytes, so what
        if lead == "[":  # was typed or pasted right after it is still read
            nxt = char()  # a Linux console function key is ESC [ [ A
            while (nxt and not ("@" <= nxt <= "~")) or nxt == "[":
                nxt = char()  # parameters, then one final byte
        elif lead == "O":
            char()  # SS3: one final byte
        return key()  # (anything else was Alt + a key: both dropped)

    try:
        tty.setraw(fd)
        return collect(prompt, key, lambda text: write(text.replace("\n", "\r\n")))
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def _stderr_write(text: str) -> None:
    sys.stderr.write(text)
    sys.stderr.flush()


def read_secret(prompt: str) -> str:
    """The secret typed at *prompt*, shown as ``*``; ``getpass`` when stdin is not a
    terminal."""
    if not sys.stdin.isatty():
        return getpass.getpass(prompt)
    if sys.platform == "win32":
        return collect(prompt, _windows_key, _stderr_write, _windows_pending)
    return _read_posix(prompt, _stderr_write)
