"""THE one hidden prompt of the CLI: a secret typed at a terminal, one ``*`` per key.

``cli_login._hidden`` (the passphrase, its confirmation, a site password) is the only
caller of ``read_secret``; ``read_stdin_line`` is the one reader of a secret line from
stdin (``--password-stdin``, and ``--passphrase-stdin`` through
``cli_login_passphrase``). At a terminal each character shows as ``*`` and Backspace
takes one back; the characters themselves are never written anywhere. **Without a
terminal it REFUSES** (:class:`NoTerminalError`) and reads nothing: the standard
library's hidden prompt reads the CONSOLE on Windows and the controlling terminal on
POSIX, never the pipe the command was given, so it blocked forever with no output (an
agent running ``stealthy login add`` hung). A secret that has no terminal to be typed at
is given on stdin by the flag that says so (``--password-stdin``,
``--passphrase-stdin``), never asked for. Enter ends; Ctrl+C raises
``KeyboardInterrupt`` and Ctrl+D (or end of input) raises ``EOFError``. Pasted text is
one ``*`` per character. A key that arrives in two parts (a Windows arrow key is
``\\x00`` or ``\\xe0`` and a code; a POSIX one is an escape sequence) is dropped whole
and never becomes part of the secret.

On Windows, at a real console, the keys are the console's own input events
(``ReadConsoleInputW``): a key press carries the character it types, or none (an
arrow, Shift, a function key), so a key with none is dropped and a letter is never
mistaken for the first half of a key, however fast it is typed or pasted. Only when
stdin is not a console (a pipe, a pseudo-terminal) are the C runtime's ``msvcrt``
reads used, where the byte ``\\xe0`` is ALSO the letter "a grave": the code
of an arrow key is already waiting when its prefix is read (``msvcrt.kbhit``) and a
typed one has nothing behind it, so only a prefix with a code behind it is a key to
drop; otherwise it is the letter and is kept (a letter followed by a key that is
already waiting is the one case that guess gets wrong, which is why a console does
not use it).
"""

from __future__ import annotations

import collections
import contextlib
import functools
import os
import sys
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    #: One console input record: ``(key_down, repeat, virtual_key, character)``;
    #: ``character`` is ``""`` for a key that types nothing and for a record that is
    #: not a key (a mouse move, a focus change).
    Record = tuple[bool, int, int, str]

#: Windows sends these first for a function or arrow key; the next key is its code.
_TWO_PART = ("\x00", "\xe0")
_ENTER = ("\r", "\n")
_ERASE = ("\b", "\x7f")
_ECHO = "*"
_CTRL_C = "\x03"
_CTRL_D = "\x04"
_ESC = "\x1b"
_ESC_WAIT_S = 0.05


class NoTerminalError(RuntimeError):
    """A secret was asked for and stdin is not a terminal, so nobody could type it."""


def has_terminal() -> bool:
    """THE one answer to "is there a terminal a person can type at": stdin is a
    terminal and, on Windows, a real console. ``isatty`` is True there for ``NUL`` (a
    character device), which is what an agent's subprocess tool gives as
    ``stdin=DEVNULL``; a command that believed it waited for ever on the console."""
    try:
        if not sys.stdin.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    if sys.platform != "win32":
        return True
    try:
        descriptor = sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):
        return True  # no file behind it (a test double): isatty's word stands
    return _is_console(descriptor)


def _is_console(descriptor: int) -> bool:
    import ctypes
    import msvcrt

    try:
        handle = msvcrt.get_osfhandle(descriptor)
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))  # ty: ignore[unresolved-attribute]
    except OSError:
        return False  # a descriptor with no handle is no console
    except AttributeError:
        return True  # no Windows API here (a test double): isatty's word stands


#: How long ``--password-stdin`` waits for the first line before it gives up.
STDIN_TIMEOUT_S = 30.0
_STDIN_POLL_S = 0.02
_STDIN_CHUNK = 4096
_ERROR_BROKEN_PIPE = 109  # the writer closed its end: end of input


class StdinTimeoutError(RuntimeError):
    """Nothing that ends a line arrived on stdin in time (stdin is open, and silent)."""


class StdinNotUtf8Error(ValueError):
    """The line on stdin is not UTF-8. It carries no byte of it: a secret that did not
    decode must not end up in an error message or a traceback."""


