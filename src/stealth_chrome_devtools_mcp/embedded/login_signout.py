"""What a sign-out control looks like, in the records ``login_form.link_records`` reads
(T-24029: moved out of ``login_form``, which is at its line cap).

A page that has one is a signed-in page. ``login_form.rank_links`` never follows a
control by its words saying so (it scores them 0; a link to a logout path whose words
say "account" is still ranked by those words), and ``login_form.offers_sign_in`` and
``login_home`` ask whether a page has one. A leaf:
stdlib only, no page content is read here (the caller hands it the records).
"""

from __future__ import annotations

import re
import urllib.parse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

#: Never a way in: leaving, or signing in elsewhere (a button for another provider).
#: Whole words: "Design Outlet" and "Catalog Outlet" hold "sign out" and "log out".
SIGN_OUT = (
    r"\b(?:sign[\s-]?out|log[\s-]?out|d[ée]connexion|cerrar sesi[oó]n|abmelden)\b"
)
SIGNING_OUT = re.compile(SIGN_OUT, re.IGNORECASE)

#: A sign-out CONTROL names itself in a few words; a sentence that mentions logging out
#: is content (a comment, an article), whoever made it a link.
_CONTROL_WORDS = 32
_LOGOUT_PATH = re.compile(
    r"/(sign[-_]?out|log[-_]?out|logoff|d[ée]connexion|signoff)(?![a-z0-9])",
    re.IGNORECASE,
)


def _says_sign_out(record: dict[str, object]) -> bool:
    """Whether the control's own words are a sign-out in a few of them."""
    return any(
        len(words) <= _CONTROL_WORDS and SIGNING_OUT.search(words)
        for words in (str(record.get(f) or "") for f in ("text", "label", "title"))
    )


def _signs_out(
    record: dict[str, object], allowed: Callable[[str], bool] | None
) -> bool:
    href = str(record.get("href") or "")
    try:
        parts = urllib.parse.urlsplit(href)
    except ValueError:  # ``http://[``: a page can write any href; not a sign-out
        return False
    scheme = parts.scheme.lower()
    if scheme in ("http", "https"):
        on_logout_path = bool(_LOGOUT_PATH.search(parts.path))
        if allowed is not None and not allowed(href):
            # Not THIS site's way out by its words alone: its logout PATH ends the
            # session wherever it is (the single sign-on host the site hands its
            # sessions to), but anyone can link to /logout on any host, so the
            # control must also SAY so in a few words.
            return on_logout_path and _says_sign_out(record)
        if on_logout_path:
            return True
    elif scheme and scheme != "javascript":  # mailto:, tel:, data: ...
        return False
    # A button, an empty or "#" or javascript: href, or a page of the site that is not
    # a logout path: it is what it SAYS, in a few words.
    return _says_sign_out(record)


def is_control(record: dict[str, object]) -> bool:
    """Whether the record names itself in a few words (every words field it has is
    short): a button or a menu entry, not a sentence of content that mentions it."""
    fields = [str(record.get(f) or "") for f in ("text", "label", "title")]
    return any(fields) and all(len(words) <= _CONTROL_WORDS for words in fields)


def has_sign_out(
    records: list[dict[str, object]], allowed: Callable[[str], bool] | None = None
) -> bool:
    """Whether the page has a sign-out control, the mark of a signed-in page: a link or
    a button that says so in a few words, or an anchor to a logout path. Words in a
    longer text are content (a comment saying "log out" is not one), and an anchor
    must lead where ``allowed`` (the login's own hosts) says, when it is given."""
    return any(_signs_out(record, allowed) for record in records)
