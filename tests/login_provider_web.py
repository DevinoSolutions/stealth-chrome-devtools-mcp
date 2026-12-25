"""A scripted web for driving ``login_provider_account._go`` with no browser.

Each page is a dict (or a function of the web, for a page that changes once the visitor
is signed in): ``state`` is what the form probe reads, ``links`` the visible controls,
``anchors`` every anchor of the document, and, for a page of the provider, ``provider``
is what ``_read`` would report (``rows``, ``identifier``, ``password``, ``named``). A
control that moves the tab carries ``goes``. A page whose URL is loaded as ``signs_in``
signs the visitor in. ``redirects`` maps a URL to the one the browser ends on.

Everything that touches Chrome (navigate, the form probe, the controls, the one real
click, the frame tree, the page read, the pop-up list) is replaced by this web; the flow
under test (the walk, the gate, the provider's pages, the way back) is the real one.
"""

from __future__ import annotations

from types import SimpleNamespace

from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
    login_discover,
    login_flow,
    login_form,
    login_session,
)
from stealth_chrome_devtools_mcp.embedded import (
    login_provider_account as account,
)

NO_FORM = dict.fromkeys(login_form.PROBE_KEYS, False)
SITE = "shop.example"
HOME = f"https://{SITE}/"
GOOGLE = "https://accounts.google.com"
OWNER = "owner@example.test"
OTHER = "other@example.test"


def link(text, href=None, goes=None, **more):
    return {
        "index": more.pop("index", 0),
        "text": text,
        "label": "",
        "title": "",
        "href": href,
        **({"goes": goes} if goes else {}),
        **more,
    }


def anchor(text, href):
    return {"text": text, "label": "", "title": "", "href": href}


class Web:
    def __init__(self, pages, redirects=None):
        self.pages, self.redirects = pages, redirects or {}
        self.url = "about:blank"
        self.signed = False
        self.visits: list[str] = []
        self.clicks: list[str] = []  #: synthetic clicks (the walk's own)
        self.pressed: list[tuple[str, str]] = []  #: real presses: (what, words)
        self.reads: list[str] = []  #: the URL of every page whose controls were read
        self.loads = 0  #: every load is a new document (the loader id changes)

    def page(self):
        page = self.pages.get(self.url, {})
        return page(self) if callable(page) else page

    def _land(self, url):
        raw = self.pages.get(url, {})
        if not callable(raw) and raw.get("signs_in"):
            self.signed = True
        self.url = self.redirects.get(url, url)
        self.loads += 1

    async def navigate(self, _tab, url):
        self.visits.append(url)
        self._land(url)
        return None if self.url in self.pages else "net::ERR_NAME_NOT_RESOLVED"

    async def probe(self, _tab, frame_id=None):
        return {**NO_FORM, **self.page().get("state", {})}

    async def main(self, _tab):
        return self.url, f"loader:{self.loads}"

    async def records(self, _tab):
        self.reads.append(self.url)
        return list(self.page().get("links", []))

    async def anchors(self, _tab):
        return list(self.page().get("anchors", []))

    async def element(self, _tab, record):
        return record

    async def synthetic(self, element, _what, ledger):
        self.clicks.append(str(element.get("text")))
        self._land(element["goes"])
        return True

    def presses(self):
        """What was pressed on the provider's pages (not the site's own button)."""
        return [p for p in self.pressed if p[0] != "the sign-in-with button"]

    async def read(self, _tab, _provider):
        provider = self.page().get("provider")
        if provider is None:
            return None
        return {
            "password": False,
            "identifier": False,
            "rows": [],
            "named": [],
            **provider,
        }

    async def row(self, _tab, _provider, shown):
        for row in self.page().get("provider", {}).get("rows", []):
            if row["account"] == shown:
                return row
        return None

    async def press(self, _tab, element, what):
        self.pressed.append((what, str(element.get("account") or element.get("text"))))
        if element.get("goes"):
            self._land(element["goes"])
        return True

    async def no_frames(self, _tab, _provider):
        return False

    async def verified(self, _browser):
        return None


def install(monkeypatch, pages, redirects=None):
    """The web, with everything that touches Chrome replaced by it and every wait made
    short."""
    web = Web(pages, redirects)
    monkeypatch.setattr(login_flow, "_navigate", web.navigate)
    monkeypatch.setattr(login_flow, "_main", web.main)
    monkeypatch.setattr(login_form, "probe", web.probe)
    monkeypatch.setattr(login_form, "link_records", web.records)
    monkeypatch.setattr(login_form, "link_element", web.element)
    monkeypatch.setattr(login_form, "frame_count", _zero)
    monkeypatch.setattr(login_session, "anchors", web.anchors)
    monkeypatch.setattr(login_discover, "synthetic_click", web.synthetic)
    monkeypatch.setattr(account, "_read", web.read)
    monkeypatch.setattr(account, "_row", web.row)
    monkeypatch.setattr(account, "_press_element", web.press)
    monkeypatch.setattr(account, "_in_frame", web.no_frames)
    monkeypatch.setattr(debug_port_guard, "verify_clean", web.verified)
    for module, name, value in (
        (account, "POLL_S", 0.0),
        (account, "BACK_POLLS", 2),
        (account, "UNSEEN_POLLS", 2),
        (account, "THROUGH_S", 5.0),
        (account, "WINDOW_S", 2.0),
        (account, "UNREAD_S", 1.0),
        (login_flow, "POLL_S", 0.0),
        (login_session, "POLL_S", 0.0),
        (login_session, "WAIT_S", 0.2),
        (login_discover, "POLL_S", 0.0),
        (login_discover, "WAIT_S", 0.05),
        (login_discover, "DRAW_S", 0.0),
        (login_discover, "SETTLE_S", 0.0),
        (login_discover, "CONFIRM_WAIT_S", 0.5),
    ):
        monkeypatch.setattr(module, name, value)
    return web


async def _zero(_tab):
    return 0


def tab():
    """A tab that is nothing but its target id and a browser to name."""
    return SimpleNamespace(
        browser=SimpleNamespace(), target=SimpleNamespace(target_id="T-login")
    )


def entry(account_name=OWNER, **more):
    return {
        "kind": "provider",
        "site": SITE,
        "provider": "google",
        "account": account_name,
        "allow_consent": False,
        **more,
    }


def signed_home(web):
    """The site's home page: a visitor who is signed in sees a sign-out control."""
    if web.signed:
        return {
            "links": [link("Orders", f"{HOME}orders", index=0)],
            "anchors": [anchor("Sign out", f"{HOME}logout")],
        }
    return {"links": [link("Sign in", f"{HOME}auth/google", index=0)]}
