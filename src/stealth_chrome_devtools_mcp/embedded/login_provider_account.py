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
3. each page of the provider that the browser then reaches is read, from the browser's
   own URL (never page script) and only when its origin is exactly the provider's
   (:func:`login_providers.owns`). The provider is reached in the SAME tab or, as most
   sites' buttons do, in a POP-UP window the tab opened: such a window is kept open
   for the login (:func:`login_seal.keep_popups`), read exactly like the tab while it
   is on the provider's origin, and closed before the login ends. A button that opens
   no window and moves the tab nowhere is ``provider_window_missing``:

   * its chooser lists the signed-in accounts: the row whose account is the entry's,
     whole and with no regard to case, is pressed; none is ``needs_user`` naming only
     HOW MANY accounts were offered; a listed account the chooser calls signed out is
     the provider being signed out;
   * it asks who to sign in (an identifier box and no chooser): the provider is signed
     out, ``needs_user``;
   * it asks for a password or another check (``reauth_path``, a password box):
     ``needs_user``;
   * a consent screen: its button is pressed only when the entry says
     ``allow_consent``, else ``needs_user``;
4. back on the site's hosts the site's home page is asked again
   (:func:`login_discover.signed_in`): ``logged_in`` only when it shows a session.

**Nothing is ever typed**: not on the provider's pages and not on the site's. The only
inputs are presses (a button, an account row, a consent button), each through the click
tool's one synthetic click (:func:`click_target.synthetic_click`) on a page whose URL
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
from dataclasses import dataclass
from typing import TYPE_CHECKING

from nodriver import cdp
from nodriver.core import element as nodriver_element

from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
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
    vault_site,
)
from stealth_chrome_devtools_mcp.embedded.click_target import InputSent, synthetic_click
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.login_frames import origin_allowed
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

if TYPE_CHECKING:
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
_TRIES = 3
_ROWS_MAX = 50

