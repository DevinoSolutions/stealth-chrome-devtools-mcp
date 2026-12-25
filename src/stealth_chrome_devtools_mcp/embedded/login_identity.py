"""The identity host a seller site sends its sign-in to, for a provider login.

Many sites have no "Sign in with Google" button of their own: their "Sign In" sends the
tab to an identity service of ANOTHER domain (``account.vendor.com``), and the button
is there. A provider login (``login_provider_account``) walks from the site's page to
the button with the walk of :mod:`login_discover`, whose gate allows the site's own
hosts only, so that page would end the walk as "a host outside the site".

This module is the one rule that lets exactly such a page through, and it is narrow on
purpose. A page is an **identity page** only when ALL of these hold:

* it is ``https`` on the default port, with no userinfo (``vault_site.https_host``) and
  a host name safe to print in a command;
* its address carries an OAuth ``redirect_uri`` whose own address the site's gate allows
  (an ``https`` host of the site or a subdomain of it), which is the identity service
  saying "when this is done, I send the visitor back to the site";
* the tab got there by the walk's own steps from the site's pages (the walk only ever
  moves by pressing the site's own sign-in link or button), and it is the FIRST such
  host of the login: a second, different one is refused.

Nothing is ever typed on such a page, so the gate that keeps a password to its hosts
does not apply; what it allows is READING the page for the provider's button and
pressing that one control. The host is recorded in the login's trace (``identity_host``)
so a person sees which one the login passed through. A site with an open redirector
could send the tab to a page of someone else's that names the site in a
``redirect_uri``; pressing "Sign in with Google" there does what any visitor's click
would, and the provider's pages, which are the only others that are read, are recognised
by their exact origin (:func:`login_providers.owns`), never by anything a page says.

A leaf: the host helpers only.
"""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import (
    login_providers,
    login_trace,
    vault_site,
)
from stealth_chrome_devtools_mcp.embedded.login_frames import origin_allowed

if TYPE_CHECKING:
    from collections.abc import Callable

#: The OAuth query parameter that names where the visitor is sent back to.
REDIRECT_PARAM = "redirect_uri"
#: The port a scheme means when an address names none (``ended_on`` compares origins).
_DEFAULT_PORTS = {"http": 80, "https": 443}


def identity_host(url: str, scope: list[str]) -> str | None:
    """The host of ``url`` when it is an identity page for the site ``scope`` allows
    (the module doc), else ``None``."""
    host = vault_site.https_host(url)
    if not host or not vault_site.SAFE_HOST.fullmatch(host):
        return None
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    except ValueError:
        return None
    if any(origin_allowed(back, scope) for back in query.get(REDIRECT_PARAM, [])):
        return host
    return None


def ended_on(url: str, start: str, scope: list[str]) -> str | None:
    """The host to name when a walk that began at ``start`` ended on ``url``, a page of
    ANOTHER origin that the gate let it stand on: the identity page the site's own "Sign
    In" sent the tab to (:func:`identity_host`, or, where the site itself has more than
    one origin, the other origin's page). ``None`` when it ended on ``start``'s own
    origin, whose only way on is a different sign-in page of the site's, and for a host
    that is not safe to print.

    The host and nothing else: never the path, the query, the fragment or a
    credential, which is what a sentence a person or an agent reads may say."""
    host = identity_host(url, scope)
    if host:
        return host
    try:
        here, began = urllib.parse.urlsplit(url), urllib.parse.urlsplit(start)
        name = here.hostname
        origins = [
            (one.scheme, one.hostname, one.port or _DEFAULT_PORTS.get(one.scheme))
            for one in (here, began)
        ]
    except ValueError:
        return None
    if origins[0] == origins[1] or here.scheme not in _DEFAULT_PORTS or not name:
        return None
    return name if vault_site.SAFE_HOST.fullmatch(name) else None


class Gate:
    """The walk's host gate with the one identity host the site itself sent the tab to.

    Called like the gate it wraps (``url -> bool``); ``host`` is the identity host
    admitted so far, which a second, different one cannot replace.

    **The provider's own pages are never admitted** (``provider``, a provider login's
    :class:`login_providers.Provider`): a provider's authorize page names the site in
    its ``redirect_uri`` like any identity service's does, but it is no page of the
    site's to read for a way in or to press on. The walk is the SITE's; where the tab
    lands on the provider's origin the walk has arrived (``login_provider_account``
    goes on from there, in the code that answers the provider's pages), and what such
    a page shows (the other accounts of the browser) is never read by it."""

    def __init__(
        self,
        base: Callable[[str], bool],
        scope: list[str],
        provider: login_providers.Provider | None = None,
    ) -> None:
        self._base = base
        self._scope = scope
        self._provider = provider
        self.host: str | None = None

    def __call__(self, url: str) -> bool:
        if self._provider is not None and login_providers.owns(self._provider, url):
            return False
        if self._base(url):
            return True
        host = identity_host(url, self._scope)
        if host is None or self.host not in (None, host):
            return False
        if self.host is None:
            self.host = host
            login_trace.note(identity_host=host)
        return True
