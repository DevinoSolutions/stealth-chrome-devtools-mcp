"""Is this control a way to JOIN a site, not to enter it (2026-12-23).

``login_form.rank_links`` orders the links and buttons of a page by how much they look
like "sign in". Newegg's partner home page offers no sign-in link, only "CREATE A NEWEGG
ACCOUNT" (``/register``), and that scored on the word "account" alone: the penalty for a
join named "create account" and "create an account", not "create a Newegg account", and
the walk followed it to the register page.

The rule is one: a control whose words (text, ``aria-label``, ``title``) say it creates
an account, registers or joins is never a way to a sign-in form UNLESS the same words
also say "sign in" (``Sign in or create an account`` is one link to both, so it is only
less likely); and an anchor whose PATH is a registration page is the same (the query
names where to return to, not what the page is). The words are those of the languages
``login_form`` already reads (English, French, Spanish, Portuguese, German, Italian,
Dutch). A leaf: stdlib only.

The same words tell ``login_identifier`` that a lone field is a newsletter, sign-up or
password-reset box (``forgot``, ``reset``, ``recover`` and their kin are in the list).
"""

from __future__ import annotations

import re
import urllib.parse

#: Up to three words between the verb and the noun ("create a Newegg account",
#: "créer votre compte client" has them after, which the noun's own ``\w*`` takes).
_GAP = r"(?:\w+\W+){0,3}?"

#: Words that say "make an account" or "join", or that the person has lost the way in
#: ("forgot", "reset", "recover"), whole words, in a few languages. The verb is required
#: for "open"/"get" ("Open account menu" is a menu, not a registration).
_JOIN_WORDS = (
    r"\bsign[\s-]?up\b|\breg[ií]st\w*|\bjoin\b|"
    r"\bcreate\W+" + _GAP + r"account|\bnew\W+account|"
    r"\b(?:open|get)\W+(?:an?|your|my)\W+(?:\w+\W+)?account|\bfree\W+account|"
    r"\binscri\w*|s'inscrire|\bcr[ée](?:er|ez)\W+" + _GAP + r"compte\b|"
    r"\bnouveau\W+compte\b|"
    r"\bouvrir\W+(?:un|mon|votre)\W+compte\b|"
    r"\bcrea(?:r|te)?\W+" + _GAP + r"cuenta\b|\bnueva\W+cuenta\b|"
    r"\babrir\W+(?:una|mi|tu)\W+cuenta\b|"
    r"\bkonto\W+(?:erstellen|anlegen|er[öo]ffnen)|\bneues\W+konto|"
    r"\berstell\w*\W+" + _GAP + r"konto\b|"
    r"\bcri(?:ar|e)\W+" + _GAP + r"conta\b|\bnova\W+conta\b|\bcadastr\w*|"
    r"\babrir\W+(?:uma|minha)\W+conta\b|"
    r"\bcrea(?:re)?\W+" + _GAP + r"account|\bnuovo\W+account|"
    r"\baccount\W+aanmaken|\bmaak\W+" + _GAP + r"account|\bnieuw\W+account"
)

#: Words that say the control is NOT a way in at all, whatever else it says: a
#: newsletter or subscription, or the person has lost the way in ("forgot", "reset",
#: "recover"). Unlike a join word they are never outweighed by a "sign in" beside them
#: ("Log in or sign up" is a way in; "Reset my password" is not, whatever else the field
#: calls itself).
_LOST_WORDS = (
    r"\bsubscribe\b|newsletter|\bforgot|"
    r"\breset\b|\brecover\w*|\br[ée]cup[ée]r\w*|\brecuper\w*|\br[ée]initialis\w*|"
    r"\boubli\w*|\bolvid\w*|\bvergessen|\bzur[üu]cksetzen|\besquec\w*|"
    r"\bredefin\w*|\bdimentic\w*|\bvergeten"
)

_WORDS = re.compile(_JOIN_WORDS + "|" + _LOST_WORDS, re.IGNORECASE)

#: A path segment that is a registration page, or ``account/create`` and its kin.
_PATH = re.compile(
    r"(?:^|/)(?:register|registration|registrar|registrieren|registrati|registreren|"
    r"signup|sign[-_]up|join|create[-_]?account|new[-_]?account|inscription|"
    r"s-inscrire|cadastr\w*|crear[-_]cuenta|creer[-_]compte|konto[-_]erstellen)"
    r"(?:[/\-_.]|$)|accounts?/(?:create|new|register|signup|sign[-_]up)(?:[/\-_.]|$)",
    re.IGNORECASE,
)


#: The two patterns above as text, for the page-side script of ``login_identifier``
#: (its regular expressions are these, so the page and the link ranking agree).
WORDS = _WORDS.pattern
JOIN = _JOIN_WORDS
LOST = _LOST_WORDS
PATH = _PATH.pattern


def says_join(words: str) -> bool:
    """Whether ``words`` (a control's text, label and title) say it creates an account,
    registers or joins."""
    return _WORDS.search(words) is not None


def path_of(href: str) -> str:
    """The path of the anchor target ``href``, or ``""`` when it cannot be read."""
    try:
        return urllib.parse.urlsplit(href).path
    except ValueError:
        return ""


def leads_to_join(href: str) -> bool:
    """Whether the PATH of the anchor target ``href`` is a registration page."""
    return _PATH.search(path_of(href)) is not None


__all__ = ["JOIN", "LOST", "PATH", "WORDS", "leads_to_join", "path_of", "says_join"]
