"""A login's SITE: where a login with no sign-in URL may be typed (T-22231, T-23723).

``stealthy vault add amazon.ca`` stores a password entry that names only a
**site**. This module is the one home for what such an entry means; both sides
use it, the CLI to refuse a bad site before a passphrase is asked for and the
backend to decide where a password may go.

**The host gate, by kind of entry** (``login_flow.origin_allowed`` asks it, through
``in``). Both kinds are a plain list of hosts and an EXACT match, ``https`` and the
default port only; no login admits a host while it runs:

* an entry WITH a ``login_url``: the ``hosts`` it stores;
* an entry WITHOUT one: ``site`` and ``www.site`` always, plus the ``hosts`` it records
  (:func:`hosts_of`). **Where the hosts come from is a person.** ``stealthy vault add
  SITE`` walks to the site's sign-in form while that person is at the terminal, writes
  down the hosts the sign-in used and prints them (:class:`DiscoveryHosts` is that
  walk's gate; nothing is typed on it); ``stealthy login pin LABEL`` does the same for
  a login that already exists, and ``stealthy login edit LABEL --host HOST`` names a
  host by hand. An entry written before hosts were recorded has none: it is typed on
  ``site`` and ``www.site`` only, until one of those commands records more.

**Why no host joins at login.** An earlier rule let a subdomain of the site join the
gate DURING a login, when a server redirect from the gate sent the browser there and
nothing in the request looked like an address. That is a filter on what it can read, not
a proof: it cannot see an open redirector ON the site whose target is opaque (``%u`` or
base64 encodings, an opaque id, a target kept in the session, a path segment, a
redirector on an already-admitted subdomain), and ``attacker.medium.com`` is a subdomain
of ``medium.com`` that someone else owns. The login now has no such rule: a host not
recorded is refused, whatever sent the browser there, and the refusal names the command
that records it (``stealthy login edit LABEL --host ...``), for a person to run. The one
moment a host can be learned is a person's: :class:`DiscoveryHosts` reads the sign-in's
pages with nothing typed, and the person who sees the hosts it printed is the trust. A
site whose subdomains users own (a blogging or hosting platform) can still have a
sign-in host that is someone else's, so look at what ``add`` printed.

**Why some sites are refused.** Every name directly under a *public suffix* (``co.uk``,
``github.io``) belongs to a different owner, so a site that IS one would let a
stranger's page receive the password. :mod:`public_suffix` (the vendored Public Suffix
List) says which; one label and an IP address are refused as well. For such a site give
a sign-in URL: the entry then keeps the exact-host rule.

**What an entry is called.** :func:`default_label` takes the name left of the public
suffix, subdomains dropped: ``amazon.ca`` and ``www.amazon.ca`` are ``amazon``,
``accounts.google.com`` is ``google``, ``bbc.co.uk`` is ``bbc``.

``www.`` is the same word everywhere here: a site, a URL's host and a bare word are
stored without it, and the gate always holds both spellings.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import NamedTuple, cast

from stealth_chrome_devtools_mcp.embedded import public_suffix

#: A bare lower-case host name: labels of a-z, 0-9 and '-', no scheme, port or path.
HOST_RE = re.compile(
    r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)

_WWW = "www."
_HTTPS_PORT = 443
_MIN_LABELS = 2
SITE_RULE = (
    "a site is a bare host name such as amazon.ca (no scheme, path, port, "
    "credentials or wildcard); to sign in at one page, give its https:// URL"
)


class SiteError(ValueError):
    """What the person typed cannot be a site, a sign-in URL or a label."""


def site_problem(site: object) -> str | None:
    """Why *site* cannot be a login's site when it has no sign-in URL, else ``None``.

    ``www.`` is dropped first, here and nowhere else: every user of a site (the gate,
    the entry's hosts, the walk) drops it, so the public-suffix judgement must be of the
    name they use (``www.github.io`` is ``github.io``, which belongs to no one)."""
    if not isinstance(site, str):
        return SITE_RULE
    site = site.removeprefix(_WWW)
    if not HOST_RE.fullmatch(site):
        return SITE_RULE
    labels = site.split(".")
    if len(labels) < _MIN_LABELS:
        return f"{site!r} has one label; a site has at least two (amazon.ca)"
    if labels[-1].isdigit():
        return f"{site!r} is an IP address; give its sign-in URL instead"
    if public_suffix.registrable(site) is None:
        return (
            f"{site} is a public suffix, where every name under it belongs to someone "
            "else, so a password could not be limited to it; give the site's own host "
            "(you.github.io) or a sign-in URL (--login-url)"
        )
    return None


def host_in_site(host: str, site: str) -> bool:
    """Whether *host* is *site* or a subdomain of it, on a dot boundary."""
    return host == site or host.endswith("." + site)


def https_host(url: str) -> str | None:
    """The host of an ``https`` URL (default port, no userinfo), else ``None``."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or port not in (None, _HTTPS_PORT):
        return None
    if parts.username is not None or parts.password is not None:
        return None
    return parts.hostname


#: A host name safe to put in a command a person is told to run: no character a shell
#: reads as anything but a name.
SAFE_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")
#: What :func:`allow_command` writes for a host that is not known yet.
ANY_HOST = "HOST"


def allow_command(label: str, hosts: list[str], host: str) -> str:
    """The ONE command a person runs to let a login be typed on ``host`` as well as
    where it may be now, for everything that prints one (a refusal, ``vault add``,
    ``login pin``). ``--host`` REPLACES the allowed hosts, so the current ones are named
    too (a site-only login's are its site, ``www.`` and what a person recorded). Every
    piece is checked shell-safe first (:data:`SAFE_HOST`; a label is a vault label): a
    page that is not gets the bare command, which a person completes at a terminal.
    ``host`` may be :data:`ANY_HOST`: the same additive form, for a host to be named."""
    named = f"stealthy login edit {label or 'LABEL'}"
    allowed = hosts if host == ANY_HOST else [*hosts, host]
    if not all(SAFE_HOST.fullmatch(name) for name in allowed):
        return named
    names = " ".join(f"--host {name}" for name in dict.fromkeys([*hosts, host]))
    return f"{named} {names}"


def default_hosts(site: str) -> list[str]:
    """``[site, www.site]``: where a site-only login may always be typed."""
    base = site.removeprefix(_WWW)
    return [base, _WWW + base]


def hosts_problem(hosts: object) -> str | None:
    """Why *hosts* cannot be the ``hosts`` a site-only entry records, else ``None``: a
    non-empty list of bare lower-case host names (no scheme, port, path or wildcard)."""
    if (
        not isinstance(hosts, list)
        or not hosts
        or not all(isinstance(h, str) and HOST_RE.fullmatch(h) for h in hosts)
    ):
        return (
            "hosts must be a non-empty list of bare lowercase hostnames "
            "(no scheme, port, path or wildcard)"
        )
    return None


def hosts_of(entry: dict[str, object]) -> list[str]:
    """The hosts a password entry's secrets may be typed on (see the module doc).

    A site that :func:`site_problem` refuses raises :class:`SiteError`: the CLI
    never stores one, so it can only come from a vault file edited by hand, and a
    gate made of it (``com``) would let a password go anywhere under it."""
    if entry.get("login_url") is not None:
        return [str(host) for host in cast("list[object]", entry["hosts"])]
    why = site_problem(entry.get("site"))
    if why:
        raise SiteError(why)
    recorded = entry.get("hosts")
    named = [str(h) for h in recorded] if isinstance(recorded, list) else []
    return list(dict.fromkeys([*default_hosts(str(entry["site"])), *named]))


class DiscoveryHosts(list[str]):
    """The gate of a walk to a site's sign-in form with a person at the terminal
    (``stealthy vault add`` and ``login pin``), where NOTHING IS TYPED.

    ``host in gate`` is true for the site and every subdomain of it, so the walk can go
    where the site's own sign-in goes; the list itself holds ``site`` and ``www.site``.
    ``login_flow`` tells it where the page is (:meth:`land`) and it keeps each https
    host of the site the walk read, in order (:attr:`seen`): those are the hosts that
    get recorded, and the person is shown them. A host the entry could not store
    (Chrome keeps ``_``; :data:`HOST_RE` does not) is kept apart (:attr:`unrecordable`)
    so the person is told, and it is never in ``seen``. A login never uses this gate."""

    def __init__(self, site: str) -> None:
        base = site.removeprefix(_WWW)
        super().__init__(default_hosts(base))
        self.site = base
        self.seen: list[str] = []
        self.unrecordable: list[str] = []

    def __contains__(self, host: object) -> bool:
        return isinstance(host, str) and host_in_site(host, self.site)

    def land(self, url: str) -> None:
        """Note the page the tab is on: an ``https`` host of the site is kept, or, when
        it is not a name an entry can store, noted as :attr:`unrecordable`."""
        host = https_host(url)
        if host is None or host not in self:
            return
        kept = self.seen if HOST_RE.fullmatch(host) else self.unrecordable
        if host not in kept:
            kept.append(host)


def gate_text(
    site: str, hosts: list[str] | None = None, page: str | None = None
) -> str:
    """One sentence for a person: where a login may be typed (``hosts`` when the
    entry's are known, else the site and ``www.``) and, when it has one, the host of its
    sign-in page (``page``)."""
    where = hosts or default_hosts(site)
    text = "it may be typed on " + ", ".join(f"https://{h}/" for h in where) + " only"
    return f"{text}; its sign-in page is on https://{page}/" if page else text


def default_label(host: str) -> str:
    """The label a login for *host* gets when none is given (see the module doc).

    Raises :class:`SiteError` for a host with no name to use (an IP address, a public
    suffix)."""
    bare = host.removeprefix(_WWW)
    if bare.split(".")[-1].isdigit():
        raise SiteError(f"{host!r} is an IP address and has no name to use")
    named = public_suffix.label(bare)
    if named is None:
        raise SiteError(f"{host!r} is a public suffix and has no name to use")
    return named


class Target(NamedTuple):
    """What the first word of ``vault add`` was: exactly one of the three is set."""

    label: str | None = None
    site: str | None = None
    login_url: str | None = None


def parse_target(word: str) -> Target:
    """Read ``vault add``'s first word: a URL (it holds ``://``) is the sign-in page,
    a word with a dot is a site (lower-cased, a bare host), anything else is a label.

    ``www.`` is dropped from the site either way (the gate holds both spellings). The
    URL's scheme and credentials are judged by ``vault_store.problem``, which owns that
    rule; here only its host is taken. A label is returned as typed: ``vault_store``
    judges it too. Raises :class:`SiteError` for a site that cannot be one."""
    if "://" in word:
        try:
            host = urllib.parse.urlsplit(word).hostname
        except ValueError as exc:
            raise SiteError(f"{word!r} is not a URL ({exc})") from None
        if not host:
            raise SiteError(f"{word!r} names no host")
        return Target(login_url=word, site=host.removeprefix(_WWW))
    if "." not in word:
        return Target(label=word)
    site = word.lower().removeprefix(_WWW)
    problem = site_problem(site)
    if problem:
        raise SiteError(problem)
    return Target(site=site)
