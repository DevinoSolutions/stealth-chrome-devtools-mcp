"""Finding the sign-in form for a login that names only its site (T-22231).

No browser. :func:`login_form.rank_links` is pure, and ``login_flow._find_form`` is run
against a tiny scripted web: each page has the probe the form detector would give, the
links and buttons it shows, and where a pressed button leads. The primitives that touch
Chrome (navigate, probe, read the links, press) are replaced by that web; the choices
under test (the order of the attempts, the host gate, the hop limit, the failure) are
the real ones.
"""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import login_flow, login_form, vault_site
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

HOME = "https://amazon.ca/"
SIGN_IN = "https://www.amazon.ca/ap/signin"
NO_FORM = dict.fromkeys(
    ("username", "password", "otp", "password_has_value", "error"), False
)
USERNAME_STEP = {**NO_FORM, "username": True}
BOTH = {**NO_FORM, "username": True, "password": True}


def link(text="Sign in", href=None, index=0, **more):
    return {
        "index": index,
        "text": text,
        "label": "",
        "title": "",
        "href": href,
        **more,
    }


def anchor(text, href, index=0):
    return link(text, href, index)


# ------------------------------------------------------------------ ranking


def _everything(_href):
    return True


@pytest.mark.parametrize(
    "text",
    [
        "Sign in", "Sign In", "SIGN IN", "Log in", "Login", "Log-in", "Signin",
        "Hello, sign in", "Se connecter", "Connexion", "Iniciar sesión",
        "Anmelden", "Accedi", "Inloggen", "My account",
    ],
)  # fmt: skip
def test_text_that_looks_like_signing_in_is_a_candidate(text):
    assert login_form.rank_links([link(text)], _everything) == [link(text)]


@pytest.mark.parametrize(
    "text",
    [
        "Sign up", "Register", "Create account", "Sign out", "Log out", "Logout",
        "Sign in with Google", "Continue with Apple", "Sign in using Facebook",
        "Forgot your password?", "Subscribe", "Home", "Cart", "",
    ],
)  # fmt: skip
def test_text_that_is_not_a_way_in_is_not(text):
    assert login_form.rank_links([link(text)], _everything) == []


def test_the_aria_label_and_the_href_count_too():
    icon = {"index": 0, "text": "", "label": "Sign in", "title": "", "href": None}
    titled = {"index": 1, "text": "", "label": "", "title": "Log in", "href": None}
    by_href = link("", "https://example.com/users/sign_in", 2)
    got = login_form.rank_links([icon, titled, by_href], _everything)
    assert [r["index"] for r in got] == [0, 1, 2]  # the href alone ranks last


def test_the_likeliest_comes_first_and_ties_keep_document_order():
    records = [
        link("Account", "https://example.com/account", 0),
        link("Sign in", "https://example.com/login", 1),
        link("Sign in", "https://example.com/login2", 2),
        link("Sign in or register", "https://example.com/x", 3),
    ]
    got = login_form.rank_links(records, _everything)
    assert [r["index"] for r in got] == [1, 2, 3, 0]


def test_an_anchor_whose_target_fails_the_gate_is_dropped_but_a_button_is_kept():
    off = anchor("Sign in", "https://evil.example/login", 0)
    button = link("Log in", None, 1)
    script = link("Sign in", "javascript:void(0)", 2)
    on = anchor("Sign in", "https://www.amazon.ca/ap/signin", 3)
    hosts = vault_site.SiteHosts("amazon.ca")
    got = login_form.rank_links(
        [off, button, script, on], lambda h: login_flow.origin_allowed(h, hosts)
    )
    assert [r["index"] for r in got] == [3, 1, 2]  # the better target first


# ------------------------------------------------------------------ the scripted web


class Web:
    """Pages by URL; ``redirects`` maps a URL to the one the browser ends on."""

    def __init__(self, pages, redirects=None):
        self.pages, self.redirects = pages, redirects or {}
        self.url = "about:blank"
        self.visits: list[str] = []
        self.clicks: list[str] = []
        self.reads = 0

    def page(self):
        return self.pages.get(self.url, {})

    async def navigate(self, _tab, url):
        self.visits.append(url)
        self.url = self.redirects.get(url, url)
        return None if self.url in self.pages else "net::ERR_NAME_NOT_RESOLVED"

    async def probe(self, _tab, frame_id=None):
        return {**NO_FORM, **self.page().get("state", {})}

    async def main(self, _tab):
        return self.url, "loader"

    async def records(self, _tab):
        self.reads += 1
        return self.page().get("links", [])

    async def element(self, _tab, record):
        return record

    async def click(self, element, _selector, ledger):
        assert ledger.sent is False
        self.clicks.append(element["text"])
        self.url = element["goes"]
        return True