#: What the provider's page shows, as the isolated world sees it (``why`` of
#: ``login_form.LIB_JS`` is the one definition of a control a person could use):
#: whether a password box and an identifier box are usable, and the chooser's rows
#: with the account each names and the words it says. Nothing else leaves the page.
_PAGE_JS = (
    "(() => {"
    + login_form.LIB_JS
    + """
const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim().slice(0, 120);
const matches = native(Element, 'matches');
const rows = Array.from(document.querySelectorAll(__ROWS__))
    .filter((el) => why(el) === '').slice(0, __MAX__);
return {
    password: passwords.length > 0,
    identifier: inputs.some((el) => matches.call(el, __IDENTIFIER__)),
    rows: rows.map((el) => ({
        account: clean(attrOf.call(el, __ATTR__)),
        text: clean(textIn(el)),
    })),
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


def unconfirmed(why: str) -> str:
    return f"the provider sent the browser back, but {why}; look at it"


# ----------------------------------------------------------------------- the login


async def run(
    browser_manager: BrowserManager,
    instance_id: str,
    label: str,
    entry: dict[str, object],
) -> login_flow.LoginResult:
    """Sign ``label``'s provider login in to ``instance_id``'s browser (the module doc).
    ``{"outcome", "label", "detail", "closed_devtools_windows"}``; ``ToolError`` for a
    refusal of the sealed tab (a browser or a page that fails a guard)."""
    provider = login_providers.PROVIDERS.get(str(entry.get("provider")))
    if provider is None:  # a vault edited by hand: nothing is pressed
        raise ToolError(
            "this login names a provider this release does not read: "
            f"{login_providers.provider_problem(entry.get('provider'))}"
        )
    login_trace.note(provider=provider.name)
    login_seal.keep_popups(instance_id)
    try:
        answer, windows, closed = await login_flow.sealed(
            browser_manager,
            instance_id,
            lambda tab: _drive(tab, entry, provider, instance_id),
        )
    finally:
        login_seal.stop_keeping(instance_id)
    result = login_flow._answer(label, answer[0], answer[1], windows)
    if not closed:
        result["detail"] = f"{result['detail']}{login_flow.UNCLOSED_NOTE}"
    return result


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


async def _press_button(tab: Tab, provider: login_providers.Provider) -> bool:
    """Press the page's control that signs in with the provider; ``False`` when it is
    gone (or never could be pressed) after a few readings."""
    for _ in range(_TRIES):
        found = _buttons(await login_form.link_records(tab), provider)
        element = await login_form.link_element(tab, found[0]) if found else None
        if element is not None:
            login_trace.note(button=login_trace.page_text(found[0].get("text"), 60))
            await debug_port_guard.verify_clean(tab.browser)
            if await synthetic_click(element, "the sign-in-with button", InputSent()):
                return True
        await asyncio.sleep(POLL_S)
    return False


async def _drive(
    tab: Tab,
    entry: dict[str, object],
    provider: login_providers.Provider,
    instance_id: str,
) -> tuple[str, str]:
    """:func:`_go`, then every window of the provider it opened is closed."""
    try:
        return await _go(tab, entry, provider, instance_id)
    finally:
        await tab_open.close_kept_popups(tab.browser, instance_id)


async def _go(
    tab: Tab,
    entry: dict[str, object],
    provider: login_providers.Provider,
    instance_id: str,
) -> tuple[str, str]:
    site = str(entry["site"])
    scope = vault_site.DiscoveryHosts(site)  # nothing is typed: the site's own hosts
    start = str(entry.get("login_url") or f"https://{site}/")
    home = login_home.root(start)
    ops = login_flow.ops(tab, scope, home, site)
    ops = ops._replace(allowed=login_identity.Gate(ops.allowed, scope))
    signed, walk = await login_session.already(ops, home)
    if signed:
        return "already_logged_in", signed
    login_flow._at(f"looking for the button that signs in with {provider.name}")
    found = await login_discover.discover(
        walk._replace(found=lambda page: _has_button(page, provider)),
        start,
        scope,
        login_discover.SITE_BUDGET_S,
    )
    if not isinstance(found, login_discover.Found):
        why = found.host if isinstance(found, login_discover.Blocked) else found
        if why == login_discover.NO_FORM:
            why = "no page that was looked at has one"
        return "needs_user", no_button(provider, str(why))
    login_flow._at(f"pressing the button that signs in with {provider.name}")
    before = await login_flow._main(tab)
    if not await _press_button(tab, provider):
        return "needs_user", no_button(provider, "it went away before it was pressed")
    return await _Through(tab, entry, provider, scope, instance_id, before).run()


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

    async def run(self) -> tuple[str, str]:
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
            elif self.seen and origin_allowed(url, self.scope):
                steady = steady + 1 if page == settled else 1
                settled = page
                if steady >= BACK_POLLS:
                    return await self._back(url)
            else:
                settled, steady = None, 0
            if (done := await self._windows()) is not None:
                return done
            if not self.moved and time.monotonic() - started >= WINDOW_S:
                return "needs_user", window_missing(self.provider)
            if time.monotonic() >= deadline:
                return "needs_user", (
                    unreadable(self.provider) if self.seen else unreached(self.provider)
                )
            await asyncio.sleep(POLL_S)

    async def _windows(self) -> tuple[str, str] | None:
        """The pop-up windows the tab opened (kept open for this login by
        :mod:`login_seal`): each one on the provider's origin is read and answered
        like the tab; any other stays as it is, sealed, until the login ends."""
        kept = login_seal.kept_popups(self.instance_id)
        if not kept:
            return None
        browser = self.tab.browser
        await tab_open.update_targets(browser)
        for target in kept:
            window = tab_open.find(browser, target)
            if window is None:  # it closed itself: the opener goes on alone
                continue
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
                if (done := await self._on_provider(window, url, loader)) is not None:
                    return done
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
        return await self._consent(tab, here)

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
        if element is not None:
            await self._press(tab, element, "an account row", here)
        return None

    async def _consent(self, tab: Tab, here: tuple[str, str]) -> tuple[str, str] | None:
        records = await login_form.link_records(tab)
        found = [
            record
            for record in records
            if self.provider.consent.search(str(record.get("text") or ""))
        ]
        if not found:
            return None  # a page this login does not read yet: it may still be drawn
        if self.entry.get("allow_consent") is not True:
            return "needs_user", consent(self.provider)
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
        return await synthetic_click(element, what, InputSent())

    async def _back(self, url: str) -> tuple[str, str]:
        """The browser is back on the site: ask its home page, as every login does."""
        login_flow._at("checking the site's home page for a signed-in session")
        home = login_home.root(url)
        ops = login_flow.ops(self.tab, self.scope, home, self.scope.site)
        why = await login_discover.signed_in(ops, home)
        if why is not None:
            return "needs_user", unconfirmed(why)
        return "logged_in", (
            f"signed in through {self.provider.name}, which this browser was already "
            "signed in at (nothing was typed), and the site's home page offers no "
            "sign-in"
        )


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
