"""A person's walk to a site's sign-in form, to record where it goes (T-23723).

``stealthy vault add amazon.ca`` and ``stealthy login pin LABEL`` ask the backend for
this while a person is at the terminal. :func:`discover` opens the site's home page in a
sealed tab of a browser the CLI spawned, follows the likeliest sign-in link at most
three steps (:mod:`login_discover`, the same walk a login makes), and answers which
hosts of the site the sign-in used: every page the walk read, and the frame and the
action of the form it found. **Nothing is typed**, no entry and no password is
involved, and nothing is written: the CLI shows the hosts to the person and records
them in the entry it writes (with the passphrase, or through the unlocked backend's
add-only route).

**Why this gate is wider than a login's.** The walk may go to any ``https`` host of the
site (:class:`vault_site.DiscoveryHosts`), and follows a sign-in link to one (a login's
link rule is the plain list of recorded hosts, as narrow as it ever was); a login may go
to the hosts recorded here and no others. That asymmetry is the whole point: an
agent-triggered login can never widen where a password goes, and the one moment a host
is learned is a person's, who is shown the list. A host that is not of the site (a form
that posts to another domain) is never recorded; the answer says so, and a person who
knows better names it with ``login edit LABEL --host HOST``. The walk types nothing,
so it cannot record the host of a SECOND step (a password asked for on another host
after the username): a login that meets one is refused naming it
(:func:`login_frames.moved_to`) and a person adds it by hand.

It is a custom route (:mod:`vault_routes`), not an MCP tool: a model cannot ask for it.
"""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import (
    login_discover,
    login_flow,
    login_form,
    login_frames,
    login_trace,
    vault_site,
)

if TYPE_CHECKING:
    from nodriver import Tab

    from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager

Walked = dict[str, object]


def _outside(url: str, scope: vault_site.DiscoveryHosts) -> str:
    """The host of ``url`` when it is a web page not of the site, else ``""``."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme in ("http", "https") and host and host not in scope:
        return host
    return ""


async def _form_hosts(
    tab: Tab, scope: vault_site.DiscoveryHosts, state: dict[str, bool]
) -> list[str]:
    """What the form the walk reached asks of the gate, read without typing: the host of
    its frame and where it submits to are noted on ``scope`` when they are of the site,
    and named in the returned notes when they are not."""
    kind = "username" if state["username"] else "password" if state["password"] else ""
    found = await login_form.find_field(tab, kind) if kind else None
    if found is None:
        return []
    asked: list[str] = []

    def allowed(url: str, hosts: list[str]) -> bool:
        asked.append(url)
        return login_flow.origin_allowed(url, hosts)

    gate = login_frames.Gate(scope, "", login_flow.url_in, allowed, login_flow.land)
    await login_frames.type_gate(tab, gate, found[0], found[1])
    notes: list[str] = []
    for url in dict.fromkeys(asked):
        scope.land(url)
        if host := _outside(url, scope):
            shown = login_trace.page_text(host, 60) or "another host"
            notes.append(
                f"the sign-in form is shown or submitted on {shown}, which is not a "
                f"host of {scope.site}; it was not recorded"
            )
    return list(dict.fromkeys(notes))


def _unfound(site: str, found: login_discover.Blocked | str) -> Walked:
    """The answer for a walk that reached no form, with the one explanation that fits
    its reason. The browser is a copy of the signed-in profile, so when the site's own
    pages offered no form, link or button, that may be because it is already signed in
    to the site. A page that went to another domain's host is that host's sign-in,
    which only a login with a sign-in page (``--login-url``) can type on; the other
    reasons (a timeout, a link that did not load) get none."""
    if isinstance(found, login_discover.Blocked):
        why = f"its sign-in is on {found.host}, which cannot be used (https only)"
    elif found == login_discover.NO_FORM:
        why = (
            f"no sign-in form was found ({found}); this can be because the browser "
            f"used to look is already signed in to {site}, which then shows no "
            "sign-in form"
        )
    elif found.endswith(login_discover.OUTSIDE):
        why = (
            f"{found}; {site} signs in on another domain's host, so a login for it "
            "needs its sign-in page given with `--login-url https://...`"
        )
    else:
        why = f"no sign-in form was found ({found})"
    return {"found": False, "reason": why}


async def _walk(tab: Tab, site: str) -> Walked:
    scope = vault_site.DiscoveryHosts(site)
    found = await login_discover.discover(
        login_flow.ops(tab, scope, site=site),
        f"https://{site}/",
        scope,  # a link may lead to any host of the site: nothing is typed here
        login_discover.SITE_BUDGET_S,
    )
    if not isinstance(found, login_discover.Found):
        return _unfound(site, found)
    notes = await _form_hosts(tab, scope, found.state)
    notes += [
        f"{login_trace.page_text(host, 60) or 'a host'} is not a name that can be "
        "recorded, so it was not"
        for host in scope.unrecordable
    ]
    hosts = list(dict.fromkeys([*vault_site.default_hosts(site), *scope.seen]))
    return {
        "found": True,
        "hosts": hosts,
        "form_host": urllib.parse.urlsplit(found.url).hostname or "",
        "notes": notes,
    }


async def discover(
    browser_manager: BrowserManager, instance_id: str, site: str
) -> Walked:
    """``{"found": True, "hosts", "form_host", "notes"}`` for the sign-in form the walk
    from ``https://site/`` reached in ``instance_id``'s browser, or ``{"found": False,
    "reason"}`` (a sentence, never page content). ``hosts`` are the site's own: ``site``
    and ``www.site`` first, then each other host of the site the sign-in used.

    Raises ``ToolError`` for a refusal (the browser fails a guard, no such instance) and
    ``LoginTimedOutError`` when the browser stops answering. ``site`` has been judged by
    :func:`vault_site.site_problem`."""
    answer, _windows, _closed = await login_flow.sealed(
        browser_manager, instance_id, lambda tab: _walk(tab, site)
    )
    return answer