@pytest.fixture
def web(monkeypatch):
    def make(pages, redirects=None):
        site = Web(pages, redirects)
        monkeypatch.setattr(login_flow, "_navigate", site.navigate)
        monkeypatch.setattr(login_flow, "_main", site.main)
        monkeypatch.setattr(login_form, "probe", site.probe)
        monkeypatch.setattr(login_form, "link_records", site.records)
        monkeypatch.setattr(login_form, "link_element", site.element)
        monkeypatch.setattr(login_flow, "synthetic_click", site.click)
        return site

    monkeypatch.setattr(login_flow, "POLL_S", 0.0)
    monkeypatch.setattr(login_flow, "FIELD_WAIT_S", 0.05)
    monkeypatch.setattr(login_flow, "DISCOVER_WAIT_S", 0.05)
    return make


def site_entry(**more):
    return {"kind": "password", "site": "amazon.ca", **more}


def url_entry(login_url, hosts, site="amazon.ca"):
    return {
        "kind": "password",
        "site": site,
        "login_url": login_url,
        "hosts": hosts,
    }


async def find(entry):
    return await login_flow._find_form(None, entry, vault_site.hosts_of(entry))


# ------------------------------------------------------------------ a site, no URL


async def test_a_home_page_that_already_shows_the_form_is_used(web):
    site = web({HOME: {"state": BOTH}})
    found = await find(site_entry())
    assert found == (BOTH, HOME, HOME)
    assert site.visits == [HOME]


async def test_the_sign_in_link_is_followed_to_the_form(web):
    """Amazon's shape: the home page has a link, the sign-in page asks for the email
    first. The page the form was found on is where a later visit goes back to."""
    site = web(
        {
            HOME: {"links": [anchor("Hello, sign in", SIGN_IN)]},
            SIGN_IN: {"state": USERNAME_STEP},
        }
    )
    found = await find(site_entry())
    assert found == (USERNAME_STEP, SIGN_IN, SIGN_IN)
    assert site.visits == [HOME, SIGN_IN]


async def test_a_redirect_to_a_subdomain_of_the_site_is_followed(web):
    site = web(
        {"https://www.amazon.ca/": {"state": BOTH}}, {HOME: "https://www.amazon.ca/"}
    )
    found = await find(site_entry())
    assert found.url == "https://www.amazon.ca/"
    assert site.visits == [HOME]


async def test_a_button_with_no_target_is_pressed(web):
    site = web(
        {
            HOME: {"links": [link("Log in", None, goes="https://amazon.ca/login")]},
            "https://amazon.ca/login": {"state": BOTH},
        }
    )
    found = await find(site_entry())
    assert found.form_url == "https://amazon.ca/login"
    assert site.clicks == ["Log in"]
    assert site.visits == [HOME]


async def test_the_second_hop_is_followed_too(web):
    web(
        {
            HOME: {"links": [anchor("Account", "https://amazon.ca/account")]},
            "https://amazon.ca/account": {"links": [anchor("Log in", SIGN_IN)]},
            SIGN_IN: {"state": BOTH},
        }
    )
    assert (await find(site_entry())).form_url == SIGN_IN


async def test_a_link_to_another_site_is_never_followed(web):
    site = web(
        {
            HOME: {
                "links": [
                    anchor("Sign in", "https://evil.example/login", 0),
                    anchor("Sign in", "https://amazon.ca.evil.com/login", 1),
                    anchor("Sign in", "https://evilamazon.ca/login", 2),
                    anchor("Sign in", "http://amazon.ca/login", 3),
                ]
            },
        }
    )
    with pytest.raises(ToolError, match=r"amazon\.ca.*--login-url"):
        await find(site_entry())
    assert site.visits == [HOME]  # nothing was opened but the home page


async def test_a_page_that_left_the_site_is_not_read_for_links(web):
    site = web(
        {"https://evil.example/": {"links": [anchor("Sign in", SIGN_IN)]}},
        {HOME: "https://evil.example/"},
    )
    with pytest.raises(ToolError, match="outside the site"):
        await find(site_entry())
    assert site.reads == 0


