"""A login's SITE: where a login with no sign-in URL may be typed (T-22231).

``stealthy vault add amazon.ca`` stores a password entry that names only a
**site**. This module is the one home for what such an entry means; both sides
use it, the CLI to refuse a bad site before a passphrase is asked for and the
backend to decide where a password may go.

**The host gate, by kind of entry** (``login_flow.origin_allowed`` asks it, through
``in``):

* an entry WITH a ``login_url`` is unchanged: the hosts it stores, an exact match;
* an entry WITHOUT one starts with ``{site, www.site}`` (:class:`SiteHosts`) and
  nothing else, ``https`` and the default port only. A host joins it only by
  :meth:`SiteHosts.land`: the TOP frame arrived there, from a page already on the gate
  (a server redirect, or the page's own navigation), and the host is the site or a
  subdomain of it on a dot boundary. In a login that is read from the browser's own
  committed navigations (:meth:`SiteHosts.watch`, ``Page.frameNavigated``), every one
  in order: a page that was off the gate between two polls still ends the chain. So
  does a redirect hop that never commits (``Network.requestWillBeSent`` for the top
  document, with its ``redirectResponse``): ``medium.com`` -> ``/r/?url=evil.example``
  -> 302 -> ``attacker.medium.com`` passes through a host that is not the site, and the
  subdomain it ends on does not join.
  A link's target, scraped from a page, never adds
  one: ``attacker.medium.com`` is a subdomain of ``medium.com`` that someone else owns.
  ``evilamazon.ca`` and ``amazon.ca.evil.com`` are never the site.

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
from typing import TYPE_CHECKING, NamedTuple, cast

from stealth_chrome_devtools_mcp.embedded import public_suffix

if TYPE_CHECKING:
    from nodriver import Tab, cdp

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
    """Why *site* cannot be a login's site when it has no sign-in URL, else ``None``."""
    if not isinstance(site, str) or not HOST_RE.fullmatch(site):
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


def _https_host(url: str) -> str | None:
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


class SiteHosts(list[str]):
    """``[site, www.site]`` that grows only by :meth:`land` (``host in hosts``).

    Passed wherever the login code takes the list of hosts an entry may be typed on,
    for an entry with no sign-in URL: ``origin_allowed`` still adds https and the
    default port, ``login_evidence.urls_for`` still reads the cookies of every host on
    it. One instance is made per login, so what it learned dies with it."""

    def __init__(self, site: str) -> None:
        site = site.removeprefix(_WWW)
        super().__init__([site, _WWW + site])
        self.site = site
        self._from_gate = True
        self._committed = False
        self._left = False  # a hop of the navigation under way was off the site
        # the queries of the hops of this chain so far, as written and decoded once
        self._asked: list[str] = []

    async def watch(self, tab: Tab) -> None:
        """Take every committed navigation of ``tab``'s top frame, in order, as the
        only thing that can land a host (``Page.frameNavigated``): a poll samples the
        URL now and cannot see a page between two samples, so with this on, ``land``
        by itself (what the polls call) does nothing. Call before the first load."""
        from nodriver import cdp

        def committed(
            event: cdp.page.FrameNavigated, _connection: object = None
        ) -> None:
            if event.frame.parent_id is None:
                self.land(str(event.frame.url or ""), committed=True)

        def requested(
            event: cdp.network.RequestWillBeSent, _connection: object = None
        ) -> None:
            document = event.type_ == cdp.network.ResourceType.DOCUMENT
            if document and str(event.frame_id) == str(tab.target.target_id):
                self.hop(
                    str(event.request.url), starting=event.redirect_response is None
                )

        tab.add_handler(cdp.page.FrameNavigated, committed)
        tab.add_handler(cdp.network.RequestWillBeSent, requested)
        await tab.send(cdp.page.enable())
        await tab.send(cdp.network.enable())
        self._committed = True

    def hop(self, url: str, *, starting: bool) -> None:
        """One request of the top document's navigation, a redirect hop included
        (``starting``: the first of a chain). A hop that is neither on the gate nor on
        the site (an open redirector's target, a page that is not https) ends the
        chain: nothing the chain commits to joins the gate. So does a hop to a host that
        an earlier hop's query string NAMES (an on-site open redirector:
        ``/r/?url=https://attacker.medium.com``), whichever way it is written."""
        if starting:
            self._left = False
            self._asked.clear()
        host = _https_host(url)
        off_site = host is None or not (host in self or host_in_site(host, self.site))
        named = (
            host is not None
            and host not in self
            and any(host in asked for asked in self._asked)
        )
        if off_site or named:
            self._left = True
        query = urllib.parse.urlsplit(url).query
        self._asked += [query.lower(), urllib.parse.unquote(query).lower()]

    def land(self, url: str, *, committed: bool = False) -> None:
        """Say where the sealed tab's TOP frame now is. Its host joins the gate when
        it is the site or a subdomain of it AND the page the tab came from was on the
        gate (a server redirect, or the site's own navigation); never otherwise, and
        never for a host scraped from a link. A page that is not ``http(s)``
        (``about:blank``, an error page) says nothing. After :meth:`watch` only a
        ``committed`` navigation counts."""
        if self._committed and not committed:
            return
        scheme = urllib.parse.urlsplit(url).scheme
        if scheme not in ("http", "https"):
            return
        left, self._left = self._left and committed, False
        host = _https_host(url)
        if host is not None and host in self:
            self._from_gate = True
            return
        if (
            host is not None
            and self._from_gate
            and not left
            and host_in_site(host, self.site)
        ):
            self.append(host)
            return
        self._from_gate = False


async def watch(hosts: list[str], tab: Tab) -> None:
    """:meth:`SiteHosts.watch` for a site-only entry's gate; nothing for any other."""
    if isinstance(hosts, SiteHosts):
        await hosts.watch(tab)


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


def gate_text(site: str) -> str:
    """One sentence for a person: where a site-only login may now be typed."""
    base = site.removeprefix(_WWW)
    return (
        f"it may be typed on https://{base}/ and https://www.{base}/ only (and on a "
        f"subdomain of {base} that one of them sends the browser to)"
    )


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
