"""Finding the sign-in form of a site, from its home page (T-22231).

``login_flow`` opens an entry's ``login_url``. A login that names only its site has
none, and a login whose page moved has a wrong one, so this module walks from the
site's home page: it uses the form the page shows, else follows the likeliest sign-in
link or button (:func:`login_form.rank_links`), at most :data:`HOPS` times, inside a
time budget. It is the ONLY code that follows a link on the strength of its text, so
the rules below live here and nowhere else.

**What it follows.** An anchor only when its host is the site, ``www.<site>`` or the
host of the page the anchor is on (``trusted``), and the host gate allows it, and its
host holds no ``%`` (a name Chrome would not parse as written). A subdomain someone
else owns (``attacker.medium.com``) is never reached by a link, however well its text
ranks. A button is pressed through the click tool's one synthetic click, and where the
tab then is must pass the gate before anything on that page is read.

**What it accepts as the form** (:func:`_kind`). A password field the page does not
call ``new-password`` and that is not one of two or more (a confirmation), or a field
that says ``autocomplete=username``. A newsletter box, a postcode field read as a
one-time code and a sign-up form are not: typing a good password into one is how a
good login gets frozen as rejected. A username-only page with no such hint is taken
only when no sign-in link is left to follow (or after a link was already followed); a
one-time-code page is never taken from the home page.

**The order of the checks.** The page's URL is read from the browser and passes the
gate BEFORE anything is read from the page.

**Failure.** What the PAGE does not show (no form, no link, a host outside the site, no
time) is returned as a sentence for the caller to turn into the ``needs_user``
outcome, the same outcome a login URL that shows no form has always had. A failure of
the MECHANISM (the browser refused a step) raises ``ToolError``.

It does not import ``login_flow``: that hands it the tab, the navigation, the URL read
and the gate as an :class:`Ops`.
"""

from __future__ import annotations

import asyncio
import time
import urllib.parse
from typing import TYPE_CHECKING, NamedTuple

from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import login_form
from stealth_chrome_devtools_mcp.embedded.click_target import InputSent, synthetic_click
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from nodriver import Tab

#: How many sign-in links or buttons are followed on the way to a form.
HOPS = 3
#: How long each page is given to show a form or a link.
WAIT_S = 8.0
POLL_S = 0.4
#: The longest the whole walk may take, for an entry with no sign-in URL, and for the
#: fallback of one that has: it runs after that URL had its own wait, so it gets less.
#: ``login_flow`` keeps each of them plus a two-step typing inside its login budget.
SITE_BUDGET_S = 45.0
FALLBACK_BUDGET_S = 25.0


class Found(NamedTuple):
    """The page showing a sign-in form: its probe, its URL, and the URL a later visit
    (``login_flow._confirm``) goes back to, which is where the form was found."""

    state: dict[str, bool]
    url: str
    form_url: str


class Ops(NamedTuple):
    """What the walk needs from ``login_flow``: the sealed tab, a navigation (``None``
    or Chrome's own ``net::ERR_`` name), the main frame's ``(URL, loader id)``, the
    host gate on a URL, a note of where the main frame landed (``SiteHosts.land``) and
    the login's step tracker."""

    tab: Tab
    navigate: Callable[[str], Awaitable[str | None]]
    main: Callable[[], Awaitable[tuple[str, str]]]
    allowed: Callable[[str], bool]
    land: Callable[[str], None]
    at: Callable[[str], None]


def trusted_hosts(site: str) -> frozenset[str]:
    """The hosts a link may lead to besides the host of the page it is on."""
    base = site.removeprefix("www.")
    return frozenset({base, f"www.{base}"})


def _link_ok(
    href: str, here: str, trusted: frozenset[str], allowed: Callable[[str], bool]
) -> bool:
    """Whether the anchor target ``href``, on the page ``here``, may be followed."""
    try:
        host = urllib.parse.urlsplit(href).hostname
        page = urllib.parse.urlsplit(here).hostname
    except ValueError:
        return False
    if not host or "%" in host or not allowed(href):
        return False
    return host in trusted or host == page


