"""Two guarantees of the ``stealthy`` CLI's one entry point (``cli.main``).

**Output never raises on an encoding.** A console or a pipe on Windows is cp1252 unless
``PYTHONUTF8`` is set, and a page error in Japanese raised ``UnicodeEncodeError`` out of
``print`` in the middle of a command: no outcome printed, nothing after it run. So
:func:`safe_output` switches stdout and stderr to ``errors="backslashreplace"``: what
cannot be encoded is written as an escape, and the command goes on.

**An error never repeats a secret.** A person (or an agent) who puts the passphrase or a
password where no value goes (``--passphrase-stdin=SECRET``, ``--passphrase SECRET``,
``--password SECRET``) must not see it echoed into a terminal scrollback or a log:
argparse's own sentences quote the value. :class:`Parser` says the same thing without it
(the option names stay, the values do not).

Standard library only.
"""

from __future__ import annotations

import argparse
import re
import sys
from typing import NoReturn

_UNRECOGNIZED = "unrecognized arguments: "
_EXPLICIT = re.compile(r"ignored explicit argument .*", re.DOTALL)


def safe_output() -> None:
    """stdout and stderr escape what they cannot encode instead of raising."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="backslashreplace")
            except (OSError, ValueError):  # a closed or detached stream
                continue


def without_values(message: str) -> str:
    """*message* with the values it would quote taken out: the option names of an
    "unrecognized arguments" list stay (up to any ``=``), and the explicit value of a
    flag that takes none is not shown."""
    if _UNRECOGNIZED in message:
        head, _, tail = message.partition(_UNRECOGNIZED)
        names = [word.split("=", 1)[0] for word in tail.split() if word.startswith("-")]
        shown = " ".join(names) if names else "(values are not shown)"
        return f"{head}unrecognized arguments (values are not shown): {shown}"
    return _EXPLICIT.sub("ignored explicit argument (the value is not shown)", message)


class Parser(argparse.ArgumentParser):
    """An ``ArgumentParser`` whose errors never quote a value (sub-parsers are of the
    same class: ``add_subparsers`` makes them ``type(parser)``)."""

    def error(self, message: str) -> NoReturn:
        super().error(without_values(message))