def _windows_ready(descriptor: int, wait: float) -> bool:
    """Whether a read of the pipe behind *descriptor* would not block, within *wait*
    seconds. ``select`` cannot watch a Windows pipe, so it is asked what is in it
    (``PeekNamedPipe``). A descriptor that is no pipe (a file, ``NUL``, a console) is
    ready: a read of one ends by itself."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    try:
        handle = msvcrt.get_osfhandle(descriptor)
    except OSError:
        return True
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    available = wintypes.DWORD()
    deadline = time.monotonic() + wait
    while True:
        if not kernel32.PeekNamedPipe(
            handle, None, 0, None, ctypes.byref(available), None
        ):
            return True  # a closed pipe is the end of input; anything else is no pipe
        if available.value:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(_STDIN_POLL_S, remaining))


def _posix_ready(descriptor: int, wait: float) -> bool:
    import select

    return bool(select.select([descriptor], [], [], wait)[0])


def read_stdin_line(timeout: float | None = None) -> str:
    """The first line of stdin without its line end, read in at most *timeout* seconds
    and WITHOUT waiting for the end of input: a pipe a caller left open (Windows OpenSSH
    gives every command one, and nothing ever closes it) answers as soon as a line is in
    it, and a silent one raises :class:`StdinTimeoutError` instead of waiting for ever.
    ``""`` when the input ended before any text. It reads the descriptor itself, so no
    thread is left blocked on it when the command ends.

    A read takes what the descriptor has, which can be more than one line (a passphrase
    and a password written together): what follows the first line is kept for the NEXT
    call (:func:`drop_buffered_stdin` forgets it), so two secrets on stdin are two calls
    of this one reader.

    The line is UTF-8, whatever the console's code page and with or without
    ``PYTHONUTF8`` (a person types the same text at a terminal, and the key is made
    from its UTF-8): a leading byte order mark is dropped, and bytes that are not UTF-8
    raise :class:`StdinNotUtf8Error`, which shows none of them."""
    try:
        descriptor = sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):  # no descriptor: a test double
        return sys.stdin.readline().rstrip("\r\n")
    timeout = STDIN_TIMEOUT_S if timeout is None else timeout
    ready = _windows_ready if sys.platform == "win32" else _posix_ready
    deadline = time.monotonic() + timeout
    data = _unread.pop() if _unread else b""
    while b"\n" not in data:
        if not ready(descriptor, max(deadline - time.monotonic(), 0.0)):
            raise StdinTimeoutError(f"no line arrived on stdin in {timeout:g}s")
        chunk = os.read(descriptor, _STDIN_CHUNK)
        if not chunk:
            break
        data += chunk
    first, newline, rest = data.partition(b"\n")
    if newline and rest:
        _unread.append(rest)
    try:
        text = first.decode("utf-8")
    except UnicodeDecodeError:
        raise StdinNotUtf8Error("the line on stdin is not UTF-8") from None
    return text.removeprefix("\ufeff").rstrip("\r")


#: What :func:`read_stdin_line` read past the line it returned (zero or one chunk).
_unread: list[bytes] = []


def drop_buffered_stdin() -> None:
    """Forget what :func:`read_stdin_line` read past the last line it returned, so a
    secret that was not asked for is not kept in memory."""
    _unread.clear()


def _always() -> bool:
    return True


def _never() -> bool:
    return False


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


_VK_BACK, _VK_RETURN, _VK_MENU = 0x08, 0x0D, 0x12
_KEY_EVENT = 0x0001  # INPUT_RECORD.EventType of a keyboard record
_HIGH_SURROGATE, _LOW_SURROGATE = range(0xD800, 0xDC00), range(0xDC00, 0xE000)
_NO_ECHO_LINE_OR_CTRL_C = 0x0007  # ENABLE_PROCESSED_INPUT | LINE_INPUT | ECHO_INPUT
_VIRTUAL_TERMINAL_INPUT = 0x0200  # ENABLE_VIRTUAL_TERMINAL_INPUT: arrows as ESC [ A


def console_keys(read: Callable[[], Record | None]) -> Callable[[], str]:
    """``next_key`` over console input records (*read*: one record, ``None`` at the end
    of input). Only a key PRESS that types a character is a key; a release, an arrow,
    a modifier and a record that is no key are dropped, so no prefix has to be guessed
    at; the one release that counts is Alt's own with a character on it (Alt+Numpad
    delivers the character it composes there). A held key repeats its character; a
    character outside the BMP arrives as two UTF-16 halves and is one character here."""
    queue: collections.deque[str] = collections.deque()
    high = ""

    def next_key() -> str:
        nonlocal high
        while not queue:
            record = read()
            if record is None:
                return ""
            down, repeat, virtual, char = record
            char = char or {_VK_RETURN: "\r", _VK_BACK: "\b"}.get(virtual, "")
            composed = (
                virtual == _VK_MENU
            )  # Alt+Numpad: the character is on the release
            if not (down or composed) or not char or char == "\x00":
                continue
            if ord(char) in _HIGH_SURROGATE:
                high = char
                continue
            if ord(char) in _LOW_SURROGATE and high:
                pair = (high + char).encode("utf-16-le", "surrogatepass")
                char = pair.decode("utf-16-le", "replace")
            high = ""
            queue.extend(char * max(repeat, 1))
        return queue.popleft()

    return next_key


def _console_handle() -> int | None:
    """stdin's handle when stdin is a Windows console, else ``None`` (a pipe, a
    pseudo-terminal, a stdin that has no descriptor)."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    try:
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())  # type: ignore[attr-defined]
    except (AttributeError, OSError, ValueError):
        return None
    mode = wintypes.DWORD()
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return None
    return int(handle)


