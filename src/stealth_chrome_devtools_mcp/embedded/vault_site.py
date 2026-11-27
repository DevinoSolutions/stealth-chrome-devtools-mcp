"""A login's SITE: where a login with no sign-in URL may be typed (T-22231).

``stealthy vault add amazon.ca`` stores a password entry that names only a
**site**. This module is the one home for what such an entry means; both sides
use it, the CLI to refuse a bad site before a passphrase is asked for and the
backend to decide where a password may go.

**The host gate, by kind of entry** (``login_flow.origin_allowed`` asks it, through
``in``):

* an entry WITH a ``login_url`` is unchanged: the hosts it stores, an exact match;
* an entry WITHOUT one may be typed on ``https`` pages of the site's host or any
  subdomain of it, matched on a dot boundary (:func:`host_in_site`): ``www.amazon.ca``
  yes, ``evilamazon.ca`` and ``amazon.ca.evil.com`` no. :class:`SiteHosts` is that
  rule dressed as the ``hosts`` list every login function already takes, so there is
  no second matcher.

**Why some sites are refused.** Every subdomain of a *public suffix* (``co.uk``) or a
shared-hosting parent (``github.io``) belongs to a different owner, so "this site and
its subdomains" would let a stranger's page receive the password. No public-suffix
library is a dependency, so :data:`SUFFIXES` is a short, explicit, PARTIAL list of the
common ones, and a site under a suffix it lacks is accepted. A site with fewer than two
labels, and an IP address, are refused as well. For such a site give a sign-in URL: the
entry then keeps the exact-host rule.

**What an entry is called.** :func:`default_label` takes the name left of the
public suffix, subdomains dropped: ``amazon.ca`` and ``www.amazon.ca`` are ``amazon``,
``accounts.google.com`` is ``google``, ``bbc.co.uk`` is ``bbc``.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import NamedTuple, cast

#: A bare lower-case host name: labels of a-z, 0-9 and '-', no scheme, port or path.
HOST_RE = re.compile(
    r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)

#: Public suffixes of more than one label, and shared-hosting parents whose
#: subdomains belong to different owners. PARTIAL on purpose (see the module doc).
SUFFIXES = frozenset(
    {
        # country second levels
        "co.uk", "org.uk", "me.uk", "ltd.uk", "plc.uk", "net.uk", "ac.uk", "gov.uk",
        "sch.uk", "com.au", "net.au", "org.au", "edu.au", "gov.au", "id.au",
        "co.jp", "ne.jp", "or.jp", "ac.jp", "go.jp", "co.nz", "org.nz", "net.nz",
        "ac.nz", "govt.nz", "co.za", "org.za", "com.br", "net.br", "org.br",
        "com.cn", "net.cn", "org.cn", "gov.cn", "com.mx", "com.ar", "com.tr",
        "com.sg", "com.hk", "com.tw", "com.my", "com.ph", "com.vn", "com.ua",
        "co.in", "net.in", "org.in", "ac.in", "gov.in", "co.kr", "or.kr", "co.il",
        "co.id", "co.th",
        # Canadian provinces and territories
        "ab.ca", "bc.ca", "mb.ca", "nb.ca", "nl.ca", "ns.ca", "nt.ca", "nu.ca",
        "on.ca", "pe.ca", "qc.ca", "sk.ca", "yk.ca",
        # shared hosting: every subdomain is someone else's
        "github.io", "githubusercontent.com", "gitlab.io", "herokuapp.com",
        "vercel.app", "netlify.app", "pages.dev", "workers.dev", "blogspot.com",
        "wordpress.com", "tumblr.com", "web.app", "firebaseapp.com",
        "azurewebsites.net", "azureedge.net", "azurestaticapps.net",
        "cloudfront.net", "appspot.com", "run.app", "cloudfunctions.net",
        "amazonaws.com", "s3.amazonaws.com", "onrender.com", "fly.dev",
        "railway.app", "repl.co", "glitch.me", "surge.sh", "now.sh", "ngrok.io",
        "ngrok-free.app", "trycloudflare.com", "duckdns.org", "myshopify.com",
        "wixsite.com", "weebly.com", "pythonanywhere.com", "notion.site",
    }
)  # fmt: skip

_WWW = "www."
SITE_RULE = (
    "a site is a bare host name such as amazon.ca (no scheme, path, port, "
    "credentials or wildcard); to sign in at one page, give its https:// URL"
)


class SiteError(ValueError):
    """What the person typed cannot be a site, a sign-in URL or a label."""


def site_problem(site: object) -> str | None:
    """Why *site* cannot be a login's site when it has no sign-in URL, else ``None``."""
    if not isinstance(site, str) or not HOST_RE.fullmatch(site):
        return SITE_RULE
    labels = site.split(".")
    if len(labels) < 2:  # noqa: PLR2004  PERMANENT(a host with one label is a top-level name, not a site)
        return f"{site!r} has one label; a site has at least two (amazon.ca)"
    if labels[-1].isdigit():
        return f"{site!r} is an IP address; give its sign-in URL instead"
    if site in SUFFIXES:
        return (
            f"{site} is a public suffix or a shared-hosting domain, where every "
            "subdomain belongs to someone else, so a password could not be limited "
            "to it; give the site's own host (you.github.io) or a sign-in URL "
            "(--login-url)"
        )
    return None


def host_in_site(host: str, site: str) -> bool:
    """Whether *host* is *site* or a subdomain of it, on a dot boundary."""
    return host == site or host.endswith("." + site)


class SiteHosts(list[str]):
    """``[site]`` that also contains every subdomain of it (``host in hosts``).

    Passed wherever the login code takes the list of hosts an entry may be typed on,
    for an entry with no sign-in URL: ``origin_allowed`` still adds https and the
    default port, ``login_evidence.urls_for`` still reads the cookies of the site."""

    def __init__(self, site: str) -> None:
        super().__init__([site])
        self.site = site

    def __contains__(self, host: object) -> bool:
        return isinstance(host, str) and host_in_site(host, self.site)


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
    return SiteHosts(str(entry["site"]))


def default_label(host: str) -> str:
    """The label a login for *host* gets when none is given (see the module doc).

    Raises :class:`SiteError` for a host with no name to use (an IP address)."""
    labels = host.removeprefix(_WWW).split(".")
    if labels[-1].isdigit():
        raise SiteError(f"{host!r} is an IP address and has no name to use")
    for start in range(len(labels)):
        if ".".join(labels[start:]) in SUFFIXES:
            return labels[start - 1] if start else labels[0]
    return labels[-2] if len(labels) > 1 else labels[0]


class Target(NamedTuple):
    """What the first word of ``vault add`` was: exactly one of the three is set."""

    label: str | None = None
    site: str | None = None
    login_url: str | None = None


def parse_target(word: str) -> Target:
    """Read ``vault add``'s first word: a URL (it holds ``://``) is the sign-in page,
    a word with a dot is a site (lower-cased, a bare host), anything else is a label.

    The URL's scheme and credentials are judged by ``vault_store.problem``, which
    owns that rule; here only its host is taken (``www.`` dropped) as the site. A
    label is returned as typed: ``vault_store`` judges it too. Raises
    :class:`SiteError` for a site that cannot be one."""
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
    site = word.lower()
    problem = site_problem(site)
    if problem:
        raise SiteError(problem)
    return Target(site=site)
