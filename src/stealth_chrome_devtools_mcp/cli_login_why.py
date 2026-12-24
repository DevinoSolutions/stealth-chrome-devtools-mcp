"""``stealthy login why [LABEL]`` (T-22231): what the last login attempt did, why it
ended as it did, and the one command to run next, in plain words.

It reads the audit log (owner-only, never a secret) and nothing else: no passphrase,
no backend, no browser. That is the point of it. A person (or an agent that is told
"run this") gets the answer to "it just says needs_user" without unlocking anything.
The audit line of a login holds its outcome, its cause (``login_cause``), the
sentence it said, the command that deals with it and the trace of every step the
sealed tab took and saw (``login_trace``): the trace never holds the password, a
code, a field's value, a cookie, a query string or page HTML.

Module scope imports only the standard library, as ``cli_login`` does.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp import cli_style

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable


def add_verbs(verb: Callable[[str, str], argparse.ArgumentParser]) -> None:
    """Contribute ``why`` to ``cli_login``'s verbs."""
    why = verb(
        "why",
        "what the last login attempt did and why it ended as it did, with the "
        "command to run next (no passphrase)",
    )
    why.add_argument("label", nargs="?", help="a login's label (default: any)")


#: Audit outcomes that are a write to the vault, not a login attempt.
WRITES = ("added", "edited")


def last_attempt(label: str | None) -> dict[str, object] | None:
    """The newest audit row of a login attempt (not an ``added`` or ``edited`` line),
    for ``label`` when given; ``None`` when the log has none."""
    from stealth_chrome_devtools_mcp.embedded import vault_store

    try:
        lines = vault_store.AUDIT_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("outcome") in WRITES:
            continue
        if label is None or row.get("label") == label:
            return row
    return None


def render(row: dict[str, object]) -> list[str]:
    """The answer as lines of text for a terminal."""
    from stealth_chrome_devtools_mcp.embedded import login_cause, login_trace

    text = login_trace.printable  # the audit file may have been edited by hand
    outcome = text(row.get("outcome", "?"))
    cause = text(row.get("cause", ""))
    good = cause == "signed_in"
    out = [
        f"last attempt on {text(row.get('label'))}: "
        + (cli_style.ok if good else cli_style.warn)(outcome)
        + cli_style.dim(f"  ({text(row.get('time'))})")
    ]
    if cause:
        out.append(f"cause: {cause} - {login_cause.CAUSES.get(cause, '')}")
    if row.get("detail"):
        out.append(f"it said: {text(row['detail'])}")
    if row.get("next"):
        out.append(f"next: {text(row['next'])}")
    elif not good:
        out.append(
            cli_style.dim(
                "(this attempt was recorded before causes were; the steps below "
                "are what it did)"
            )
        )
    out.append("steps:")
    steps = login_trace.lines(row.get("trace"))
    out.extend(cli_style.dim(line) for line in steps or ["  (no steps were recorded)"])
    return out


def cmd_why(args: argparse.Namespace) -> int:
    row = last_attempt(args.label)
    if row is None:
        what = f"of {args.label!r} " if args.label else ""
        print(cli_style.dim(f"no login attempt {what}has been recorded"))
        return 0
    for line in render(row):
        print(line)
    return 0


#: Verb name -> body, merged into ``cli_login``'s command table.
COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {"why": cmd_why}
