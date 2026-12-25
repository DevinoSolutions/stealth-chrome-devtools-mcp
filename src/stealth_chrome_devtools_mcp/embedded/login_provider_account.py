"""A login that signs in THROUGH a provider the browser is already signed in at.

The entry (``vault_store``) holds the site, the provider, the account to pick and
whether a consent screen may be accepted: **no password and no username**. A person
signed the profile in at the provider by hand, once; this module does the rest that a
person would do on the site's sign-in page, and says plainly where it cannot:

1. the site's own home page is asked whether it already shows a session
   (:func:`login_session.already`): ``already_logged_in``, and the provider is never
   visited;
2. the sign-in page (the entry's ``login_url``, else found from the site's home page by
   :mod:`login_discover`'s walk, which here stops at the page that shows the
   provider's button, ``Ops.found``) is asked for the control that signs in WITH the
   provider (:attr:`login_providers.Provider.button`) and it is pressed;
   The button may be on an IDENTITY page of another domain that the site's own
   "Sign In" sent the tab to (:mod:`login_identity`), which is read and pressed on but
   never typed on;
   The walk never admits, reads the controls of or presses anything on a page of the
   PROVIDER's own origin (:class:`login_identity.Gate`): where the site's own "Sign in"
   sends the tab straight there, the button counts as pressed, and the provider's page
   is answered as every one after a press is (step 3), by the entry's own account only.
   A button drawn only inside the provider's own frame (a Google sign-in button the
   provider draws itself) is not pressed: ``provider_button_in_frame``;
3. each page of the provider that the browser then reaches is read, from the browser's
   own URL (never page script) and only when its origin is exactly the provider's
   (:func:`login_providers.owns`). The provider is reached in the SAME tab or, as most
   sites' buttons do, in a POP-UP window the tab opened: such a window is kept open
   for the login (:func:`login_seal.keep_popups`) only when it opens blank or on the
   provider's origin, is read exactly like the tab while it is on the provider's
   origin, and is closed before the login ends; a window of any other page is closed
   unread (``provider_stuck``). A button that opens no window and moves the tab
   nowhere is ``provider_window_missing``. The provider may also show no page that
   needs an answer (one account signed in, nothing to accept): the browser is then back
   on the site, which is asked as in step 4:

   * **the entry's own account must be SEEN on a page of the provider** before a
     consent button is pressed or ``logged_in`` is said: its chooser row pressed, or a
     page whose visible words name it (a consent screen does; see
     :attr:`login_providers.Provider.account_shape`: only a match leaves the page, and
     none is noted or said). A page that names accounts and not the entry's is
     ``needs_user`` / ``provider_account_missing`` (the count, never which), nothing
     pressed; a consent screen that names nobody is not pressed either. A provider that
     went straight through, with no page that names an account, ends ``logged_in`` only
     on step 4's evidence, with ``account_confirmed: false`` and a detail saying the
     account was not confirmed (every other ``logged_in`` says ``true``);
   * its chooser lists the signed-in accounts: the row whose account is the entry's,
     whole and with no regard to case, is pressed; none is ``needs_user`` naming only
     HOW MANY accounts were offered; a listed account the chooser calls signed out is
     the provider being signed out;
   * it asks who to sign in (an identifier box and no chooser): the provider is signed
     out, ``needs_user``;
   * it asks for a password or another check (``reauth_path``, a password box):
     ``needs_user``;
   * a consent screen (a page of the provider whose path is its
     :attr:`login_providers.Provider.consent_page`): its button is pressed only when the
     entry says ``allow_consent``, else ``needs_user``; any other page of the provider
     that is none of these is never pressed (``provider_stuck``);
4. back on the site's hosts, an OAuth error in the address (``?error=access_denied``,
   :func:`login_providers.oauth_error`) is the provider refusing (``provider_refused``);
   else the site's home page, THE ONE ``already()`` found signed out and not whichever
   page the tab landed on, is judged again exactly as it was
   (:func:`login_session.already`: a sign-out control, no form, no offer to sign in):
   ``logged_in`` only when it shows a session, else ``not_confirmed``.

**Nothing is ever typed**: not on the provider's pages and not on the site's. The only
inputs are presses (a button, an account row, a consent button), each a real coordinate
click, the one the click tool makes (:mod:`trusted_press`: trusted input, which a
pop-up's user activation needs, never a script's ``el.click()``) on a page whose URL
was just read from the browser, and a press is never repeated on a page it was made
on. **Nothing here can be rejected**: there is no password to be wrong, so a
login of this kind is never frozen, whatever the outcome. The answers are the ones
every login gives (``logged_in``, ``already_logged_in``, ``needs_user``), with a cause
of their own (``login_cause``: ``provider_*``) and the trace.

**What a page of the provider is** is data (:mod:`login_providers`); this module reads
it through the provider's own selectors and words, so adding a provider adds no code
here.
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from nodriver import cdp
from nodriver.core import element as nodriver_element

from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
    login_cause,
    login_discover,
    login_flow,
    login_form,
    login_home,
    login_identity,
    login_providers,
    login_seal,
    login_session,
    login_trace,
    tab_open,
    trusted_press,
    vault_site,
)
from stealth_chrome_devtools_mcp.embedded.click_target import InputSent
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.login_frames import origin_allowed
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
    from collections.abc import Callable

    from nodriver import Tab
    from nodriver.core.element import Element

    from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager

#: The longest the provider's pages are given, from the button being pressed to the
#: browser being back on the site. With the home page's look (:mod:`login_session`,
#: ~6 s) and the walk to the button (:data:`login_discover.SITE_BUDGET_S`, 45 s) it
#: stays inside ``login_flow.LOGIN_BUDGET_S``.
THROUGH_S = 45.0
#: How long a page a control was pressed on may stay as it was before the login says so.
PRESS_WAIT_S = 12.0
#: Controls pressed on the provider's pages in one login: an account, then a consent
#: screen or two. More is a loop.
MAX_PRESSES = 4
POLL_S = 0.4
#: How long a pressed button may leave the tab where it was, with no window of the
#: provider opened, before the login says no window came.
WINDOW_S = 15.0
#: How many polls in a row the browser must be on the SAME page of the site (a
#: redirect chain home has settled) before it is asked.
BACK_POLLS = 3
#: The same, when the provider was never read (it showed no page that needed an answer,
#: or each one passed between two polls): the tab only moved, so it is given longer to
#: be somewhere the site has not yet sent it on from.
UNSEEN_POLLS = 6
#: How long ONE page of the provider may stay as it is, with nothing on it this login
#: reads, before the login says so.
UNREAD_S = 12.0
#: How long a kept window may stay on a page that is not the provider's, having never
#: been on the provider's, before it is called foreign.
FOREIGN_S = 2.0
_TRIES = 3
_ROWS_MAX = 50
#: Why the home page is no session (``login_session.already`` answers yes or no).
NO_SESSION = (
    "the site's home page shows no sign-out control, or still offers to sign in"
)

#: What the provider's page shows, as the isolated world sees it (``why`` of
#: ``login_form.LIB_JS`` is the one definition of a control a person could use):
#: whether a password box and an identifier box are usable, the chooser's rows with the
#: account each names and the words it says, and which accounts the page's visible
#: words name (``Provider.account_shape``: only what matches leaves, lower-cased, and is
#: never noted or said). Nothing else leaves the page.
_PAGE_JS = (
    "(() => {"
    + login_form.LIB_JS
    + """
