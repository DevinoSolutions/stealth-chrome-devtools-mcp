"""THE one hidden prompt of the CLI: a secret typed at a terminal, one ``*`` per key.

``cli_login._hidden`` (the passphrase, its confirmation, a site password) is the only
caller. At a terminal each character shows as ``*`` and Backspace takes one back; the
characters themselves are never written anywhere. Without a terminal it is
``getpass.getpass`` exactly as it always was. Enter ends; Ctrl+C raises
``KeyboardInterrupt`` and Ctrl+D (or end of input) raises ``EOFError``, as ``getpass``
does. Pasted text is one ``*`` per character. A key that arrives in two parts (a Windows
arrow key is ``\\x00`` or ``\\xe0`` and a code; a POSIX one is an escape sequence) is
dropped whole and never becomes part of the secret.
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


def collect(
    prompt: str, next_key: Callable[[], str], write: Callable[[str], None]
) -> str:
    """Read keys until Enter, echoing ``*`` per character through *write*. *next_key*
    returns one character (``""`` is end of input)."""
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
            if key in _TWO_PART:
                next_key()  # its code: part of the same key press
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


def _pending(fd: int) -> bool:
    import select

    return bool(select.select([fd], [], [], _ESC_WAIT_S)[0])


def _read_posix(prompt: str, write: Callable[[str], None]) -> str:
    import termios
    import tty

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)

    def key() -> str:
        char = sys.stdin.read(1)
        if char != _ESC:
            return char
        while _pending(fd):  # an escape sequence (an arrow key): drop all of it
            sys.stdin.read(1)
        return key()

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
        return collect(prompt, _windows_key, _stderr_write)
    return _read_posix(prompt, _stderr_write)
