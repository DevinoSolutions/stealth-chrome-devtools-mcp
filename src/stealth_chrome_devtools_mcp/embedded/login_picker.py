"""A remembered account on a sign-in page (Amazon's "Switch accounts", 2026-12-26).

A page that has seen a person before may show no form at all: a list of the accounts it
remembers, each a link or a button that names its address, and "Add account". The walk
of :mod:`login_discover` ranks controls by how much they look like "sign in", and read
the list as a way in twice over: "Add account" was followed (it ended on a privacy
notice), and a row of ANOTHER person's account scores like a sign-in link too, which
would take the stored password to somebody else's account.

The rule here is the one the page's own words allow: when this login's username is an
e-mail address and a control of the page names exactly that address, that control is the
way in (:func:`row`), and it is pressed before any other; a control that names some
OTHER address is an account, never a way in (:func:`without_accounts`). A control whose
words remove, forget or leave an account is never the row. A username that is no e-mail
address (a phone number, a short name) picks nothing: its words would match too much.

A leaf: stdlib and :mod:`secret_registry`; no page content is kept, and the address is
compared, never said."""

from __future__ import annotations

import re

from stealth_chrome_devtools_mcp.embedded import secret_registry

_ADDRESS = re.compile(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+")
#: Words of a control that acts ON an account: not the account itself.
_ACTING = re.compile(
    r"\b(?:remove|forget|delete|edit|manage|sign[\s-]?out|log[\s-]?out)\b",
    re.IGNORECASE,
)
_FIELDS = ("text", "label", "title")


def account_of(entry: dict[str, object]) -> str:
    """The entry's username when it is an e-mail address, else ``""``: the one thing a
    remembered account is matched on. Never logged or said."""
    value = entry.get("username")
    name = value.reveal() if isinstance(value, secret_registry.Secret) else value
    return name if isinstance(name, str) and _ADDRESS.fullmatch(name) else ""


def _words(record: dict[str, object]) -> str:
    return " ".join(str(record.get(field) or "") for field in _FIELDS)


def is_account(record: dict[str, object]) -> bool:
    """Whether the control names an e-mail address: a row of a list of accounts, which
    is somebody's, whoever's it is."""
    return _ADDRESS.search(_words(record)) is not None


def row(records: list[dict[str, object]], account: str) -> dict[str, object] | None:
    """The control that names ``account`` (whole address, any case) and does nothing but
    choose it, else ``None``. A control that would submit a form is never it."""
    if not account:
        return None
    own = re.compile(
        r"(?<![\w.+-])" + re.escape(account) + r"(?![\w-]|\.\w)", re.IGNORECASE
    )
    for record in records:
        words = _words(record)
        if (
            record.get("submits") is not True
            and own.search(words)
            and not _ACTING.search(words)
        ):
            return record
    return None


def without_accounts(records: list[dict[str, object]]) -> list[dict[str, object]]:
    """``records`` without the controls that name an e-mail address: the rows of a
    list of accounts are never sign-in links (:func:`row` has already taken this
    login's own)."""
    return [record for record in records if not is_account(record)]
