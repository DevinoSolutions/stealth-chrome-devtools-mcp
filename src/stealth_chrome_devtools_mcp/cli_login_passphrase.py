"""``--passphrase-stdin``: THE one way to give the vault passphrase with no terminal.

The owner's decision (2026-12-29): an agent that has no terminal may supply the vault
passphrase, the way it may already supply a login's password (``--password-stdin``,
2026-12-24). The trade is made on purpose: the passphrase now passes through whatever
runs the command (an agent's tool call, a pipe), where before only a person at a
terminal typed it. What does NOT change: a password, a second-factor seed, the
passphrase and a key are never printed, returned, put on a command line or in an
environment variable, or written to a log, trace, debug bundle or audit record.
Decrypted content is printed in ONE place only, as before and on purpose: ``list
--usernames`` (with this flag too) prints each login's username and hosts, read from the
encrypted file; nothing else of an entry, never a password. The flag is a switch and
takes no value: the parser has no ``--passphrase VALUE`` option, and a value given
anyway is refused without being repeated (``cli_safety``).

**The rules, kept in this one place**

* The passphrase is the FIRST line of stdin, read by ``secret_prompt.read_stdin_line``
  (bounded, it never waits for the end of input, and it is UTF-8 whatever the console's
  code page). A command that also reads a password from stdin (``--password-stdin``)
  reads it SECOND. ``init`` takes the new passphrase from that one line and does not ask
  for it twice. When stdin IS a terminal the flag is not used: the hidden prompt asks,
  as without it, so what is typed is never echoed (:func:`from_stdin`).
* Which secret is being asked for is a parameter of the caller
  (``cli_login._passphrase`` and ``_new_secret(..., passphrase=True)`` take the line;
  ``_hidden`` never does), never read off the words of a prompt: a login called
  "passphrase" is asked for a password.
* The flag means "use this passphrase": the command takes the passphrase path (it opens
  the file itself and rewrites it), exactly as ``--ask-passphrase`` does, instead of
  going through a backend that holds the vault unlocked. So the line is always used,
  never read and dropped, and a change only the passphrase may make (``--site``,
  ``--show-username``, a new host) is available to a caller that gave it.
* Without the flag and without a terminal a command that needs the passphrase fails at
  once, and its error names the flag (:func:`refusal`); nothing waits for input.

Its own module because ``cli_login`` is at its line cap. Module scope imports only the
standard library.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp import secret_prompt

if TYPE_CHECKING:
    import argparse

    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

FLAG = "--passphrase-stdin"
#: The verbs that can need the passphrase: each takes the flag.
VERBS = ("init", "add", "list", "edit", "remove", "unlock", "bind", "export", "pin")

_SIMPLE_HELP = (
    "read the vault passphrase from the first line of stdin instead of a hidden "
    "prompt, so no terminal is needed (never an argument)"
)
#: ``add``, ``edit`` and ``list`` may read a password from stdin too, and may be
#: answered by a backend that holds the vault unlocked.
_HELP = (
    f"{_SIMPLE_HELP}. With --password-stdin too, the passphrase is the first line "
    "and the password the second. Uses the passphrase path even when a backend holds "
    "the vault unlocked"
)
_INIT_HELP = (
    "read the new passphrase from the first line of stdin instead of a hidden prompt, "
    "so no terminal is needed (never an argument); that one line is the passphrase, "
    "it is not asked twice"
)
_HELPS = {
    "init": _INIT_HELP,
    "unlock": _SIMPLE_HELP,
    "bind": _SIMPLE_HELP,
    "remove": _SIMPLE_HELP,
    "export": _SIMPLE_HELP,
    "pin": _SIMPLE_HELP,
}

#: The passphrase line, once read (the line is read once per command).
_line: list[str] = []
_on: list[bool] = [False]


def add_flag(parser: argparse.ArgumentParser, verb: str) -> argparse.ArgumentParser:
    """The flag on *verb*'s parser when *verb* is one of ``VERBS``; the parser back."""
    if verb in VERBS:
        parser.add_argument(
            FLAG,
            action="store_true",
            help=_HELPS.get(verb, _HELP),
            dest="passphrase_stdin",
        )
    return parser


def begin(args: argparse.Namespace) -> None:
    """Called before a verb runs: whether it was given the flag. The flag takes the
    passphrase path, as ``--ask-passphrase`` does."""
    end()
    _on[0] = bool(getattr(args, "passphrase_stdin", False))
    if _on[0] and hasattr(args, "ask_passphrase"):
        args.ask_passphrase = True


def end() -> None:
    """Called when a verb is over: the passphrase and what stdin held past its line are
    forgotten."""
    _on[0] = False
    _line.clear()
    secret_prompt.drop_buffered_stdin()


def active() -> bool:
    """Whether the passphrase is given on stdin."""
    return _on[0]


def from_stdin() -> bool:
    """Whether the passphrase comes from the first line of stdin: the flag was given and
    stdin is no terminal (at a terminal the hidden prompt asks, and echoes nothing)."""
    return _on[0] and not secret_prompt.has_terminal()


def available() -> bool:
    """Whether there is any way to give the passphrase: stdin by the flag, or a
    terminal to type it at."""
    return _on[0] or secret_prompt.has_terminal()


def take() -> str:
    """The passphrase: the first line of stdin, read once. A silent stdin, an empty one
    and one that is not text are a refusal that says so, and nothing was changed."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    if _line:
        return _line[0]
    try:
        line = secret_prompt.read_stdin_line()
    except secret_prompt.StdinTimeoutError:
        raise _RefusedError(
            f"{FLAG}: no passphrase arrived on stdin in "
            f"{secret_prompt.STDIN_TIMEOUT_S:g}s (stdin is open and silent; nothing "
            "was changed)",
            hint="send the passphrase as the first line, then it is read at once",
        ) from None
    except secret_prompt.StdinNotUtf8Error:
        raise _RefusedError(
            f"{FLAG}: the first line of stdin is not UTF-8 text (nothing was changed)",
            hint="send the passphrase as UTF-8",
        ) from None
    if not line:
        raise _RefusedError(f"{FLAG}: stdin had no passphrase on its first line")
    _line.append(line)
    return line


def no_terminal() -> _RefusedError:
    """The error for a passphrase prompt that has no terminal and no flag."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    return _RefusedError(
        "no terminal to type the vault passphrase at: give it on stdin with "
        f"{FLAG} (its first line), or run `stealthy login unlock {FLAG}` once and "
        "then this again (while the backend holds the vault unlocked, `add`, `edit` "
        "and `list` need no passphrase)",
        code=2,
    )


def refusal(what: str) -> _RefusedError:
    """The error for a command that needs the passphrase, has no terminal and was not
    given the flag: it names the flag and the command that runs (``destroy`` asks no
    passphrase: its question is answered with ``--yes``)."""
    from stealth_chrome_devtools_mcp.cli_login import _RefusedError

    if what == "destroy":
        return _RefusedError(
            "`stealthy login destroy` asks you to type DESTROY and there is no "
            "terminal to type it at: add --yes to delete without asking",
            code=2,
        )
    return _RefusedError(
        f"`stealthy login {what}` asks for the passphrase and there is no terminal to "
        f"type it at: give it on stdin with {FLAG} (its first line)",
        code=2,
    )
