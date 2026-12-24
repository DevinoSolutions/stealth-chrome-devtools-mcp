"""Finding the sign-in form of a site, from its home page (T-22231).

``login_flow`` opens an entry's ``login_url``. A login that names only its site has
none, and a login whose page moved has a wrong one, so this module walks from the
site's home page: it uses the form the page shows, else follows the likeliest sign-in
link or button (:func:`login_form.rank_links`), at most :data:`HOPS` times, inside a
time budget. It is the ONLY code that follows a link on the strength of its text, so
the rules below live here and nowhere else.

**What it follows.** An anchor only when its host is trusted (the site, ``www.<site>``,
and for a login the hosts its entry records; ``trusted``) or is the host of the page the
anchor is on, and the host gate allows it, and its host holds no ``%`` (a name Chrome
would not parse as written). A subdomain someone else owns (``attacker.medium.com``) is
never reached by a login's link, however well its text ranks, unless a person recorded
it. A person's walk (``login_pin``) trusts every host of the site instead: it types
nothing, and the hosts it reaches are the list the person is shown. A
button is pressed through the click tool's one synthetic click, and where the tab then
is must pass the gate before anything on that page is read. A control that submits a
form is never pressed (T-24029: a "Sign in" submit button of a form of required fields
was, and Chrome showed its "Please fill out this field" bubble): ``login_form`` marks
it (``submits``) and neither ranks nor hands it out. Discovery never types, presses
Enter or submits.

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
outcome, the same outcome a login URL that shows no form has always had. A host OF THE
SITE that the gate does not allow (the page went there, or the only sign-in link leads
there) is a :class:`Blocked` instead, so the caller can say which host and the command
that allows it: a login admits no host of its own accord (``vault_site``). A failure of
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

from stealth_chrome_devtools_mcp.embedded import login_form, login_trace, vault_site
from stealth_chrome_devtools_mcp.embedded.click_target import InputSent, synthetic_click
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Container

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
#: Why a walk reached no form, when the site's own pages offered none, and the end of
#: the sentence for a page that went to another domain's host (``login_pin`` tells the
#: two apart from the others by these).
NO_FORM = "no sign-in form, link or button was found"
OUTSIDE = "a host outside the site"
FALLBACK_BUDGET_S = 25.0
#: :func:`signed_in`: how long the home page is given, and for how long of that it
#: must show no form and no sign-in offer.
CONFIRM_WAIT_S = 8.0
SETTLE_S = 2.0


class Found(NamedTuple):
    """The page showing a sign-in form: its probe, its URL, and the URL a later visit
    (``login_flow._confirm``) goes back to, which is where the form was found."""

    state: dict[str, bool]
    url: str
    form_url: str
    #: The page the walk STARTED from, set when the form was reached by walking
    #: (:func:`discover`); ``None`` for an entry's own ``login_url`` shown directly.
    home: str | None = None


class Ops(NamedTuple):
    """What the walk needs from ``login_flow``: the sealed tab, a navigation (``None``
    or Chrome's own ``net::ERR_`` name), the main frame's ``(URL, loader id)``, the
    host gate on a URL, a note of where the main frame landed
    (``vault_site.DiscoveryHosts.land``), the login's step tracker and the login's
    ``site`` (``""`` when a refusal need not name a host of it). ``found`` is the
    walk's other end: a page it is looking for that is no form (a provider login's
    "Continue with ..." button), asked of the tab before the form test."""

    tab: Tab
    navigate: Callable[[str], Awaitable[str | None]]
    main: Callable[[], Awaitable[tuple[str, str]]]
    allowed: Callable[[str], bool]
    land: Callable[[str], None]
    at: Callable[[str], None]
    site: str = ""
    found: Callable[[Tab], Awaitable[bool]] | None = None


class Blocked(NamedTuple):
    """The walk met a host of the site the gate does not allow: the page it was taken
    to, or the best sign-in link on a page. Nothing was typed there."""

    host: str


def _held(ops: Ops, url: str) -> str | None:
    """The host of ``url`` when it is a host of the login's site that the gate does
    not allow, else ``None``."""
    host = vault_site.https_host(url)
    if host and ops.site and vault_site.host_in_site(host, ops.site):
        return None if ops.allowed(url) else host
    return None


def trusted_hosts(site: str) -> frozenset[str]:
    """The hosts a link may lead to besides the host of the page it is on."""
    base = site.removeprefix("www.")
    return frozenset({base, f"www.{base}"})


def _link_ok(
    href: str, here: str, trusted: Container[str], allowed: Callable[[str], bool]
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
    to follow, which is what a username only ``login_identifier`` guessed is on every
    page) or ``no`` (see the module doc)."""
    if state.get("password_new") or state.get("password_multi"):
        return "no"
    if state.get("password") or state.get("username_hinted"):
        return "form"
    if state.get("username"):  # a guess from a field's words alone is weak on any page
        return "form" if hop and state.get("username_strong", True) else "weak"
    return "form" if state.get("otp") and hop else "no"


def _name(record: dict[str, object]) -> str:
    return str(record.get("text") or record.get("label") or record.get("title") or "")


def _noted(records: list[dict[str, object]], ranked: list[dict[str, object]]) -> None:
    """The trace of a choice: how many controls the page offered and the best three
    ways to a form with their scores (the page's own words, so scrubbed and cut);
    the first is the one followed."""
    best = [
        {
            "text": _name(r),
            "kind": "link" if r.get("href") else "button",
            "score": login_form.score(r),
        }
        for r in ranked[:3]
    ]
    login_trace.note(controls=len(records), candidates=best)