const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim().slice(0, 120);
const matches = native(Element, 'matches');
const rows = Array.from(document.querySelectorAll(__ROWS__))
    .filter((el) => why(el) === '').slice(0, __MAX__);
const accountShape = new RegExp(__SHAPE__, 'g');
const pageWords = document.body ? textIn(document.body) : '';
const accountsNamed = new Set(
    (pageWords.match(accountShape) || []).map((one) => one.toLowerCase()),
);
return {
    password: passwords.length > 0,
    identifier: inputs.some((el) => matches.call(el, __IDENTIFIER__)),
    rows: rows.map((el) => ({
        account: clean(attrOf.call(el, __ATTR__)),
        text: clean(textIn(el)),
    })),
    named: Array.from(accountsNamed).slice(0, 20),
};
})()"""
)

#: The chooser row that shows exactly ``__ACCOUNT__`` (as :data:`_PAGE_JS` read it), or
#: ``null`` when the page changed under the read.
_ROW_JS = (
    "(() => {"
    + login_form.LIB_JS
    + """
const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim().slice(0, 120);
const rows = Array.from(document.querySelectorAll(__ROWS__))
    .filter((el) => why(el) === '').slice(0, __MAX__);
return rows.find((el) => clean(attrOf.call(el, __ATTR__)) === __ACCOUNT__) || null;
})()"""
)


def _script(
    template: str, provider: login_providers.Provider, account: str = ""
) -> str:
    """*template* with the provider's selectors (code, never a page's) and the account
    shown by a row filled in, each as a JSON string."""
    return (
        template.replace("__ROWS__", json.dumps(provider.account_selector))
        .replace("__ATTR__", json.dumps(provider.account_attr))
        .replace("__IDENTIFIER__", json.dumps(provider.identifier_selector))
        .replace("__SHAPE__", json.dumps(provider.account_shape))
        .replace("__ACCOUNT__", json.dumps(account))
        .replace("__MAX__", str(_ROWS_MAX))
    )


# ------------------------------------------------------------------ what is said
#
# One sentence per ending, the wording ``login_cause._RULES`` reads the cause from
# (pinned in ``tests/test_login_cause.py`` against these functions).


def no_button(provider: login_providers.Provider, why: str) -> str:
    return (
        f"the site shows no button for signing in with {provider.name} ({why}), so "
        "nothing was pressed"
    )


def not_readable_on(provider: login_providers.Provider, host: str, watch: str) -> str:
    """The walk ended on ANOTHER origin's page (an identity page the site's "Sign In"
    sent the tab to) that shows no button for the provider the flow can read. The
    sign-in page the entry names is not what is wrong, so ``login edit --login-url`` is
    no way out; looking at the page is (``watch`` is the command that does)."""
    return (
        f"the site's sign-in page at {host} shows no {provider.name} button the flow "
        f"can read, so nothing was pressed; to look at it: {watch}"
    )


def signed_out(provider: login_providers.Provider, account: str) -> str:
    return (
        f"{provider.name} is not signed in in this browser, so nothing was pressed or "
        f"typed there (this login uses the account {account})"
    )


def row_signed_out(provider: login_providers.Provider, account: str) -> str:
    return (
        f"{provider.name} lists the account {account} but it is not signed in in this "
        "browser (its chooser calls it signed out), so nothing was pressed or typed"
    )


def account_missing(provider: login_providers.Provider, count: int) -> str:
    plural = "" if count == 1 else "s"
    return (
        f"{provider.name} offers {count} account{plural} in this browser, and none is "
        "the one this login names, so none was picked"
    )


def account_other(provider: login_providers.Provider, count: int) -> str:
    plural = "" if count == 1 else "s"
    return (
        f"{provider.name} shows a page for {count} account{plural} in this browser, "
        "and none is the one this login names, so nothing was pressed"
    )


def consent_unnamed(provider: login_providers.Provider) -> str:
    return (
        f"{provider.name}'s consent screen shows no account, so none is the one this "
        "login names, and nothing was pressed"
    )


def reauth(provider: login_providers.Provider) -> str:
    return (
        f"{provider.name} asks for its password or another check, so nothing was typed "
        "there"
    )


def consent(provider: login_providers.Provider) -> str:
    return (
        f"{provider.name} shows a consent screen and this login does not allow "
        "accepting it, so nothing was pressed"
    )


def unreached(provider: login_providers.Provider) -> str:
    return (
        f"the browser did not reach the provider's sign-in pages ({provider.name}) "
        f"within {THROUGH_S:g} s of the button being pressed; nothing was typed"
    )


def unreadable(provider: login_providers.Provider) -> str:
    return (
        f"a page of {provider.name} was not a page this login reads, so nothing more "
        "was pressed or typed"
    )


def unchanged(provider: login_providers.Provider) -> str:
    return (
        f"a page of {provider.name} did not change after a control on it was pressed, "
        "so nothing more was pressed"
    )


def window_missing(provider: login_providers.Provider) -> str:
    return (
        f"pressing the button that signs in with {provider.name} opened no window of "
        f"it and did not move the tab within {WINDOW_S:g} s (a pop-up the browser did "
        "not allow, or a button that does nothing); nothing was typed"
    )


def in_frame(provider: login_providers.Provider) -> str:
    return (
        f"the button that signs in with {provider.name} is drawn inside a frame that "
        f"belongs to {provider.name} itself, which this login does not press, so "
        "nothing was pressed"
    )


def foreign_window(provider: login_providers.Provider) -> str:
    return (
        f"pressing the button that signs in with {provider.name} opened a window of a "
        f"page that is not {provider.name}'s, which was closed unread, so nothing "
        "was typed"
    )


_SESSION = (
    "the site's home page shows a session (a sign-out control and no offer to sign in)"
)


def signed_in_as(provider: login_providers.Provider) -> str:
    return (
        f"signed in through {provider.name} as the account this login names, which "
        f"this browser was already signed in at (nothing was typed); {_SESSION}"
    )


def signed_in_unconfirmed(provider: login_providers.Provider) -> str:
    return (
        f"signed in through {provider.name}, which this browser was already signed in "
        f"at (nothing was typed); {_SESSION}. {provider.name} showed no chooser or "
        "page that names an account, so the account this login names was not confirmed"
    )


def unconfirmed(why: str) -> str:
    return f"the provider sent the browser back, but {why}; look at it"


def refused(provider: login_providers.Provider, code: str) -> str:
    said = f" ({code})" if code else ""
    return (
        f"{provider.name} or the site refused the sign-in: the browser came back with "
        f"an error{said} in the address instead of a session, so nothing more was "
        "pressed"
    )


# ----------------------------------------------------------------------- the login


class Ended(NamedTuple):
    """How a login ended: the outcome and the sentence, and, for ``logged_in`` through
    a provider, whether the entry's own account was SEEN on a page of the provider (its
    chooser row picked, or a page that names it) before the session was taken:
    ``account_confirmed`` of the answer (:func:`login_flow._answer`). ``None``: the
    question does not arise (the login did not sign in)."""

    outcome: str
    detail: str
    account_confirmed: bool | None = None


async def run(
    browser_manager: BrowserManager,
    instance_id: str,
    label: str,
    entry: dict[str, object],
) -> login_flow.LoginResult:
    """Sign ``label``'s provider login in to ``instance_id``'s browser (the module doc).
    ``{"outcome", "label", "detail", "closed_devtools_windows"}`` and, for a login that
    signed in, ``account_confirmed``; ``ToolError`` for a
    refusal of the sealed tab (a browser or a page that fails a guard)."""
    provider = login_providers.PROVIDERS.get(str(entry.get("provider")))
    if provider is None:  # a vault edited by hand: nothing is pressed
        raise ToolError(
            "this login names a provider this release does not read: "
            f"{login_providers.provider_problem(entry.get('provider'))}"
        )
    login_trace.note(provider=provider.name)
    answer, windows, closed = await login_flow.sealed(
        browser_manager,
        instance_id,
        lambda tab: _drive(tab, entry, provider, instance_id, label),
    )
    ended = Ended(*answer)
    result = login_flow._answer(
        label, ended.outcome, ended.detail, windows, ended.account_confirmed
    )
    if not closed:
        result["detail"] = f"{result['detail']}{login_flow.UNCLOSED_NOTE}"
    return result


def _opens_at(provider: login_providers.Provider) -> Callable[[str], bool]:
    """What a window the tab opens may be, by the address it opens at: blank (it may be
    sent to the provider next) or a page of the provider's own origin. Any other is
    closed on arrival (``login_seal.keep_popups``)."""

    def wants(url: str) -> bool:
        return url in ("", "about:blank") or login_providers.owns(provider, url)

    return wants


def _buttons(
    records: list[dict[str, object]], provider: login_providers.Provider
) -> list[dict[str, object]]:
    """The controls of a page that sign in WITH the provider, by their own words (a
    control that submits a form to fill is never one: ``login_form.link_element``)."""
    return [
        record
        for record in records
        if not record.get("submits")
        and provider.button.search(
            " ".join(str(record.get(key) or "") for key in ("text", "label", "title"))
        )
    ]


async def _has_button(tab: Tab, provider: login_providers.Provider) -> bool:
    return bool(_buttons(await login_form.link_records(tab), provider))


async def _in_frame(tab: Tab, provider: login_providers.Provider) -> bool:
    """Whether the page has a frame that is the provider's own (an address of its exact
    origin), at any depth: where a button the provider draws itself would be."""
    try:
        tree = await tab.send(cdp.page.get_frame_tree())
    except Exception as error:  # noqa: BLE001  PERMANENT(a page that is navigating under the read has no frames to name yet; the walk looks again at the next page)
        debug_logger.log_debug(
            "login_provider_account",
            "_in_frame",
            f"the frames were not read: {type(error).__name__}",
        )
        return False
    todo = list(tree.child_frames or [])
    while todo:
        node = todo.pop()
        if login_providers.owns(provider, str(node.frame.url or "")):
            return True
        todo.extend(node.child_frames or [])
    return False


async def _ended_on(
    tab: Tab, ops: login_discover.Ops, start: str, scope: vault_site.DiscoveryHosts
) -> str | None:
    """The host of the page the walk ended on when it is another origin's than the page
    it began at, and one the gate allows (:func:`login_identity.ended_on`); else
    ``None`` (it ended where it began, left the site's hosts, or could not be read)."""
    try:
        url, _loader = await login_flow._main(tab)
    except Exception as error:  # noqa: BLE001  PERMANENT(a tab that cannot be read ends as the walk's own sentence, which says what was looked at)
        debug_logger.log_debug(
            "login_provider_account",
            "_ended_on",
            f"the last page was not read: {type(error).__name__}",
        )
        return None
    if not ops.allowed(url):
        return None
    return login_identity.ended_on(url, start, scope)


async def _press_element(tab: Tab, element: Element, what: str) -> bool:
    """Press ``element`` with the one real click (:func:`trusted_press.press`); ``True``
    when input may have reached the page (it is then never repeated), ``False`` when
    nothing was sent: the element left the page, or no click could reach it."""
    ledger = InputSent()
    try:
        return await trusted_press.press(tab, element, what, ledger)
    except Exception as error:  # noqa: BLE001  PERMANENT(a press that cannot be made, or that failed after input went out, ends as what the page then shows; the failure is only logged)
        login_trace.note(
            press_failed=login_trace.page_text(f"{what}: {error}", 160),
            input_sent=ledger.sent,
        )
        return ledger.sent


async def _press_button(tab: Tab, provider: login_providers.Provider) -> bool:
    """Press the page's control that signs in with the provider; ``False`` when it is
    gone (or never could be pressed) after a few readings."""
    for _ in range(_TRIES):
        found = _buttons(await login_form.link_records(tab), provider)
        element = await login_form.link_element(tab, found[0]) if found else None
        if element is not None:
            login_trace.note(button=login_trace.page_text(found[0].get("text"), 60))
            await debug_port_guard.verify_clean(tab.browser)
            if await _press_element(tab, element, "the sign-in-with button"):
                return True
        await asyncio.sleep(POLL_S)
    return False


async def _drive(
    tab: Tab,
    entry: dict[str, object],
    provider: login_providers.Provider,
    instance_id: str,
    label: str,
) -> tuple[str, str] | Ended:
    """:func:`_go`, then every window of the provider it opened is closed. The login
    keeps the popups of ITS OWN tab (``login_seal.keep_popups``), no other tab's."""
    opener, wants = str(tab.target.target_id), _opens_at(provider)
    login_seal.keep_popups(instance_id, opener, wants)
    try:
        return await _go(tab, entry, provider, instance_id, label)
    finally:
        try:
            await tab_open.close_kept_popups(tab.browser, instance_id, opener)
        finally:
            login_seal.stop_keeping(instance_id, opener, wants)


async def _go(
    tab: Tab,
    entry: dict[str, object],
    provider: login_providers.Provider,
    instance_id: str,
    label: str,
) -> tuple[str, str] | Ended:
    site = str(entry["site"])
    scope = vault_site.DiscoveryHosts(site)  # nothing is typed: the site's own hosts
    start = str(entry.get("login_url") or f"https://{site}/")
    home = login_home.root(start)
    ops = login_flow.ops(tab, scope, home, site)
    ops = ops._replace(allowed=login_identity.Gate(ops.allowed, scope, provider))
    signed, walk = await login_session.already(ops, home)
    if signed:
        return "already_logged_in", signed
    login_flow._at(f"looking for the button that signs in with {provider.name}")
    framed: list[bool] = []  # a page looked at had a frame of the provider's

    async def has_button(page: Tab) -> bool:
        if await _has_button(page, provider):
            return True
        if await _in_frame(page, provider):
            framed.append(True)
        return False

    found = await login_discover.discover(
        walk._replace(found=has_button),
        start,
        scope,
        login_discover.SITE_BUDGET_S,
    )

    async def stopped() -> tuple[str, str]:
        """Why the walk ended with no button to press and no provider page to answer."""
        if framed:
            return "needs_user", in_frame(provider)
        if not isinstance(found, login_discover.Blocked) and (
            host := await _ended_on(tab, ops, start, scope)
        ):
            watch = login_cause.command(
                f"stealthy login try {label or 'LABEL'} --watch"
            )
            return "needs_user", not_readable_on(provider, host, watch)
        why = found.host if isinstance(found, login_discover.Blocked) else found
        if why == login_discover.NO_FORM:
            why = "no page that was looked at has one"
        return "needs_user", no_button(provider, str(why))

    refused = login_seal.refused_popups(instance_id, str(tab.target.target_id))
    if isinstance(found, login_discover.Found):
        login_flow._at(f"pressing the button that signs in with {provider.name}")
        before = await login_flow._main(tab)
        if not await _press_button(tab, provider):
            return "needs_user", no_button(
                provider, "it went away before it was pressed"
            )
    elif framed or (before := await _landed_on(tab, provider)) is None:
        return await stopped()
    else:  # the site's own sign-in sent the tab to the provider: the button was pressed
        login_flow._at(f"the site sent the tab to {provider.name}")
    return await _Through(
        tab, entry, provider, scope, instance_id, before, refused, home
    ).run()


async def _landed_on(
    tab: Tab, provider: login_providers.Provider
) -> tuple[str, str] | None:
    """The tab's page (address and document) when the browser reports it on the
    provider's own origin, else ``None``. The walk's gate never admits such a page
    (:class:`login_identity.Gate`): a walk that ended there ended because the SITE's own
    sign-in link sent the tab there, and nothing on that page was read or pressed."""
    try:
        page = await login_flow._main(tab)
    except Exception as error:  # noqa: BLE001  PERMANENT(a tab that cannot be read ends as the walk's own sentence, which says what was looked at)
        debug_logger.log_debug(
            "login_provider_account",
            "_landed_on",
            f"the last page was not read: {type(error).__name__}",
        )
        return None
    return page if login_providers.owns(provider, page[0]) else None


@dataclass
class _Through:
    """The provider's pages, from the press of the site's button to the way back."""

    tab: Tab
    entry: dict[str, object]
    provider: login_providers.Provider
    scope: vault_site.DiscoveryHosts
    instance_id: str
    #: The tab's page (address and document) just before the button was pressed.
    before: tuple[str, str]
    #: How many windows had been turned away (``login_seal.refused_popups``) before it.
    refused: int
    #: The site's home page the login found signed out (:func:`login_session.already`),
    #: the one page that is asked, as then, when the browser is back on the site.
    home: str
    #: Whether the tab has been on a page of the provider, or a window of it was.
    seen: bool = False
    #: Whether anything answered the press: the tab moved, a window opened, a page of
    #: the provider was read.
    moved: bool = False
    #: The page (its address without the query, and its document) a control was last
    #: pressed on, when, and how many presses were made in all.
    pressed: tuple[str, str] | None = None
    pressed_at: float = 0.0
    presses: int = 0
    #: The page whose reading was last noted in the trace (one step per page).
    noted: tuple[str, str] | None = None
    #: The page of the provider that showed nothing this login reads, and since when.
    unread: tuple[tuple[str, str], float] | None = None
    #: How many kept windows were open at the last look, the ones that have been on the
    #: provider's origin, and when each was first found on a page that is not.
    windows: int = 0
    read_on: set[str] = field(default_factory=set)
    foreign: dict[str, float] = field(default_factory=dict)
    #: Whether the site's home page was asked although the provider was never read.
    asked: bool = False
    #: Whether the entry's own account was SEEN on a page of the provider: its chooser
    #: row pressed, or a page whose words name it (a consent screen does).
    confirmed: bool = False

    @property
    def opener(self) -> str:
        """The login's own tab: the one whose popups are this login's."""
        return str(self.tab.target.target_id)

    async def run(self) -> tuple[str, str] | Ended:
        started = time.monotonic()
        deadline = started + THROUGH_S
        settled: tuple[str, str] | None = None
        steady = 0
        while True:
            page = await login_flow._main(self.tab)
            url, loader = page
            self.moved = self.moved or page != self.before
            if login_providers.owns(self.provider, url):
                self.seen = self.moved = True
                settled, steady = None, 0
                if (done := await self._on_provider(self.tab, url, loader)) is not None:
                    return done
            elif self._may_return(url):
                steady = steady + 1 if page == settled else 1
                settled = page
                if steady >= (BACK_POLLS if self.seen else UNSEEN_POLLS):
                    if (done := await self._back(url)) is not None:
                        return done
                    settled, steady = None, 0
            else:
                settled, steady = None, 0
            if login_seal.refused_popups(self.instance_id, self.opener) > self.refused:
                return "needs_user", foreign_window(self.provider)
            if (done := await self._windows()) is not None:
                return done
            if not self.moved and time.monotonic() - started >= WINDOW_S:
                return "needs_user", window_missing(self.provider)
            if time.monotonic() >= deadline:
                return "needs_user", (
                    unreadable(self.provider) if self.seen else unreached(self.provider)
                )
            await asyncio.sleep(POLL_S)

    def _may_return(self, url: str) -> bool:
        """Whether the tab, on ``url``, may be back on the site for good: it is on the
        site's own hosts, no window of ours is still open, and either the provider was
        read or the press moved the tab (the provider may have shown nothing to answer,
        and the site's home page is then asked once)."""
        if self.windows or not origin_allowed(url, self.scope):
            return False
        return self.seen or (self.moved and not self.asked)

    async def _windows(self) -> tuple[str, str] | None:
        """The pop-up windows the tab opened (kept open for this login by
        :mod:`login_seal`, only those that opened blank or on the provider's origin):
        each one on the provider's origin is read and answered like the tab. One that
        is on another page, and was never on the provider's, is closed unread."""
        kept = login_seal.kept_popups(self.instance_id, self.opener)
        self.windows = 0
        if not kept:
            return None
        browser = self.tab.browser
        await tab_open.update_targets(browser)
        for target in kept:
            window = tab_open.find(browser, target)
            if window is None:  # it closed itself: the opener goes on alone
                continue
            self.windows += 1
            self.moved = True
            try:
                url, loader = await login_flow._main(window)
            except Exception as error:  # noqa: BLE001  PERMANENT(a window that closed or is navigating under the read is read again on the next poll)
                debug_logger.log_debug(
                    "login_provider_account",
                    "_windows",
                    f"a window was not read: {type(error).__name__}",
                )
                continue
            if login_providers.owns(self.provider, url):
                self.seen = True
                self.read_on.add(target)
                self.foreign.pop(target, None)
                if (done := await self._on_provider(window, url, loader)) is not None:
                    return done
            elif url not in ("", "about:blank") and target not in self.read_on:
                since = self.foreign.setdefault(target, time.monotonic())
                if time.monotonic() - since >= FOREIGN_S:
                    return "needs_user", foreign_window(self.provider)
        return None

    async def _on_provider(
        self, tab: Tab, url: str, loader: str
    ) -> tuple[str, str] | None:
        """What a page of the provider asks: ``None`` while it is not drawn yet or a
        pressed control is being answered, else the outcome that ends the login."""
        parts = urllib.parse.urlsplit(url)
        here = (parts._replace(query="", fragment="").geturl(), loader)
        if self.noted != here:
            self.noted = here
            login_flow._at(f"reading a page of {self.provider.name}")
        page = await _read(tab, self.provider)
        if page is None:
            return None
        account = str(self.entry["account"])
        if self.provider.reauth_path.search(parts.path) or page.get("password"):
            return "needs_user", reauth(self.provider)
        shown = page.get("rows")
        rows = (
            [r for r in shown if isinstance(r, dict)] if isinstance(shown, list) else []
        )
        login_trace.note(accounts=len(rows), identifier=page.get("identifier") is True)
        if rows:
            return await self._chooser(tab, rows, account, here)
        if page.get("identifier"):
            return "needs_user", signed_out(self.provider, account)
        shown = page.get("named")
        names = (
            [n for n in shown if isinstance(n, str)] if isinstance(shown, list) else []
        )
        return await self._screen(tab, parts.path, here, names)

    async def _screen(
        self, tab: Tab, path: str, here: tuple[str, str], names: list[str]
    ) -> tuple[str, str] | None:
        """A page that is no chooser and no sign-in: the provider's consent screen when
        its path says so, else a page this login reads nothing on. ``names`` are the
        accounts its words name: a page that names accounts and not the entry's is a
        page of another account (``needs_user``, nothing pressed); one that names the
        entry's is where the account was seen (:attr:`confirmed`)."""
        account = str(self.entry["account"])
        named = any(login_providers.same_account(one, account) for one in names)
        if names and not named:
            return "needs_user", account_other(self.provider, len(names))
        self.confirmed = self.confirmed or named
        if self.provider.consent_page.search(path):
            if (done := await self._consent(tab, here, named)) is not None:
                return done
            if self.pressed == here:  # its button was pressed: that is being answered
                return None
        return self._unrecognised(here)

    def _unrecognised(self, here: tuple[str, str]) -> tuple[str, str] | None:
        """A page of the provider that shows nothing this login reads (not a chooser,
        a sign-in, a password page or a consent screen with its button): it may still
        be drawing, so ``None`` for :data:`UNREAD_S`, then the outcome that ends it. It
        is never pressed, whatever it offers."""
        now = time.monotonic()
        if self.unread is None or self.unread[0] != here:
            self.unread = (here, now)
            return None
        if now - self.unread[1] >= UNREAD_S:
            return "needs_user", unreadable(self.provider)
        return None

    def _waiting(self, here: tuple[str, str]) -> tuple[str, str] | None:
        """``None`` while a control pressed on this very page is being answered; the
        outcome once it has not been for :data:`PRESS_WAIT_S` or too many were made."""
        if self.pressed == here and time.monotonic() - self.pressed_at < PRESS_WAIT_S:
            return None
        return "needs_user", unchanged(self.provider)

    def _may_press(self, here: tuple[str, str]) -> bool:
        return self.pressed != here and self.presses < MAX_PRESSES

    async def _chooser(
        self,
        tab: Tab,
        rows: list[dict[str, object]],
        account: str,
        here: tuple[str, str],
    ) -> tuple[str, str] | None:
        wanted = [
            row
            for row in rows
            if login_providers.same_account(str(row.get("account")), account)
        ]
        if not wanted:
            return "needs_user", account_missing(self.provider, len(rows))
        if self.provider.signed_out.search(str(wanted[0].get("text"))):
            return "needs_user", row_signed_out(self.provider, account)
        if not self._may_press(here):
            return self._waiting(here)
        login_flow._at(f"picking the account in {self.provider.name}'s chooser")
        element = await _row(tab, self.provider, str(wanted[0]["account"]))
        if element is not None and await self._press(
            tab, element, "an account row", here
        ):
            self.confirmed = True
        return None

    async def _consent(
        self, tab: Tab, here: tuple[str, str], named: bool
    ) -> tuple[str, str] | None:
        """The provider's consent screen (the caller checked its path): ``None`` when it
        shows no button to press yet. Its button is pressed only when the screen itself
        names the entry's account (``named``): consent is never given for an account
        nobody has seen."""
        records = await login_form.link_records(tab)
        found = [
            record
            for record in records
            if self.provider.consent.search(str(record.get("text") or ""))
        ]
        if not found:
            return None  # it may still be drawn
        if self.entry.get("allow_consent") is not True:
            return "needs_user", consent(self.provider)
        if not named:
            return "needs_user", consent_unnamed(self.provider)
        if not self._may_press(here):
            return self._waiting(here)
        login_flow._at(f"accepting {self.provider.name}'s consent screen")
        element = await login_form.link_element(tab, found[0])
        if element is not None:
            await self._press(tab, element, "a consent button", here)
        return None

    async def _press(
        self, tab: Tab, element: Element, what: str, here: tuple[str, str]
    ) -> bool:
        """Press ``element`` if the browser says ``tab`` is still on the provider's
        pages; the press is noted so it is not made again on this page."""
        url, _loader = await login_flow._main(tab)
        if not login_providers.owns(self.provider, url):
            return False
        await debug_port_guard.verify_clean(tab.browser)
        self.pressed, self.pressed_at = here, time.monotonic()
        self.presses += 1
        return await _press_element(tab, element, what)

    async def _back(self, url: str) -> tuple[str, str] | Ended | None:
        """The browser is back on the site (at ``url``): an OAuth error in its address
        is the provider refusing; else the site's home page, the one the login found
        signed out, is judged again as it was (:func:`login_session.already`: a sign-out
        control, no form and no offer to sign in). Where the tab landed is no judge of a
        session. ``None`` when the provider was never read and the home page shows no
        session (the tab may only have been somewhere else on the site)."""
        if (code := login_providers.oauth_error(url)) is not None:
            return "needs_user", refused(self.provider, code)
        login_flow._at("checking the site's home page for a signed-in session")
        ops = login_flow.ops(self.tab, self.scope, self.home, self.scope.site)
        signed, _walk = await login_session.already(ops, self.home)
        if signed is None:
            if self.seen:
                return "needs_user", unconfirmed(NO_SESSION)
            self.asked = True
            return None
        if self.confirmed:
            return Ended("logged_in", signed_in_as(self.provider), True)
        return Ended("logged_in", signed_in_unconfirmed(self.provider), False)


async def _read(
    tab: Tab, provider: login_providers.Provider
) -> dict[str, object] | None:
    """What the page in the tab shows (:data:`_PAGE_JS`), or ``None`` when it has no
    world to ask (it is navigating)."""
    tree = await tab.send(cdp.page.get_frame_tree())
    result = await login_form._evaluate(
        tab, tree.frame.id_, _script(_PAGE_JS, provider), by_value=True
    )
    value = None if result is None else result.value
    return value if isinstance(value, dict) else None


async def _row(
    tab: Tab, provider: login_providers.Provider, shown: str
) -> Element | None:
    """The chooser row that shows ``shown``, or ``None`` when the page changed."""
    tree = await tab.send(cdp.page.get_frame_tree())
    result = await login_form._evaluate(
        tab, tree.frame.id_, _script(_ROW_JS, provider, shown), by_value=False
    )
    if result is None or result.object_id is None or result.subtype == "null":
        return None
    node = await tab.send(cdp.dom.describe_node(object_id=result.object_id))
    return nodriver_element.create(node, tab)
