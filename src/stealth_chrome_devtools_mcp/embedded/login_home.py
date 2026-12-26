"""The page that shows the account: a login's optional ``home_url`` (T-22231).

After a sign-in the sealed login asks ONE question (``login_flow._confirm``): does the
site's own page now show a signed-in session, with no form and no "sign in" on it? It
asks the root of the host by default. Some sites never show the session there
(partner.newegg.com's home does not; sellerportal.newegg.com does), and the safe answer
for such a site is ``needs_user`` every time.

An entry may name the page instead (``home_url``, validated by
``vault_store.home_url_problem``: https, on the login's own site, no credentials, query
or fragment). It changes WHICH page is asked and nothing else: the same rule (settle,
no usable form, no sign-in offer), the same hosts, and the page is only read. It is
never typed into and never added to the hosts a password may be typed on; the only
thing it adds is that its own host may be LOADED during that one read-only question.

When the answer is still "not confirmed", :func:`advice` tells the person the command
that names the page, with the page this run saw showing a sign-out control when there
was one. No page text, no query string, no value of the page.

A leaf: no secret, no page content.
"""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING

from stealth_chrome_devtools_mcp.embedded import login_form, login_signout
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.login_frames import (
    command_address,
    origin_allowed,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from nodriver import Tab

#: Said in place of a page when none was seen signing out.
PLACEHOLDER = "<a page that shows you are signed in>"


def page(entry: dict[str, object]) -> str | None:
    """The entry's own ``home_url``, or ``None`` (a password entry that names none)."""
    value = entry.get("home_url")
    return value if isinstance(value, str) and value else None


def root(url: str) -> str:
    """``scheme://host[:port]/`` of ``url`` (no credentials, path or query)."""
    parts = urllib.parse.urlsplit(url)
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}/"


def walk_root(login_url: str) -> str:
    """The page a walk starts from when ``login_url`` shows no form: the ``https`` root
    of its host. The one place that says so, so the login bed (whose site is
    ``http://127.0.0.1:<port>``, and whose ``https`` root is another server) can say
    where its own root is."""
    return f"https://{urllib.parse.urlsplit(login_url).hostname}/"


def clean(url: str) -> str:
    """``url`` as it may be said aloud: scheme, host, port and path; never a query, a
    fragment or credentials."""
    parts = urllib.parse.urlsplit(url)
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}{parts.path}"


def gate(hosts: list[str], home: str) -> Callable[[str], bool]:
    """The test of where the confirmation may load: the entry's hosts and the host of
    the page it asks. For every page but a ``home_url`` that host is one of the entry's
    already, so this adds nothing; for a ``home_url`` on a sibling subdomain it lets
    that one page be read, and nothing else is widened."""
    own = urllib.parse.urlsplit(home).hostname

    def allowed(url: str) -> bool:
        return origin_allowed(url, hosts) or (
            own is not None and origin_allowed(url, [own])
        )

    return allowed


async def seen(tab: Tab, hosts: list[str], url: str) -> str:
    """The address of the page the tab is on (``url``) when it is on the entry's hosts
    and shows a sign-out control, else ``""``: a page that could be the entry's
    ``home_url``."""
    if not origin_allowed(url, hosts):
        return ""
    try:
        records = await login_form.link_records(tab)
    except Exception as error:  # noqa: BLE001  PERMANENT(a hint must never cost the answer it decorates)
        debug_logger.log_warning(
            "login_home", "seen", f"no hint page: {type(error).__name__}"
        )
        return ""
    return (
        clean(url)
        if login_signout.has_sign_out(records, lambda link: origin_allowed(link, hosts))
        else ""
    )


def landed(label: str, landing: str) -> str:
    """What a sign-in says when the site's home page offers to sign in whoever is
    signed in, and the page the login ENDED on (``login_flow._verdict``) offers no
    form and no sign-in: that page by its host and FIRST path segment only (what comes
    after may be the account's name or a token, and the answer is kept in the audit
    log), and the command that makes it the page asked from now on. A person who needs
    a deeper page gives it to the same command."""
    parts = urllib.parse.urlsplit(landing)
    first = next((one for one in parts.path.split("/") if one), "")
    shallow = urllib.parse.urlunsplit((parts.scheme, parts.netloc, f"/{first}", "", ""))
    page = command_address(shallow)
    return (
        f"signed in (the page the login ended on, {clean(shallow)}, shows no sign-in "
        "form and no offer to sign in, though the site's home page does). To ask that "
        f"page from now on: stealthy login edit {label or 'LABEL'} --home-url "
        f"{page or PLACEHOLDER}"
    )


def advice(detail: str, label: str, home: str, suggested: str) -> str:
    """``detail`` with what to do when the sign-in may well have worked and the page
    asked did not show it. The command is plain text (no backticks): the answer's own
    ``next`` stays the one that watches the login. The page is one the SITE chose
    (browsers leave ``;`` ``$`` ``(`` ``|`` ``'`` unencoded in a path), so it is put in
    the command the way ``next`` puts one: :func:`command_address`, which encodes every
    character a shell reads, once; a page that cannot be made safe gets the
    placeholder, which a person completes at a terminal."""
    page = command_address(suggested) if suggested else None
    return (
        f"{detail}. The sign-in may have worked, but {clean(home)} did not show it. "
        "If you land elsewhere when signed in, tell the vault which page shows your "
        f"account: stealthy login edit {label or 'LABEL'} --home-url "
        f"{page or PLACEHOLDER}"
    )
