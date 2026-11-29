"""THE one place the vault CLI chooses colour (T-22231).

Every ``stealthy vault`` / ``stealthy login`` verb prints through these few functions
and through nothing else: green for a result that worked, red for ``error:``, yellow
for a warning or a refusal that needs an action, dim for secondary detail, bold for a
login's label or site. Colour is a property of the STREAM it goes to, so a pipe or a
file always gets the bytes it always got: :func:`enabled` is true only for a terminal,
never when ``NO_COLOR`` is set to anything (https://no-color.org), and never on a
``TERM=dumb``. On Windows a terminal is asked to turn on virtual-terminal processing
first (the one ``SetConsoleMode`` call); a console that refuses prints plain text.

There is no ``FORCE_COLOR``: nothing else in this tool has that convention, and a
second way to switch colour on is a second way to get escape codes into a file.

Module scope imports only the standard library.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import TextIO

RESET = "\x1b[0m"
GREEN, RED, YELLOW, DIM, BOLD = "32", "31", "33", "2", "1"

_STD_OUTPUT_HANDLE, _STD_ERROR_HANDLE = -11, -12
_ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004


def _terminal_ready(stream: TextIO) -> bool:
    """Whether the console behind *stream* understands escape codes: always off
    Windows, and on it only once ``ENABLE_VIRTUAL_TERMINAL_PROCESSING`` is set."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(
            _STD_ERROR_HANDLE if stream is sys.stderr else _STD_OUTPUT_HANDLE
        )
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        if mode.value & _ENABLE_VIRTUAL_TERMINAL_PROCESSING:
            return True
        return bool(
            kernel32.SetConsoleMode(
                handle, mode.value | _ENABLE_VIRTUAL_TERMINAL_PROCESSING
            )
        )
    except (AttributeError, OSError, ValueError):
        return False


def enabled(stream: TextIO) -> bool:
    """Whether text written to *stream* may carry colour. The cheap question (is it a
    terminal) first, so a pipe never loads the settings."""
    try:
        terminal = stream.isatty()
    except (AttributeError, ValueError):  # no such method, or a closed stream
        return False
    if not terminal:
        return False
    from stealth_chrome_devtools_mcp.settings import get_settings

    try:
        settings = get_settings()
    except ValueError:  # a settings file that does not validate: plain text
        return False
    if settings.no_color or settings.term == "dumb":
        return False
    return _terminal_ready(stream)


def paint(text: str, code: str, file: TextIO | None = None) -> str:
    """*text* in SGR *code* when *file* (default: stdout, looked up now) takes colour,
    else *text* itself."""
    stream = sys.stdout if file is None else file
    return f"\x1b[{code}m{text}{RESET}" if enabled(stream) else text


def ok(text: str, file: TextIO | None = None) -> str:
    return paint(text, GREEN, file)


def warn(text: str, file: TextIO | None = None) -> str:
    return paint(text, YELLOW, file)


def dim(text: str, file: TextIO | None = None) -> str:
    return paint(text, DIM, file)


def bold(text: str, file: TextIO | None = None) -> str:
    return paint(text, BOLD, file)


def error(text: str) -> str:
    """The ``error:`` prefix, in red for stderr (the only stream it is printed to)."""
    return paint(text, RED, sys.stderr)
