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
  :meth:`SiteHosts.land`: the TOP frame arrived there, from a page already on the gate,
  and the host is a subdomain of the site on a dot boundary. In a login that is read
  from the browser's own requests and committed navigations (:meth:`SiteHosts.watch`),
  one more thing is required of a subdomain: the SERVER sent the browser there, by a
  3xx (a ``Network.requestWillBeSent`` for the top document with its
  ``redirectResponse``) from a gate host, and nothing the redirecting requests carry
  holds an address that is not the gate's (:func:`_url_shaped`) or a parameter value
  that names the subdomain (:func:`_names`). A page's own navigation (a link, a script,
  a meta refresh) never adds a subdomain, nor does a redirect that left the site on the
  way. A link's target, scraped from a page, never adds one. ``evilamazon.ca`` and
  ``amazon.ca.evil.com`` are never the site.

  **What that rule is and is not.** ``attacker.medium.com`` is a subdomain of
  ``medium.com`` that someone else may own, and an open redirector ON the site can send
  the browser to it. The rule is a filter on what it can read, not a proof: it sees a
  request's URL after percent-decoding it (up to five rounds), looks in it for an
  address and, in the parameter VALUES only, for the subdomain's label, and refuses what
  it cannot read or what is longer than its caps. Reserved sign-in labels
  (:data:`_SIGN_IN_LABELS`) and labels under three characters are never a name. It does
  NOT see, and so accepts as risk: ``%u`` encoding, base64 and other encodings of the
  target, an opaque id (a link shortener, a click tracker), backslash-u escapes, IDN
  labels, a POST body, a target the server keeps in the session, a host built from a
  PATH segment (``/go/attacker``), or a redirector on a subdomain already on the gate.
  **A site whose subdomains users own** (a blogging or hosting platform) should not be
  left to this rule: pin its hosts with ``stealthy login edit LABEL --login-url URL
  --host HOST ...``, and the entry keeps the exact-host rule instead. A host that is
  refused is typed on only when a person allows it (``stealthy login edit LABEL --host
  HOST``), which the refusal says.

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


_DECODE_ROUNDS = 5
#: The most a request is read for. These checks run inside the browser's event handler,
#: once for each hop of a chain a page can make as long as it likes, so what they cost
#: is bounded and what exceeds a bound is refused (it is URL-shaped, or a name).
_URL_CAP = 4096  # characters of a request URL
_HOP_CAP = 20  # requests of one chain (Chrome follows no more redirects than this)
_TOKEN_CAP = 256  # distinct words in a chain's parameter values
_ADDRESS_CAP = 8  # "://" in one request
_HOST_CAP = 253  # characters of a host name


#: The full stops a browser reads as ``.`` in a host name (IDNA mapping): U+3002
#: ideographic, U+FF0E fullwidth and U+FF61 halfwidth ideographic. The label walks here
#: split on ASCII ``.`` only, so ``login%E3%80%82medium.com`` must become
#: ``login.medium.com`` before they look.
_DOTS = {0x3002: ".", 0xFF0E: ".", 0xFF61: "."}


def _decoded(text: str) -> str | None:
    """*text* lower-cased and percent-decoded until it stops changing (``%252e`` is
    ``%2e`` is ``.``), with the Unicode full stops read as ``.`` (:data:`_DOTS`) after
    each round, or ``None`` when it is still changing after :data:`_DECODE_ROUNDS`
    rounds."""
    text = text.lower().translate(_DOTS)
    for _ in range(_DECODE_ROUNDS):
        decoded = urllib.parse.unquote(text).translate(_DOTS)
        if decoded == text:
            return text
        text = decoded
    return text if urllib.parse.unquote(text).translate(_DOTS) == text else None


def _carried(url: str) -> str | None:
    """What a request's own words are: its path, query and fragment, decoded
    (:func:`_decoded`), or ``None`` when they cannot be."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    return _decoded(f"{parts.path}?{parts.query}#{parts.fragment}")


def _values(url: str) -> set[str] | None:
    """The words of the parameter VALUES of a request's query and fragment (a piece
    with no ``=`` is a value), each decoded and cut into runs of ``a-z0-9-``; ``None``
    when a value cannot be decoded or there are more than :data:`_TOKEN_CAP` words. Keys
    and path segments are not here: they are the site's own words."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    found: set[str] = set()
    for piece in re.split(r"[&;]", f"{parts.query}&{parts.fragment}"):
        value = _decoded(piece.partition("=")[2] if "=" in piece else piece)
        if value is None:
            return None
        found.update(re.findall(r"[a-z0-9-]+", value))
        if len(found) > _TOKEN_CAP:
            return None
    return found


def _word(word: str) -> re.Pattern[str]:
    """*word* as a whole name: not inside a longer one (``account`` is not in
    ``myaccount``), though a dot or any other separator may stand beside it."""
    return re.compile(rf"(?<![a-z0-9-]){re.escape(word)}(?![a-z0-9-])")


def _url_shaped(carried: str | None, site: str, gate: list[str]) -> bool:
    """Whether a request's own words hold an address that is not already the gate's: a
    ``://`` whose host is not a gate host (or cannot be read), or a name under the site
    that is not a gate host (``attacker.medium.com``). A bare site name (``a@site.com``,
    a ``return_to`` to the site's own page) is no address of anyone else's, and a
    request that cannot be read, is longer than :data:`_URL_CAP` or holds more than
    :data:`_ADDRESS_CAP` addresses is one."""
    if carried is None or len(carried) > _URL_CAP:
        return True
    parts = carried.split("://")
    if len(parts) > _ADDRESS_CAP:
        return True
    for part in parts[1:]:
        authority = re.split(r"[/?#&;\s]", part, maxsplit=1)[0]
        if "\\" in authority:  # a browser reads it as "/": the host is not the parse's
            return True
        try:
            host = urllib.parse.urlsplit("//" + authority).hostname
        except ValueError:
            return True
        if host is None or host not in gate:
            return True
    name = re.compile(rf"(?<![a-z0-9-]){re.escape(site)}(?![a-z0-9-])")
    return any(
        _host_before(carried, found.start()) + site not in gate
        for found in name.finditer(carried)
    )


