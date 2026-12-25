"""The providers a login can sign in through WITHOUT a password in the vault.

A provider login that names ``provider`` and ``account`` (``vault_store``) stores no
secret: it says that the browser's profile is ALREADY signed in at the provider (a
person did that by hand, once) and which of that provider's accounts to pick. This
module is the one home for what such a provider IS: where its own pages are, how a
site's button for it reads, and how its account chooser, sign-in, re-authentication
and consent pages look. :mod:`login_provider_account` drives a login with it;
:mod:`vault_store` and the CLI ask it which names and accounts are valid.

**Only Google is read** (:data:`PROVIDERS`). The chooser and consent markup of any other
provider has not been looked at, so none is accepted: a name that is not here is refused
when a login is added (:func:`provider_problem`), never stored and answered "not
supported" at login time. A provider is DATA (a :class:`Provider`), so adding one is a
row here and a bed fixture, not a second flow.

**What production trusts.** A page is the provider's only when its ORIGIN (scheme, host
and port, as the browser reports the page's URL) is exactly one of the provider's
:attr:`Provider.origins`: ``https://accounts.google.com`` and nothing else, not a
sibling host, not another port, not ``http``, not a longer name that merely starts or
ends with it (:func:`owns`). Nothing is ever typed on a provider's page; the login only
presses an account in its chooser and, when the entry allows it, a consent button on a
page whose path is the provider's consent screen (:attr:`Provider.consent_page`). The
test suite registers a fixture provider by putting a row in :data:`PROVIDERS` for the
length of one test (``monkeypatch.setitem``); no code here or anywhere adds one, so a
vault cannot name a provider the running release does not carry.

A leaf: the standard library only. No secret and no page content.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import NamedTuple

_HTTPS, _HTTP = ("https", 443), ("http", 80)
_ACCOUNT_MAX = 254
_ACCOUNT_OK = re.compile(r"[^\s\x00-\x1f\x7f]+")
#: The shape of an OAuth error code (RFC 6749 4.1.2.1: ``access_denied``).
_ERROR_CODE = re.compile(r"[a-z][a-z_]{0,39}")


#: An email address, the way every provider this release reads shows an account.
_EMAIL = r"[^\s@<>()\[\]\"',;:]+@[^\s@<>()\[\]\"',;:]+\.[A-Za-z]{2,}"


class Provider(NamedTuple):
    """One provider's data: all a login needs to read its pages."""

    #: What a person reads ("Google").
    name: str
    #: The exact origins of its own sign-in pages (``scheme://host[:port]``).
    origins: tuple[str, ...]
    #: Matches the words of a site's control that signs in WITH it ("Continue with
    #: Google"), read from the control's text, label or title.
    button: re.Pattern[str]
    #: The account chooser's rows: a CSS selector, and the attribute that holds the
    #: account each shows (the email or username a person picks by).
    account_selector: str
    account_attr: str
    #: A visible input here means nobody is signed in (the page asks who to sign in).
    identifier_selector: str
    #: A path here means the provider wants the person to prove themselves again.
    reauth_path: re.Pattern[str]
    #: The PATH of the provider's own consent screen (the browser's URL, never page
    #: text): a consent button is pressed only on a page of the provider's origin whose
    #: path matches this, so a "Continue" on any other page of it is never pressed.
    consent_page: re.Pattern[str]
    #: The words of that screen's button that lets the sign-in go on.
    consent: re.Pattern[str]
    #: The words a chooser row says when its account is listed but no longer signed in.
    signed_out: re.Pattern[str]
    #: What an account looks like in the VISIBLE WORDS of any other page of the
    #: provider (a consent screen names the account it is for): a regular expression
    #: whose source means the same in Python and in the page. Only what matches leaves
    #: the page, and a page that shows a match that is not the entry's account is a
    #: page of another account.
    account_shape: str = _EMAIL


_GOOGLE_BUTTON = re.compile(
    r"\b(continue|sign[\s-]?in|log[\s-]?in|login)\s+(with|using|via)\s+google\b"
    r"|\b(continuer|se connecter|connexion|continuar|iniciar sesi[oó]n|anmelden|weiter)"
    r"\s+(avec|con|mit)\s+google\b",
    re.IGNORECASE,
)

#: provider key -> its data. Production holds exactly the rows written here.
PROVIDERS: dict[str, Provider] = {
    "google": Provider(
        name="Google",
        origins=("https://accounts.google.com",),
        button=_GOOGLE_BUTTON,
        account_selector="[data-identifier]",
        account_attr="data-identifier",
        identifier_selector=(
            "input[type=email], input#identifierId, input[name=identifier]"
        ),
        reauth_path=re.compile(r"/(challenge|reauth)(/|$)"),
        consent_page=re.compile(
            r"^/signin/oauth/(id|consent|legacy/consent)/?$", re.IGNORECASE
        ),
        consent=re.compile(
            r"^(continue|allow|accept|confirm|agree|yes)\b", re.IGNORECASE
        ),
        signed_out=re.compile(
            r"\b(signed out|d[ée]connect[ée]|sesi[óo]n cerrada|abgemeldet)\b",
            re.IGNORECASE,
        ),
    ),
}


def names() -> list[str]:
    """The provider keys a login may name, sorted."""
    return sorted(PROVIDERS)


def provider_problem(name: object) -> str | None:
    """Why *name* cannot be a login's ``provider``, else ``None``. The sentence names
    the providers that can."""
    if isinstance(name, str) and name in PROVIDERS:
        return None
    can = ", ".join(names())
    shown = f" ({name!r} is not one)" if isinstance(name, str) and name else ""
    return (
        f"provider must be one of: {can}{shown}; no other provider's sign-in pages "
        "have been looked at, so none is read yet"
    )


def account_problem(account: object) -> str | None:
    """Why *account* cannot be a login's ``account``, else ``None``: the email or
    username the provider's chooser shows, as one word (it is picked by, whole)."""
    if (
        not isinstance(account, str)
        or not account
        or len(account) > _ACCOUNT_MAX
        or not _ACCOUNT_OK.fullmatch(account)
    ):
        return (
            "account must be the email or username the provider shows for it, up to "
            f"{_ACCOUNT_MAX} characters and no spaces"
        )
    return None


def same_account(shown: str, wanted: str) -> bool:
    """Whether the account a page shows is the one an entry names: all of it, with no
    regard to case or the spaces around it (an email address has none inside)."""
    return shown.strip().casefold() == wanted.strip().casefold()


def origin_of(url: str) -> str | None:
    """``scheme://host[:port]`` of an http(s) *url* (the default port left out), else
    ``None``: a URL with user-info, no host, or a port that is not a number."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    default = _HTTPS[1] if parts.scheme == _HTTPS[0] else _HTTP[1]
    shown = "" if port in (None, default) else f":{port}"
    return f"{parts.scheme}://{parts.hostname}{shown}"


def owns(provider: Provider, url: str) -> bool:
    """Whether *url* is a page of *provider*'s own: its origin is exactly one of the
    provider's."""
    origin = origin_of(url)
    return origin is not None and origin in {
        origin_of(known) or known for known in provider.origins
    }


def oauth_error(url: str) -> str | None:
    """The OAuth error a page's address carries (``?error=access_denied``, in the query
    or the fragment: where a provider or a site sends a refusal back), else ``None``.
    The code when it is shaped like one, else ``""``: it is still an error, and words a
    page's address chose are not repeated."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    for source in (parts.query, parts.fragment):
        values = urllib.parse.parse_qs(source).get("error")
        if values:
            return values[0] if _ERROR_CODE.fullmatch(values[0]) else ""
    return None
