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

**A walk after a button** (:attr:`Ops.found`, a provider login's "Continue with ...")
reads a page while it is still being drawn (:class:`_Look`): a single-page app shows its
footer first and its controls a moment later, in no fixed time. Such a page is read
every poll until the button matches, for at least :data:`WAIT_S` and, while what it
shows keeps changing, until it has shown the same for :data:`DRAW_S` (never past
:data:`DRAW_MAX_S`); a link is followed only once it has (a page's own "Sign in" link is
no reason to leave before its button was drawn); and one read of the page that never
answers (a CDP call has no bound of its own) is given up after :data:`READ_S` and the
page read again, so it cannot hold the walk until its budget. A walk after a form is
exactly what it was.

It does not import ``login_flow``: that hands it the tab, the navigation, the URL read
and the gate as an :class:`Ops`.
"""

from __future__ import annotations

import asyncio
import time
import urllib.parse
from typing import TYPE_CHECKING, NamedTuple, TypeVar, cast

from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    login_form,
    login_picker,
    login_trace,
    vault_site,
)
from stealth_chrome_devtools_mcp.embedded.click_target import InputSent, synthetic_click
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Container

    from nodriver import Tab

_T = TypeVar("_T")

#: How many sign-in links or buttons are followed on the way to a form.
HOPS = 3
#: How long each page is given to show a form or a link.
WAIT_S = 8.0
POLL_S = 0.4
#: The longest the whole walk may take, for an entry with no sign-in URL, and for the
#: fallback of one that has: it runs after that URL had its own wait, so it gets less.
#: ``login_flow`` keeps each of them plus a two-step typing inside its login budget.
SITE_BUDGET_S = 45.0
#: A walk after a button (:attr:`Ops.found`): a page is read for longer than
#: :data:`WAIT_S` while it is still changing, and a link is followed only once the page
#: has shown the same controls for :data:`DRAW_S`; no page is waited for past
#: :data:`DRAW_MAX_S`.
DRAW_S = 2.0
DRAW_MAX_S = 25.0
#: How long one read of the page (the form probe, the button question, the controls) may
#: take before it is given up and the page is read again at the next poll.
READ_S = 5.0
#: What :func:`_bounded` answers for a read that was given up.
_LOST = object()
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
    #: The e-mail address this login signs in as (``login_picker.account_of``), ``""``
    #: for a login that names none: the remembered account a page lists for it is the
    #: way in, and any other account it lists is not (:mod:`login_picker`).
    account: str = ""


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


class _Look:
    """What the polls of ONE page remember: the best weak form and the blocked way on
    so far, and (for a walk after a button, :attr:`Ops.found`) what the page shows and
    since when, which is how a page still drawing is told from one that is done."""

    def __init__(self, ops: Ops) -> None:
        self.provider = ops.found is not None
        self.began = self.changed = time.monotonic()
        self.weak: Found | None = None
        self.blocked: Blocked | None = None
        self.shown: tuple[object, ...] | None = None
        self.drawn = False

    def note(self, url: str, records: list[dict[str, object]]) -> None:
        """Remember what the page shows now; a page that shows something different from
        the last poll is still being drawn."""
        shown = (url, *(_key(record) for record in records))
        if shown != self.shown:
            self.shown, self.changed = shown, time.monotonic()
        self.drawn = bool(records)

    def calm(self) -> bool:
        """The page shows controls and has shown the same for :data:`DRAW_S`."""
        return self.drawn and time.monotonic() - self.changed >= DRAW_S

    def over(self) -> bool:
        """The page's time is up: :data:`WAIT_S` after it was reached and, for a walk
        after a button, never before the page has stopped changing for :data:`DRAW_S`
        (a page that draws its controls one after the other has no fixed time), and
        never later than :data:`DRAW_MAX_S`."""
        now = time.monotonic()
        if now >= self.began + DRAW_MAX_S:
            return True
        until = self.began + WAIT_S
        if self.provider:
            until = max(until, self.changed + DRAW_S)
        return now >= until


async def _bounded(awaitable: Awaitable[_T]) -> _T | object:
    """The answer of one poll of the page (its reads, in :func:`_look`), or
    :data:`_LOST` when Chrome did not give it within :data:`READ_S`. A CDP call has no
    bound of its own (``login_flow.sealed``), and one read that never returns (a page
    that has just added a frame of another site) would hold the poll, and with it the
    whole walk, until the walk's budget ran out; it is one poll lost, and the page is
    read again."""
    bound = asyncio.timeout(READ_S)
    try:
        async with bound:
            return await awaitable
    except TimeoutError:
        if not bound.expired():
            raise
        login_trace.note(read_lost=True)
        return _LOST


def _refusal(ops: Ops, url: str) -> Blocked | str | None:
    """Why the walk may not read ``url`` (a host of the site the gate does not allow,
    or a host outside the site), else ``None``."""
    if ops.allowed(url):
        return None
    if host := _held(ops, url):
        return Blocked(host)
    named = login_trace.page_text(vault_site.https_host(url) or "", 60)
    return f"the page moved to {named + ', ' if named else ''}{OUTSIDE}"


async def _read(
    ops: Ops, hop: int, url: str
) -> Found | tuple[dict[str, bool], str, list[dict[str, object]]] | None:
    """One reading of the page at ``url``: the :class:`Found` when it is the page the
    walk is after, else its probe, its kind and its controls; ``None`` when the page
    changed under the reading."""
    probe = await login_form.probe(ops.tab)
    login_trace.fields(probe)
    if (await ops.main())[0] != url:  # a page that changed under the read is re-read
        return None
    kind = _kind(probe, hop)
    wanted = kind == "form" if ops.found is None else await ops.found(ops.tab)
    if wanted:
        return Found(probe, url, url)
    return probe, kind, await login_form.link_records(ops.tab)


async def _look(
    ops: Ops,
    trusted: Container[str],
    followed: set[tuple[object, ...]],
    hop: int,
    look: _Look,
) -> Found | dict[str, object] | Blocked | str | None:
    """One poll of the page: what ends the wait (its form or the button, the link to
    follow, a refusal), else ``None``."""
    url, _loader = await ops.main()
    ops.land(url)
    if (refused := _refusal(ops, url)) is not None:
        return refused
    if look.weak is not None and look.weak.url != url:
        look.weak = None
    seen = await _read(ops, hop, url)
    if seen is None or isinstance(seen, Found):
        return seen
    state, kind, records = seen
    look.note(url, records)
    own = _own_account(ops, trusted, url, records)
    if own is not None and _key(own) not in followed:
        return own
    ranked = login_form.rank_links(
        login_picker.without_accounts(records) if ops.account else records,
        lambda href, here=url: _link_ok(href, here, trusted, ops.allowed),
    )
    fresh = [record for record in ranked if _key(record) not in followed]
    _noted(records, fresh)
    # A walk after a button leaves a page for a link only once the page is done being
    # drawn: the button it is after may be one of the controls still to come.
    if fresh and (not look.provider or look.calm() or look.over()):
        return fresh[0]
    look.blocked = _blocked_link(ops, records) or look.blocked
    if kind == "weak":
        look.weak = Found(state, url, url)
    return None


def _own_account(
    ops: Ops, trusted: Container[str], url: str, records: list[dict[str, object]]
) -> dict[str, object] | None:
    """The control of the page that names this login's own address, when it may be
    followed (:mod:`login_picker`)."""
    chosen = login_picker.row(records, ops.account)
    href = None if chosen is None else chosen.get("href")
    if href is not None and not _link_ok(str(href), url, trusted, ops.allowed):
        return None
    return chosen


async def pick(ops: Ops, trusted: Container[str]) -> bool:
    """Press the remembered account the PAGE THE TAB IS ON lists for this login's own
    address, if it does: ``True`` once it was pressed. A page that lists none, or other
    accounts only, is left alone (:mod:`login_picker`)."""
    if not ops.account:
        return False  # a username that is no address names no row of a page
    url, _loader = await ops.main()
    chosen = _own_account(ops, trusted, url, await login_form.link_records(ops.tab))
    if chosen is None or not ops.allowed(url):
        return False
    ops.at("choosing the remembered account")
    login_trace.note(
        link=_name(chosen), kind="link" if chosen.get("href") else "button"
    )
    return await _follow(ops, chosen) is None


async def _page(
    ops: Ops, trusted: Container[str], followed: set[tuple[object, ...]], hop: int
) -> Found | dict[str, object] | Blocked | str:
    """Poll the page for up to :data:`WAIT_S`: its form (a :class:`Found`), else the
    likeliest not-yet-followed sign-in link, else why there is neither (a
    :class:`Blocked` when the way on leads to a host of the site the gate does not
    allow, else a sentence). For a walk after a button (:attr:`Ops.found`) the page
    keeps being read while it is still drawing (:class:`_Look`)."""
    ops.at("looking for the sign-in form or link")
    look = _Look(ops)
    while True:
        step = await _bounded(_look(ops, trusted, followed, hop, look))
        if step is not _LOST and step is not None:
            return cast("Found | dict[str, object] | Blocked | str", step)
        if look.over():
            return look.weak or look.blocked or NO_FORM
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
