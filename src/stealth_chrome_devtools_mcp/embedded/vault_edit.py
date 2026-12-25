"""THE one home for what a login's fields MEAN when one is built or changed.

Three callers, one set of rules: ``stealthy login add`` and ``stealthy login edit``
(the CLI, with the passphrase), the backend's passphrase-less writes
(``vault_store.add_entry`` and ``vault_store.edit_entry``, behind the vault routes and
the ``add_login`` and ``edit_login`` tools), and nothing else. Before this module the
CLI held them as ``args``-reading functions, which a tool call could not use, and a
second copy of them beside the tools would have been the defect this repo's fourth
convention names.

A leaf: the standard library and :mod:`vault_site` only, so ``vault_store`` can import
it. It never reads or writes the vault, never returns a secret and never puts one in a
message: an error says WHICH field and WHY, never what the value was.

**What an edit may change** (:data:`PASSWORD_FIELDS`, :data:`PROVIDER_FIELDS`), and the
one pseudo-field ``unfreeze``, which clears a login that was rejected once:

* a password login: ``site``, ``login_url``, ``home_url`` (``""`` clears it), ``hosts``
  (REPLACES the recorded ones), ``username``, ``show_username``, ``password``;
* a provider login: ``via`` (a password login to sign in through), or ``provider`` and
  ``account`` (the browser is signed in at the provider already: no password is stored),
  and ``allow_consent`` and, for the second, ``login_url``. Naming one way to sign in
  drops the other (:func:`apply_changes`). It holds no secret and no username.

The kind decides, and a field of the other kind is refused by name. A change to a login
that names only its site follows ``login edit``'s rule: a page (``login_url``) makes it
a login with a sign-in page, typed on that page's host unless ``hosts`` names them;
``hosts`` or a new ``site`` rebuild the recorded hosts from the site and its ``www.``
plus the ones named (:func:`apply_changes`).
"""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import vault_site

if TYPE_CHECKING:
    from collections.abc import Iterable

#: What an edit may change in a password login / a provider login.
PASSWORD_FIELDS = frozenset(
    ("site", "login_url", "home_url", "hosts", "username", "show_username", "password")
)
PROVIDER_FIELDS = frozenset(("via", "allow_consent", "provider", "account"))
#: ``unfreeze``: clear ``frozen`` on a password login (a provider is never frozen).
UNFREEZE = "unfreeze"
ALL_FIELDS = PASSWORD_FIELDS | PROVIDER_FIELDS | {UNFREEZE}
#: What the backend takes without the passphrase (``vault_store.edit_entry``). Not
#: ``site`` and not ``show_username``: the first would move where a stored password is
#: typed to whatever the caller names, the second would show the caller a username it
#: did not write. A person with the passphrase changes both.
BACKEND_FIELDS = ALL_FIELDS - {"site", "show_username"}


class EditError(ValueError):
    """A change that cannot be made. The message never carries a value; ``fields`` are
    the names of the ones that do not fit and ``kind`` the kind of the login."""

    def __init__(
        self, message: str, fields: tuple[str, ...] = (), kind: str | None = None
    ) -> None:
        super().__init__(message)
        self.fields = fields
        self.kind = kind


def check_kind(entry: dict[str, object], fields: Iterable[str]) -> None:
    """Refuse, by name, a field of the other kind, or one that is not a field. Called
    before anything is asked for (a person is not made to type a password a provider
    login cannot take) and again by :func:`apply_changes`."""
    provider = entry.get("kind") == "provider"
    names = set(fields)
    unknown = sorted(names - ALL_FIELDS)
    if unknown:
        raise EditError(
            f"{', '.join(unknown)}: not something a login's edit changes",
            tuple(unknown),
        )
    # a sign-in page is a provider-and-account login's own (where its button is); one
    # that signs in through another (``via``) has none
    kept = {"site"} if "via" in entry else {"site", "login_url"}
    wrong = PASSWORD_FIELDS - kept if provider else PROVIDER_FIELDS
    stray = sorted(names & wrong)
    if stray:
        kind = "provider" if provider else "password"
        raise EditError(
            f"{', '.join(stray)} do not apply to a {kind} login", tuple(stray), kind
        )


