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
site (:class:`vault_site.DiscoveryHosts`); a login may go to the hosts recorded here and
no others. That asymmetry is the whole point: an agent-triggered login can never widen
where a password goes, and the one moment a host is learned is a person's, who is shown
the list. A host that is not of the site (a form that posts to another domain) is never
recorded; the answer says so, and a person who knows better names it with ``login edit
LABEL --host HOST``.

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

    gate = login_frames.Gate(scope, "", login_flow._url_in, allowed, login_flow._land)
    await login_frames.type_gate(tab, gate, kind, found[1])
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


async def _walk(tab: Tab, site: str) -> Walked:
    scope = vault_site.DiscoveryHosts(site)
    found = await login_discover.discover(
        login_flow._ops(tab, scope, site=site),
        f"https://{site}/",
        login_discover.trusted_hosts(site),
        login_discover.SITE_BUDGET_S,
    )
    if not isinstance(found, login_discover.Found):
        return {"found": False, "reason": f"no sign-in form was found ({found})"}
    notes = await _form_hosts(tab, scope, found.state)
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