def _blocked_link(ops: Ops, records: list[dict[str, object]]) -> Blocked | None:
    """The host the likeliest sign-in link of the page leads to, when only the gate
    keeps it from being followed (an anchor to a host of the site that is not
    allowed)."""

    def held(href: str) -> bool:
        return _held(ops, href) is not None

    for record in login_form.rank_links(records, held):
        host = _held(ops, str(record.get("href") or ""))
        if host:
            return Blocked(host)
    return None


async def _wanted(ops: Ops, kind: str) -> bool:
    """Whether the page is the one the walk is after: its form, or, for a walk with a
    ``found`` question (a provider login's button), what that says instead."""
    if ops.found is None:
        return kind == "form"
    return await ops.found(ops.tab)


async def _page(
    ops: Ops, trusted: Container[str], followed: set[tuple[object, ...]], hop: int
) -> Found | dict[str, object] | Blocked | str:
    """Poll the page for up to :data:`WAIT_S`: its form (a :class:`Found`), else the
    likeliest not-yet-followed sign-in link, else why there is neither (a
    :class:`Blocked` when the way on leads to a host of the site the gate does not
    allow, else a sentence)."""
    ops.at("looking for the sign-in form or link")
    deadline = time.monotonic() + WAIT_S
    weak: Found | None = None
    blocked: Blocked | None = None
    while True:
        url, _loader = await ops.main()
        ops.land(url)
        if not ops.allowed(url):
            if host := _held(ops, url):
                return Blocked(host)
            named = login_trace.page_text(vault_site.https_host(url) or "", 60)
            return f"the page moved to {named + ', ' if named else ''}{OUTSIDE}"
        state = await login_form.probe(ops.tab)
        login_trace.fields(state)
        if weak is not None and weak.url != url:
            weak = None
        if (await ops.main())[
            0
        ] == url:  # a page that changed under the read is re-read
            kind = _kind(state, hop)
            if await _wanted(ops, kind):
                return Found(state, url, url)
            records = await login_form.link_records(ops.tab)
            ranked = login_form.rank_links(
                records,
                lambda href, here=url: _link_ok(href, here, trusted, ops.allowed),
            )
            fresh = [record for record in ranked if _key(record) not in followed]
            _noted(records, fresh)
            if fresh:
                return fresh[0]
            blocked = _blocked_link(ops, records) or blocked
            if kind == "weak":
                weak = Found(state, url, url)
        if time.monotonic() >= deadline:
            return weak or blocked or NO_FORM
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


async def _walk(ops: Ops, home: str, trusted: Container[str]) -> Found | Blocked | str:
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
        login_trace.note(
            link=_name(step), kind="link" if step.get("href") else "button"
        )
        stopped = await _follow(ops, step)
        if stopped:
            return stopped
    return f"no sign-in form was reached within {HOPS} steps"


async def discover(
    ops: Ops, home: str, trusted: Container[str], budget_s: float
) -> Found | Blocked | str:
    """Open ``home`` and walk to a sign-in form (see the module doc): the page that
    shows it, or why none was found (a :class:`Blocked` host, or a sentence, never
    page content), within ``budget_s`` seconds."""
    limit = asyncio.timeout(budget_s)
    try:
        async with limit:
            found = await _walk(ops, home, trusted)
            return found._replace(home=home) if isinstance(found, Found) else found
    except TimeoutError:
        if not limit.expired():
            raise
        return f"the search took longer than {budget_s:g} s"


async def signed_in(ops: Ops, home: str) -> str | None:
    """After a sign-in that was reached by walking: is the site now signed in?

    The form's own page is no judge: a sign-in URL carries one-time parameters, and
    shows its form (or an error, or stays put) again even for a person who is signed
    in. The page the walk STARTED from can be asked the same question the walk asked
    it: it opens ``home`` and reads it as :func:`_page` did. ``None`` means signed in:
    the page holds some controls, offers no form (:func:`_kind`) and no "sign in"
    (:func:`login_form.offers_sign_in`), and it held so for :data:`SETTLE_S`, so a
    header still being drawn is not read as a signed-in one. Otherwise why not (a
    sentence, never page content): a form or an offer was seen, the page left the
    site's hosts, or it never settled."""
    ops.at("checking the site's home page for a signed-in session")
    if error := await ops.navigate(home):
        return f"the home page could not be loaded to check ({error})"
    deadline = time.monotonic() + CONFIRM_WAIT_S
    clean_since: float | None = None
    while True:
        url, _loader = await ops.main()
        ops.land(url)
        if not ops.allowed(url):
            return "the home page moved to a host outside the site"
        state = await login_form.probe(ops.tab)
        records = await login_form.link_records(ops.tab)
        if (await ops.main())[0] != url:  # changed under the read: read it again
            clean_since = None
        elif _kind(state, 0) == "form" or login_form.offers_sign_in(
            records, ops.allowed
        ):
            return "the site's home page still offers to sign in"
        elif not records:
            clean_since = None  # nothing drawn yet, or a page with no controls
        else:
            clean_since = clean_since or time.monotonic()
            if time.monotonic() - clean_since >= SETTLE_S:
                return None
        if time.monotonic() >= deadline:
            return "the site's home page never settled to show a signed-in page"
        await asyncio.sleep(POLL_S)