async def test_nothing_found_is_an_error_naming_the_site_and_the_way_out(web):
    web({HOME: {"links": [link("Pricing", "https://amazon.ca/pricing")]}})
    with pytest.raises(ToolError) as caught:
        await find(site_entry(site="amazon.ca"))
    message = str(caught.value)
    assert "amazon.ca" in message
    assert "--login-url" in message


async def test_a_home_page_that_cannot_load_is_the_same_error(web):
    web({})
    with pytest.raises(ToolError, match="could not be loaded"):
        await find(site_entry())


async def test_the_walk_stops_after_three_steps(web):
    pages = {HOME: {"links": [anchor("Sign in", "https://amazon.ca/s1")]}}
    for step in range(1, 7):
        pages[f"https://amazon.ca/s{step}"] = {
            "links": [anchor("Sign in", f"https://amazon.ca/s{step + 1}")]
        }
    site = web(pages)
    with pytest.raises(ToolError, match="within 3 steps"):
        await find(site_entry())
    assert site.visits == [HOME, *(f"https://amazon.ca/s{n}" for n in (1, 2, 3))]


async def test_a_link_that_leads_back_is_not_followed_twice(web):
    site = web({HOME: {"links": [anchor("Sign in", HOME)]}})
    with pytest.raises(ToolError):
        await find(site_entry())
    assert site.visits.count(HOME) == 2  # the first open, and the one step


# ------------------------------------------------------------------ a login URL


LOGIN = "https://accounts.example.com/signin"


async def test_the_login_url_is_tried_first_and_the_home_page_not_at_all(web):
    site = web({LOGIN: {"state": BOTH}, "https://example.com/": {"state": BOTH}})
    entry = url_entry(LOGIN, ["accounts.example.com", "example.com"], "example.com")
    assert await find(entry) == (BOTH, LOGIN, LOGIN)
    assert site.visits == [LOGIN]


async def test_a_login_url_with_no_form_falls_back_to_the_home_page(web):
    site = web(
        {
            LOGIN: {},
            "https://example.com/": {
                "links": [anchor("Log in", "https://example.com/new")]
            },
            "https://example.com/new": {"state": BOTH},
        }
    )
    entry = url_entry(LOGIN, ["accounts.example.com", "example.com"], "example.com")
    found = await find(entry)
    assert found.form_url == "https://example.com/new"
    assert site.visits[:2] == [LOGIN, "https://example.com/"]


async def test_the_fallback_never_widens_the_entry(web):
    """The home page's host is not one the entry may be typed on: it is not opened,
    and the login URL's own outcome stands."""
    site = web({LOGIN: {}, "https://example.com/": {"state": BOTH}})
    entry = url_entry(LOGIN, ["accounts.example.com"], "example.com")
    assert (await find(entry))[0] == "needs_user"
    assert site.visits == [LOGIN]


async def test_a_fallback_that_finds_nothing_leaves_the_login_urls_outcome(web):
    web({LOGIN: {}, "https://example.com/": {}})
    entry = url_entry(LOGIN, ["accounts.example.com", "example.com"], "example.com")
    outcome, detail = await find(entry)
    assert outcome == "needs_user"
    assert "no username or password field" in detail


async def test_a_login_page_that_sends_us_on_is_already_logged_in_as_before(web):
    site = web(
        {LOGIN: {}, "https://accounts.example.com/home": {}},
        {LOGIN: "https://accounts.example.com/home"},
    )
    entry = url_entry(LOGIN, ["accounts.example.com", "example.com"], "example.com")
    assert (await find(entry))[0] == "already_logged_in"
    assert site.visits == [LOGIN]  # no fallback for a page that moved on


async def test_a_login_url_that_cannot_load_is_needs_user_as_before(web):
    site = web({})
    entry = url_entry(LOGIN, ["accounts.example.com"])
    outcome, detail = await find(entry)
    assert outcome == "needs_user"
    assert "could not be loaded" in detail
    assert site.visits == [LOGIN]


async def test_a_hand_edited_site_that_cannot_limit_a_password_types_nothing():
    entry = {"kind": "password", "site": "com", "username": "u", "password": "p"}
    with pytest.raises(ToolError, match="cannot limit a password"):
        await login_flow._sealed_login(None, entry)