@contextlib.contextmanager
def _raw_console(handle: int) -> Iterator[bool]:
    """The console without line input, echo, Ctrl+C processing or virtual-terminal input
    (an arrow would arrive as the characters ``ESC [ A``) while the secret is typed
    (Ctrl+C is then a key), restored after. Yields whether the console took the mode:
    when it would not, nothing was changed, and the caller must not read a secret from
    it as if it had (virtual-terminal input would still be on)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    saved = wintypes.DWORD()
    kernel32.GetConsoleMode(handle, ctypes.byref(saved))
    raw = saved.value & ~(_NO_ECHO_LINE_OR_CTRL_C | _VIRTUAL_TERMINAL_INPUT)
    if not kernel32.SetConsoleMode(handle, raw):
        yield False
        return
    try:
        yield True
    finally:
        kernel32.SetConsoleMode(handle, saved.value)


@functools.cache
def _record_types() -> tuple[type, type]:
    """``(KEY_EVENT_RECORD, INPUT_RECORD)`` as ctypes structures (built on first use, so
    a CLI that never asks for a secret never imports ``ctypes``)."""
    import ctypes
    from ctypes import wintypes

    class KeyEvent(ctypes.Structure):
        _fields_ = (
            ("down", wintypes.BOOL),
            ("repeat", wintypes.WORD),
            ("virtual_key", wintypes.WORD),
            ("scan", wintypes.WORD),
            ("char", wintypes.WCHAR),
            ("state", wintypes.DWORD),
        )

    class Event(ctypes.Union):  # the largest record (a mouse event) is 16 bytes
        _fields_ = (("key", KeyEvent), ("pad", ctypes.c_byte * 16))

    class InputRecord(ctypes.Structure):
        _fields_ = (("kind", wintypes.WORD), ("event", Event))

    return KeyEvent, InputRecord


def _read_record(handle: int) -> Record | None:
    """One ``INPUT_RECORD`` from the console, as a :data:`Record`; ``None`` when the
    read fails (the console is gone)."""
    import ctypes
    from ctypes import wintypes

    _key_event, input_record = _record_types()
    record, count = input_record(), wintypes.DWORD()
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    if not kernel32.ReadConsoleInputW(
        handle, ctypes.byref(record), 1, ctypes.byref(count)
    ):
        return None
    if record.kind != _KEY_EVENT:  # a mouse move, a focus change: nothing to type
        return (False, 0, 0, "")
    key = record.event.key
    return (bool(key.down), int(key.repeat), int(key.virtual_key), str(key.char))


def _read_windows(prompt: str) -> str:
    handle = _console_handle()
    if handle is not None:
        with _raw_console(handle) as raw:
            if raw:
                keys = console_keys(lambda: _read_record(handle))
                return collect(prompt, keys, _stderr_write, _never)
    # not a console, or one that would not go raw: the C runtime's reads, with their
    # guess (a console's own records are not read with virtual-terminal input on)
    return collect(prompt, _windows_key, _stderr_write, _windows_pending)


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
    """The secret typed at *prompt*, shown as ``*``. Raises :class:`NoTerminalError`,
    before anything is written or read, when stdin is not a terminal."""
    if not has_terminal():
        raise NoTerminalError(prompt)
    if sys.platform == "win32":
        return _read_windows(prompt)
    return _read_posix(prompt, _stderr_write)