def _key(record: dict[str, object]) -> tuple[object, ...]:
    """What identifies a link or button across polls (an icon button has no text and a
    ``javascript:`` anchor no target, so no one field does)."""
    return tuple(record.get(f) for f in ("index", "text", "label", "href"))


def _kind(state: dict[str, bool], hop: int) -> str:
    """``form``, ``weak`` (a username-only page: taken only when nothing better is left
    to follow) or ``no`` (see the module doc)."""
    if state.get("password_new") or state.get("password_multi"):
        return "no"
    if state.get("password") or state.get("username_hinted"):
        return "form"
    if state.get("username"):
        return "form" if hop else "weak"
    return "form" if state.get("otp") and hop else "no"


async def _page(
    ops: Ops, trusted: frozenset[str], followed: set[tuple[object, ...]], hop: int
) -> Found | dict[str, object] | str:
    """Poll the page for up to :data:`WAIT_S`: its form (a :class:`Found`), else the
    likeliest not-yet-followed sign-in link, else why there is neither."""
    ops.at("looking for the sign-in form or link")
    deadline = time.monotonic() + WAIT_S
    weak: Found | None = None
    while True:
        url, _loader = await ops.main()
        ops.land(url)
        if not ops.allowed(url):
            return "the page moved to a host outside the site"
        state = await login_form.probe(ops.tab)
        if weak is not None and weak.url != url:
            weak = None
        if (await ops.main())[
            0
        ] == url:  # a page that changed under the read is re-read
            kind = _kind(state, hop)
            if kind == "form":
                return Found(state, url, url)
            ranked = login_form.rank_links(
                await login_form.link_records(ops.tab),
                lambda href, here=url: _link_ok(href, here, trusted, ops.allowed),
            )
            fresh = [record for record in ranked if _key(record) not in followed]
            if fresh:
                return fresh[0]
            if kind == "weak":
                weak = Found(state, url, url)
        if time.monotonic() >= deadline:
            return weak or "no sign-in form, link or button was found"
        await asyncio.sleep(POLL_S)


async def _follow(ops: Ops, record: dict[str, object]) -> str | None:
    """Take one step toward a form: navigate to an anchor's (already gated) target,
    else press the control. ``None``, or why the step could not be taken."""
    href = str(record.get("href") or "")
    try:
        if urllib.parse.urlsplit(href).scheme in ("http", "https"):
            error = await ops.navigate(href)
            return f"the link could not be loaded ({error})" if error else None
        element = await login_form.link_element(ops.tab, record)
        if element is not None:
            await synthetic_click(element, "a sign-in control", InputSent())
    except ProtocolException as exc:
        raise ToolError(
            f"the browser refused a step toward the sign-in form (code {exc.code})"
        ) from None
    return None


async def _walk(ops: Ops, home: str, trusted: frozenset[str]) -> Found | str:
    ops.at("loading the site's home page")
    error = await ops.navigate(home)
    if error:
        return f"the home page could not be loaded ({error})"
    followed: set[tuple[object, ...]] = set()
    for hop in range(HOPS + 1):
        step = await _page(ops, trusted, followed, hop)
        if not isinstance(step, dict):
            return step
        if len(followed) == HOPS:
            break
        followed.add(_key(step))
        ops.at("following a sign-in link")
        stopped = await _follow(ops, step)
        if stopped:
            return stopped
    return f"no sign-in form was reached within {HOPS} steps"


async def discover(
    ops: Ops, home: str, trusted: frozenset[str], budget_s: float
) -> Found | str:
    """Open ``home`` and walk to a sign-in form (see the module doc): the page that
    shows it, or why none was found (a sentence, never page content), within
    ``budget_s`` seconds."""
    limit = asyncio.timeout(budget_s)
    try:
        async with limit:
            return await _walk(ops, home, trusted)
    except TimeoutError:
        if not limit.expired():
            raise
        return f"the search took longer than {budget_s:g} s"