_LABEL_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


def _host_before(text: str, end: int) -> str:
    """The dotted labels that stand just left of ``text[end:]`` (``attacker.`` of
    ``attacker.site.com``), or a string no host is made of when there are more than a
    host name can hold. Walked back by hand: a pattern for it backtracks."""
    start = end
    while start > 0 and text[start - 1] == "." and end - start <= _HOST_CAP:
        label = start - 1
        while label > 0 and text[label - 1] in _LABEL_CHARS:
            label -= 1
        if label == start - 1:  # an empty label: ``..``
            break
        start = label
    return text[start:end] if end - start <= _HOST_CAP else "."


#: Sign-in labels a platform reserves: an account service names its own login pages
#: ``login``, ``accounts``, ``auth``, ``sso`` and the like, and its users cannot
#: register them as their own subdomain, so a request that carries one
#: (``/login?mode=login``) is not handing out a host someone else owns, and a redirect
#: to it is the ordinary sign-in of the web. A name under three characters is a letter
#: or a number (``m.``, ``id.``) that any parameter value happens to hold.
_SIGN_IN_LABELS = frozenset(
    {
        "login",
        "signin",
        "accounts",
        "account",
        "auth",
        "id",
        "sso",
        "secure",
        "my",
        "www",
    }
)
_MIN_LABEL = 3


def _names(values: set[str] | None, host: str, site: str) -> bool:
    """Whether a request's parameter values (:func:`_values`) name *host*, a subdomain
    of *site*, by a label left of the site (``/go?sub=attacker`` names
    ``attacker.medium.com``), as a whole word and not one of :data:`_SIGN_IN_LABELS` or
    shorter than :data:`_MIN_LABEL`. It sees only what percent-decoding of a
    parameter VALUE shows: the module doc lists what it cannot (``%u`` or base64
    encodings, opaque ids, backslash-u escapes, IDN labels, POST bodies, session-kept
    targets, a host built from a PATH segment such as ``/go/attacker``, a redirector
    on an admitted subdomain), and the ``--host`` pin that covers a site with
    user-owned subdomains. ``/login`` -> ``login.site.com`` and ``/accounts/signin``
    -> ``accounts.site.com`` are the ordinary sign-in redirects of the web and are
    admitted."""
    if values is None:
        return True
    labels = host.removesuffix("." + site).split(".")
    return any(
        label in values
        for label in labels
        if len(label) >= _MIN_LABEL and label not in _SIGN_IN_LABELS
    )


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
        # the chain under way: what each request carried, where the last one was, and
        # the subdomains a server redirect from the gate cleanly reached
        self._shaped = False  # a request of the chain held another's address
        self._words: set[str] = set()  # the words of its parameter values
        self._hops = 0
        self._last: str | None = None
        self._reached: set[str] = set()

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
                fragment = getattr(event.request, "url_fragment", None) or ""
                self.hop(
                    str(event.request.url) + fragment,
                    starting=event.redirect_response is None,
                )

        tab.add_handler(cdp.page.FrameNavigated, committed)
        tab.add_handler(cdp.network.RequestWillBeSent, requested)
        await tab.send(cdp.page.enable())
        await tab.send(cdp.network.enable())
        self._committed = True

    def hop(self, url: str, *, starting: bool) -> None:
        """One request of the top document's navigation, a redirect hop included
        (``starting``: the first of a chain, which the page or the login began, with no
        3xx before it). A hop that is neither on the gate nor on the site (an open
        redirector's target, a page that is not https) ends the chain: nothing it
        commits to joins the gate. A subdomain the gate does not hold is *reached* only
        by a 3xx from a request on the gate (or on a subdomain so reached) when no
        request of the chain so far carries an address or names it (:func:`_url_shaped`,
        :func:`_names`), and only a subdomain reached joins at :meth:`land`; a chain the
        page started never reaches one."""
        if starting:
            self._left = self._shaped = False
            self._words.clear()
            self._reached.clear()
            self._hops, self._last = 0, None
        elif self._left:  # nothing this chain commits to joins: nothing to work out
            return
        self._hops += 1
        host = _https_host(url)
        if (
            self._hops > _HOP_CAP
            or host is None
            or not (host in self or host_in_site(host, self.site))
        ):
            self._left = True
            return
        if host not in self and (
            starting
            or not (self._last in self or self._last in self._reached)
            or self._shaped
            or _names(self._words, host, self.site)
        ):
            self._left = True
            return
        if host not in self:
            self._reached.add(host)
        self._fold(url)
        self._last = host

    def _fold(self, url: str) -> None:
        """Take what one request carries into what the chain has carried so far: once,
        as a verdict and a few words, never as text to be read again."""
        if len(url) > _URL_CAP:
            self._shaped = True
            return
        words = _values(url)
        if words is None or len(self._words | words) > _TOKEN_CAP:
            self._shaped = True
            return
        self._words |= words
        self._shaped = self._shaped or _url_shaped(_carried(url), self.site, self)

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
            and (host in self._reached or not self._committed)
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