def new_password_entry(  # noqa: PLR0913  PERMANENT(an entry's fields are its signature; callers pass them by keyword)
    site: str,
    username: str,
    password: str,
    *,
    login_url: str | None = None,
    hosts: list[str] | None = None,
    home_url: str | None = None,
    show_username: bool = False,
) -> dict[str, object]:
    """The plain password login ``add`` builds. Its ``hosts`` are the ones named, else
    the sign-in page's host, else (a login that names only its site) the site and
    ``www.``; the ones a walk of the site's sign-in found are the ones named."""
    entry: dict[str, object] = {"kind": "password", "site": site}
    named = [h.lower() for h in hosts or ()]
    if login_url:
        host = urllib.parse.urlsplit(login_url).hostname
        entry["login_url"] = login_url
        entry["hosts"] = named or ([host] if host else [])
    else:
        entry["hosts"] = named or vault_site.default_hosts(site)
    if home_url:
        entry["home_url"] = home_url
    entry.update(
        {
            "username": username,
            "password": password,
            "show_username": show_username,
            "frozen": None,
        }
    )
    return entry


def new_provider_entry(
    site: str,
    provider: str,
    account: str,
    *,
    login_url: str | None = None,
    allow_consent: bool = False,
) -> dict[str, object]:
    """The provider login ``add`` builds for a browser that is signed in at the provider
    already: the site, the provider, the account to pick, and no secret."""
    entry: dict[str, object] = {
        "kind": "provider",
        "site": site,
        "provider": provider,
        "account": account,
        "allow_consent": allow_consent,
    }
    if login_url:
        entry["login_url"] = login_url
    return entry


def apply_changes(entry: dict[str, object], changes: dict[str, object]) -> None:
    """Change *entry* in place as ``login edit`` always has. A value of ``None`` is
    "not given". Raises :class:`EditError` for a field of the other kind or a field that
    is not one. Whether the result is a valid vault entry is ``vault_store.validate``'s
    question, asked by whoever writes it."""
    provider = entry.get("kind") == "provider"
    given = {field: value for field, value in changes.items() if value is not None}
    check_kind(entry, given)
    old_site = (
        entry.get("site") if not provider and entry.get("login_url") is None else None
    )
    for field in ("site", "login_url", "username", "show_username", "via"):
        if field in given:
            entry[field] = given[field]
    if provider:
        _switch_way_in(entry, given)
    if "allow_consent" in given:
        entry["allow_consent"] = given["allow_consent"]
    if "hosts" in given:
        entry["hosts"] = _names(given["hosts"])
    _apply_hosts(entry, given, old_site)
    if "home_url" in given:
        if given["home_url"]:
            entry["home_url"] = given["home_url"]
        else:
            entry.pop("home_url", None)
    if "password" in given:
        entry["password"] = given["password"]
    if given.get(UNFREEZE) and not provider:
        entry["frozen"] = None


def _switch_way_in(entry: dict[str, object], given: dict[str, object]) -> None:
    """A provider login signs in through ``via`` OR through ``provider`` and
    ``account``, never both: naming one way drops the other (with its sign-in page,
    which only the account way has), and ``vault_store.validate`` asks for what the
    new way needs."""
    if "via" in given:
        for field in ("provider", "account", "login_url"):
            entry.pop(field, None)
    for field in ("provider", "account"):
        if field in given:
            entry[field] = given[field]
            entry.pop("via", None)


def _names(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise EditError("hosts must be a list of host names")
    return [str(host).lower() for host in value]


def _apply_hosts(
    entry: dict[str, object], given: dict[str, object], old_site: object
) -> None:
    """``hosts``, ``login_url`` and ``site`` for a login that names only its site
    (*old_site*: its site before the change, ``None`` for any other login, which keeps
    the exact-host rule it always had). ``hosts`` REPLACES what was recorded, and the
    site and ``www.`` are always allowed as well; a new ``site`` forgets what was
    recorded for the old one."""
    if old_site is None:
        return
    if given.get("login_url"):
        if not given.get("hosts"):
            entry["hosts"] = [urllib.parse.urlsplit(str(given["login_url"])).hostname]
        return
    if given.get("hosts") or (given.get("site") and given["site"] != old_site):
        named = _names(given.get("hosts") or ())
        entry["hosts"] = list(
            dict.fromkeys([*vault_site.default_hosts(str(entry["site"])), *named])
        )
