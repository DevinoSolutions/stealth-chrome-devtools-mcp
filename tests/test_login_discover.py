"""Finding the sign-in form for a login that names only its site (T-22231).

No browser. :func:`login_form.rank_links` is pure, and ``login_flow._find_form`` is run
against a tiny scripted web: each page has the probe the form detector would give, the
links and buttons it shows, and where a pressed button leads. The primitives that touch
Chrome (navigate, probe, read the links, press) are replaced by that web; the choices
under test (the order of the attempts, the host gate, the hop limit, what counts as the
form, the failure) are the real ones.
"""

from __future__ import annotations

import time
from unittest import mock

import pytest
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    login_cause,
    login_discover,
    login_flow,
    login_form,
    login_launch,
    login_pin,
    login_session,
    login_signout,
    login_trace,
    vault_site,
)
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError

HOME = "https://amazon.ca/"
SIGN_IN = "https://www.amazon.ca/ap/signin"
NO_FORM = dict.fromkeys(login_form.PROBE_KEYS, False)
#: What a real sign-in step looks like to the probe.
USERNAME_STEP = {**NO_FORM, "username": True, "username_hinted": True}
BOTH = {**USERNAME_STEP, "password": True}
#: What a page that is NOT a sign-in form looks like.
NEWSLETTER = {**NO_FORM, "username": True}  # an email box, no autocomplete=username
POSTCODE = {**NO_FORM, "otp": True}  # a numeric field of a few digits, read as a code
SIGN_UP = {**BOTH, "password_new": True}  # autocomplete=new-password
SIGN_UP_CONFIRM = {
    **NO_FORM,
    "username": True,
    "password": True,
    "password_multi": True,
}


@pytest.fixture(autouse=True)
def _no_frames(monkeypatch):
    """These tests have no tab to count frames on: a page with none."""

    async def count(_tab):
        return 0

    monkeypatch.setattr(login_form, "frame_count", count)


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
    hosts = vault_site.default_hosts("amazon.ca")
    got = login_form.rank_links(
        [off, button, script, on], lambda h: login_flow.origin_allowed(h, hosts)
    )
    assert [r["index"] for r in got] == [3, 1, 2]  # the better target first


def test_a_control_that_submits_a_form_is_never_a_candidate_but_still_an_offer():
    """T-24029: a "Sign in" submit button sends the fields of its form, empty ones
    included. Not ranked, so never pressed; the page still offers to sign in."""
    submit = link("Sign in", None, 0, submits=True)
    menu = link("Log in", None, 1, submits=False)
    assert login_form.rank_links([submit, menu], _everything) == [menu]
    assert login_form.rank_links([submit], _everything) == []
    assert login_form.offers_sign_in([submit]) is True


def test_an_anchor_whose_target_could_not_be_resolved_is_dropped_not_pressed():
    """An SVG ``<a>`` whose ``href`` the page script could not turn into a URL reads
    ``''``. It is an anchor, so it is never pressed like a button."""
    svg = anchor("Sign in", "", 0)
    assert login_form.rank_links([svg], _everything) == []


# ------------------------------------------------------------------ the scripted web


class Web:
    """Pages by URL; ``redirects`` maps a URL to the one the browser ends on."""

    def __init__(self, pages, redirects=None):
        self.pages, self.redirects = pages, redirects or {}
        self.url = "about:blank"
        self.visits: list[str] = []
        self.clicks: list[str] = []
        self.probed: list[str] = []
        self.reads: list[str] = []
        self.refuse: Exception | None = None

    def page(self):
        return self.pages.get(self.url, {})

    async def navigate(self, _tab, url):
        if self.refuse is not None:
            raise self.refuse
        self.visits.append(url)
        self.url = self.redirects.get(url, url)
        return None if self.url in self.pages else "net::ERR_NAME_NOT_RESOLVED"

    async def probe(self, _tab, frame_id=None):
        self.probed.append(self.url)
        return {**NO_FORM, **self.page().get("state", {})}

    async def main(self, _tab):
        return self.url, "loader"

    async def records(self, _tab):
        self.reads.append(self.url)
        links = self.page().get("links", [])
        return links() if callable(links) else links  # a page that changes as read

    async def element(self, _tab, record):
        return record

    async def click(self, element, _selector, ledger):
        assert ledger.sent is False
        self.clicks.append(element["text"])
        self.url = element["goes"]
        return True


async def _no_anchors(self, _tab):
    return []  # a page of this fake has no anchor beyond its records (login_session)


Web.anchors = _no_anchors


@pytest.fixture
def web(monkeypatch):
    def make(pages, redirects=None):
        site = Web(pages, redirects)
        monkeypatch.setattr(login_flow, "_navigate", site.navigate)
        monkeypatch.setattr(login_flow, "_main", site.main)
        monkeypatch.setattr(login_form, "probe", site.probe)
        monkeypatch.setattr(login_form, "link_records", site.records)
        monkeypatch.setattr(login_form, "link_element", site.element)
        monkeypatch.setattr(login_session, "anchors", site.anchors)
        monkeypatch.setattr(login_discover, "synthetic_click", site.click)
        return site

    monkeypatch.setattr(login_flow, "POLL_S", 0.0)
    monkeypatch.setattr(login_session, "POLL_S", 0.0)
    monkeypatch.setattr(login_session, "WAIT_S", 0.05)
    monkeypatch.setattr(login_flow, "FIELD_WAIT_S", 0.05)
    monkeypatch.setattr(login_flow, "RELOAD_WAIT_S", 0.05)
    monkeypatch.setattr(login_discover, "POLL_S", 0.0)
    monkeypatch.setattr(login_discover, "WAIT_S", 0.05)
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


async def find(entry, hosts=None):
    hosts = vault_site.hosts_of(entry) if hosts is None else hosts
    return await login_flow._find_form(None, entry, hosts)


def gave_up(found):
    """``(outcome, detail)`` of a walk that found no form."""
    assert isinstance(found, tuple), found
    return found


# ------------------------------------------------------------------ a site, no URL


async def test_a_home_page_that_already_shows_the_form_is_used(web):
    site = web({HOME: {"state": BOTH}})
    found = await find(site_entry())
    assert found == (BOTH, HOME, HOME, HOME)  # the walk started where it ended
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
    assert found == (USERNAME_STEP, SIGN_IN, SIGN_IN, HOME)
    assert site.visits == [HOME, SIGN_IN]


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


@pytest.mark.parametrize("username", ["", "alice", "+15195550123"])
async def test_a_row_naming_somebody_elses_address_is_never_a_way_in(web, username):
    """A page that lists the accounts it remembers: with a username that is no e-mail
    address there is no row of ours to press, and another person's row (the page's way
    "in" as them) must still never be ranked or followed."""
    other = "https://www.amazon.ca/ap/signin?remembered=bob"
    site = web(
        {
            HOME: {"links": [anchor("Sign in as bob@example.test", other)]},
            other: {"state": BOTH},
        }
    )
    entry = site_entry(**({"username": username} if username else {}))
    found = await find(entry)
    assert site.visits == [HOME], found  # the row was never opened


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
    outcome, detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user"
    assert "amazon.ca" in detail
    assert "--login-url" in detail
    assert site.visits == [HOME]  # nothing was opened but the home page


async def test_nothing_found_is_the_needs_user_outcome_naming_the_site_and_the_way_out(
    web,
):
    """The ONE convention: a page that is not what was hoped is an outcome, for an
    entry with a login URL and for one without."""
    web({HOME: {"links": [link("Pricing", "https://amazon.ca/pricing")]}})
    outcome, detail = gave_up(await find(site_entry(site="amazon.ca")))
    assert outcome == "needs_user"
    assert "no sign-in form was found on amazon.ca" in detail
    assert "--login-url" in detail


async def test_a_home_page_that_cannot_load_is_the_same_outcome(web):
    web({})
    outcome, detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user"
    assert "could not be loaded" in detail


async def test_the_walk_stops_after_three_steps(web):
    pages = {HOME: {"links": [anchor("Sign in", "https://amazon.ca/s1")]}}
    for step in range(1, 7):
        pages[f"https://amazon.ca/s{step}"] = {
            "links": [anchor("Sign in", f"https://amazon.ca/s{step + 1}")]
        }
    site = web(pages)
    outcome, detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user" and "within 3 steps" in detail
    assert site.visits == [HOME, *(f"https://amazon.ca/s{n}" for n in (1, 2, 3))]


async def test_a_link_that_leads_back_is_not_followed_twice(web):
    site = web({HOME: {"links": [anchor("Sign in", HOME)]}})
    gave_up(await find(site_entry()))
    assert site.visits.count(HOME) == 2  # the first open, and the one step


# ------------------------------------------------------------------ HIGH-1: whose page


UGC = "https://attacker.medium.com/login"


def medium_entry():
    return site_entry(site="medium.com")


async def test_a_ugc_subdomain_link_that_outranks_the_sites_own_button_is_not_followed(
    web,
):
    """The reviewer's scenario: a page lets anyone create ``attacker.medium.com`` and
    its link reads exactly "Sign in"; the site's own control is a plainer button. The
    link ranks first, is a subdomain of the site, and must still never be opened."""
    site = web(
        {
            "https://medium.com/": {
                "links": [
                    anchor("Sign in", UGC, 0),
                    link("Account", None, 1, goes="https://medium.com/m/signin"),
                ]
            },
            "https://medium.com/m/signin": {"state": BOTH},
        }
    )
    hosts = vault_site.hosts_of(medium_entry())
    found = await find(medium_entry(), hosts)
    assert found.form_url == "https://medium.com/m/signin"
    assert UGC not in site.visits
    assert "attacker.medium.com" not in hosts  # a scraped host never joins the gate


async def test_a_link_to_a_subdomain_the_page_is_not_on_is_not_followed(web):
    """Only the site, ``www.<site>`` and the host of the page itself: ``accounts.`` is
    in the site and still not a link target."""
    site = web(
        {HOME: {"links": [anchor("Sign in", "https://accounts.amazon.ca/signin")]}}
    )
    outcome, _detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user"
    assert site.visits == [HOME]


async def test_a_link_to_the_host_the_page_is_already_on_is_followed(web):
    web(
        {
            "https://www.amazon.ca/": {
                "links": [anchor("Sign in", "https://www.amazon.ca/login")]
            },
            "https://www.amazon.ca/login": {"state": BOTH},
        },
        {HOME: "https://www.amazon.ca/"},
    )
    assert (await find(site_entry())).form_url == "https://www.amazon.ca/login"


async def test_a_redirect_from_the_site_to_www_signin_still_works(web):
    site = web({SIGN_IN: {"state": USERNAME_STEP}}, {HOME: SIGN_IN})
    hosts = vault_site.hosts_of(site_entry())
    found = await find(site_entry(), hosts)
    assert found.url == SIGN_IN
    assert site.visits == [HOME]
    assert login_flow.origin_allowed(SIGN_IN, hosts)


async def test_a_redirect_to_a_host_nobody_recorded_is_refused_and_names_the_command(
    web,
):
    """T-23723: a subdomain the site redirects to is NOT admitted by landing on it. The
    walk stops, nothing is typed, and the refusal names the one command that a person
    runs if it is this site's own sign-in host."""
    accounts = "https://accounts.amazon.ca/signin"
    site = web({accounts: {"state": USERNAME_STEP}}, {HOME: accounts})
    login_flow._LABEL.set("amazon")
    login_flow._SITE.set("amazon.ca")
    hosts = vault_site.hosts_of(site_entry())
    outcome, detail = gave_up(await find(site_entry(), hosts))
    assert outcome == "needs_user"
    assert detail == (
        "the sign-in is on accounts.amazon.ca, which this login does not allow (it may "
        "be typed on amazon.ca, www.amazon.ca only), so nothing was typed; if that is "
        "this site's own sign-in host, a person can run "
        "`stealthy login edit amazon --host amazon.ca --host www.amazon.ca "
        "--host accounts.amazon.ca`"
    )
    assert login_cause.of(outcome, detail) == "host_not_allowed"
    assert "accounts.amazon.ca" not in hosts  # landing on it admitted nothing
    assert hosts == ["amazon.ca", "www.amazon.ca"]
    assert site.visits == [HOME]


async def test_a_redirect_to_a_host_a_person_recorded_works(web):
    accounts = "https://accounts.amazon.ca/signin"
    web({accounts: {"state": USERNAME_STEP}}, {HOME: accounts})
    entry = site_entry(hosts=["amazon.ca", "www.amazon.ca", "accounts.amazon.ca"])
    hosts = vault_site.hosts_of(entry)
    found = await find(entry, hosts)
    assert found.url == accounts
    assert login_flow.origin_allowed(accounts, hosts)
    assert not login_flow.origin_allowed("https://other.amazon.ca/", hosts)


async def test_an_entry_from_before_hosts_were_recorded_still_reaches_www(web):
    """The owner's `amazon` shape: site-only, no ``hosts``, signs in on www."""
    site = web({SIGN_IN: {"state": USERNAME_STEP}}, {HOME: SIGN_IN})
    entry = site_entry()
    assert "hosts" not in entry
    assert vault_site.hosts_of(entry) == ["amazon.ca", "www.amazon.ca"]
    found = await find(entry)
    assert found.url == SIGN_IN
    assert site.visits == [HOME]


async def test_a_sign_in_link_to_an_unrecorded_host_of_the_site_is_a_refusal_too(web):
    site = web(
        {HOME: {"links": [anchor("Sign in", "https://accounts.amazon.ca/signin")]}}
    )
    login_flow._LABEL.set("amazon")
    login_flow._SITE.set("amazon.ca")
    outcome, detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user"
    assert "accounts.amazon.ca, which this login does not allow" in detail
    assert "`stealthy login edit amazon --host" in detail
    assert site.visits == [HOME]  # the link was not followed


async def test_a_redirect_that_leaves_the_site_is_not_read_for_links(web):
    site = web(
        {"https://evil.example/": {"links": [anchor("Sign in", SIGN_IN)]}},
        {HOME: "https://evil.example/"},
    )
    outcome, detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user" and "outside the site" in detail
    assert site.reads == []


async def test_the_walk_says_where_the_form_was_found(web):
    web({HOME: {"links": [anchor("Sign in", SIGN_IN)]}, SIGN_IN: {"state": BOTH}})
    login_flow._FORM_HOST.set("")
    await find(site_entry())
    assert login_flow._FORM_HOST.get() == "www.amazon.ca"


async def test_a_form_the_login_url_showed_is_not_a_walks_find(web):
    web({"https://accounts.example.com/signin": {"state": BOTH}})
    login_flow._FORM_HOST.set("")
    entry = url_entry(LOGIN, ["accounts.example.com"], "example.com")
    await find(entry)
    assert login_flow._FORM_HOST.get() == ""


# ------------------------------------------------------------------ MEDIUM-1: what counts


@pytest.mark.parametrize(
    ("state", "hop", "kind"),
    [
        (BOTH, 0, "form"),
        ({**NO_FORM, "password": True}, 0, "form"),
        (USERNAME_STEP, 0, "form"),  # autocomplete=username
        (NEWSLETTER, 0, "weak"),
        (NEWSLETTER, 1, "weak"),  # a guess from a lone field's words: on every page
        ({**NEWSLETTER, "username_strong": True}, 1, "form"),  # after a sign-in link
        (POSTCODE, 0, "no"),
        (POSTCODE, 1, "form"),  # a one-time-code step, after a link
        (SIGN_UP, 0, "no"),
        (SIGN_UP, 2, "no"),
        (SIGN_UP_CONFIRM, 0, "no"),
        ({**NO_FORM, "password": True, "password_new": True}, 1, "no"),
        (NO_FORM, 0, "no"),
    ],
)
def test_what_counts_as_the_sign_in_form(state, hop, kind):
    assert login_discover._kind(state, hop) == kind


async def test_a_newsletter_box_is_not_the_form_when_a_sign_in_link_exists(web):
    site = web(
        {
            HOME: {"state": NEWSLETTER, "links": [anchor("Sign in", SIGN_IN)]},
            SIGN_IN: {"state": USERNAME_STEP},
        }
    )
    found = await find(site_entry())
    assert found.form_url == SIGN_IN
    assert site.visits == [HOME, SIGN_IN]


async def test_a_newsletter_box_alone_is_taken_when_there_is_nothing_else(web):
    """No link to follow: the page's one username field is the best there is, and the
    login goes on (a wrong guess is a username typed, never a password)."""
    web({HOME: {"state": NEWSLETTER}})
    assert (await find(site_entry())).form_url == HOME


async def test_a_postcode_field_read_as_a_code_is_not_the_form(web):
    site = web(
        {
            HOME: {"state": POSTCODE, "links": [anchor("Log in", SIGN_IN)]},
            SIGN_IN: {"state": BOTH},
        }
    )
    assert (await find(site_entry())).form_url == SIGN_IN
    assert site.visits == [HOME, SIGN_IN]


async def test_a_postcode_field_alone_is_never_taken_from_the_home_page(web):
    web({HOME: {"state": POSTCODE}})
    outcome, _detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user"


@pytest.mark.parametrize("sign_up", [SIGN_UP, SIGN_UP_CONFIRM], ids=["new", "confirm"])
async def test_a_sign_up_form_is_never_the_form(web, sign_up):
    """Typing the password of a good login into a sign-up form gets it frozen."""
    site = web(
        {
            HOME: {"state": sign_up, "links": [anchor("Sign in", SIGN_IN)]},
            SIGN_IN: {"state": BOTH},
        }
    )
    assert (await find(site_entry())).form_url == SIGN_IN
    assert site.visits == [HOME, SIGN_IN]


@pytest.mark.parametrize("sign_up", [SIGN_UP, SIGN_UP_CONFIRM], ids=["new", "confirm"])
async def test_a_sign_up_form_with_no_link_to_follow_is_still_not_taken(web, sign_up):
    web({HOME: {"state": sign_up}})
    outcome, _detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user"


async def test_a_one_time_code_page_after_a_followed_link_is_the_codes_outcome(web):
    web(
        {
            HOME: {"links": [anchor("Sign in", SIGN_IN)]},
            SIGN_IN: {"state": {**NO_FORM, "otp": True}},
        }
    )
    assert (await find(site_entry())).state["otp"] is True


async def test_the_login_urls_own_fallback_follows_the_same_rules(web):
    entry = url_entry(LOGIN, ["accounts.example.com"], "example.com")
    web(
        {
            LOGIN: {},
            "https://accounts.example.com/": {
                "state": NEWSLETTER,
                "links": [anchor("Log in", "https://accounts.example.com/new")],
            },
            "https://accounts.example.com/new": {"state": BOTH},
        }
    )
    found = await find(entry)
    assert found.form_url == "https://accounts.example.com/new"


# ------------------------------------------------------------------ MEDIUM-2: origin first


async def test_the_origin_is_checked_before_the_page_is_read(web):
    """An off-site redirect lands on a page that has a form and a sign-in link: the
    browser is asked nothing about it."""
    off = "https://evil.example/"
    site = web(
        {off: {"state": BOTH, "links": [anchor("Sign in", SIGN_IN)]}}, {HOME: off}
    )
    outcome, detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user" and "outside the site" in detail
    assert site.probed == [] and site.reads == []


async def test_a_page_the_walk_pressed_its_way_off_the_site_is_not_read(web):
    site = web(
        {
            HOME: {"links": [link("Log in", None, goes="https://evil.example/login")]},
            "https://evil.example/login": {"state": BOTH},
        }
    )
    outcome, detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user" and "outside the site" in detail
    assert "https://evil.example/login" not in site.probed


# ------------------------------------------------------------------ a login URL


LOGIN = "https://accounts.example.com/signin"


async def test_the_login_url_is_tried_first_and_the_home_page_not_at_all(web):
    site = web({LOGIN: {"state": BOTH}, "https://example.com/": {"state": BOTH}})
    entry = url_entry(LOGIN, ["accounts.example.com", "example.com"], "example.com")
    assert await find(entry) == (BOTH, LOGIN, LOGIN, None)  # no walk: no home
    assert site.visits == [LOGIN]


async def test_a_login_url_with_no_form_falls_back_to_the_login_urls_own_host(web):
    site = web(
        {
            LOGIN: {},
            "https://accounts.example.com/": {
                "links": [anchor("Log in", "https://accounts.example.com/new")]
            },
            "https://accounts.example.com/new": {"state": BOTH},
        }
    )
    entry = url_entry(LOGIN, ["accounts.example.com"], "example.com")
    found = await find(entry)
    assert found.form_url == "https://accounts.example.com/new"
    # the login URL is visited a second time before the walk (a first visit may only set a cookie)
    assert site.visits[:3] == [LOGIN, LOGIN, "https://accounts.example.com/"]


async def test_the_fallback_is_not_dead_when_the_hosts_are_www_only(web):
    """``hosts=[www.x]``: the fallback used to open ``https://x/``, which the entry
    could not be typed on, so it never ran."""
    login = "https://www.example.com/signin"
    site = web(
        {
            login: {},
            "https://www.example.com/": {
                "links": [anchor("Log in", "https://www.example.com/new")]
            },
            "https://www.example.com/new": {"state": BOTH},
        }
    )
    entry = url_entry(login, ["www.example.com"], "example.com")
    assert (await find(entry)).form_url == "https://www.example.com/new"
    assert site.visits[:3] == [login, login, "https://www.example.com/"]


async def test_the_fallback_opens_the_login_urls_own_host_and_no_other(web):
    """Whatever else the entry may be typed on, the walk starts at the root of the host
    the login URL is on: it never opens the site's home page instead."""
    site = web(
        {
            LOGIN: {},
            "https://accounts.example.com/": {},
            "https://example.com/": {"state": BOTH},
        }
    )
    entry = url_entry(LOGIN, ["accounts.example.com", "example.com"], "example.com")
    assert (await find(entry))[0] == "needs_user"
    assert "https://example.com/" not in site.visits


async def test_a_fallback_that_finds_nothing_leaves_the_login_urls_outcome(web):
    web({LOGIN: {}, "https://accounts.example.com/": {}})
    entry = url_entry(LOGIN, ["accounts.example.com"], "example.com")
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


# ------------------------------------------------------------------ LOW-5 .. LOW-6


def test_two_controls_that_share_a_target_or_have_no_text_have_different_keys():
    icon_a = link("", None, 3, label="Sign in")
    icon_b = link("", None, 4, label="Log in")
    script_a = link("Sign in", "javascript:void(0)", 0)
    script_b = link("Log in", "javascript:void(0)", 1)
    keys = {login_discover._key(r) for r in (icon_a, icon_b, script_a, script_b)}
    assert len(keys) == 4


async def test_the_second_of_two_javascript_controls_is_still_pressed(web):
    """The first press changes nothing the walk can see; both controls share the target
    ``javascript:void(0)``. A key made of the target alone would call the second one
    already followed."""
    site = web(
        {
            HOME: {
                "links": [
                    link("Sign in", "javascript:void(0)", 0, goes=HOME),
                    link("Log in", "javascript:void(0)", 1, goes="https://amazon.ca/l"),
                ]
            },
            "https://amazon.ca/l": {"state": BOTH},
        }
    )
    assert (await find(site_entry())).form_url == "https://amazon.ca/l"
    assert site.clicks == ["Sign in", "Log in"]


def test_a_link_goes_to_the_site_www_or_the_host_the_page_is_on_and_no_other():
    trusted = login_discover.trusted_hosts("www.amazon.ca")
    assert trusted == {"amazon.ca", "www.amazon.ca"}

    def ok(href, here):
        return login_discover._link_ok(href, here, trusted, lambda _url: True)

    assert ok("https://amazon.ca/x", "https://accounts.amazon.ca/")
    assert ok("https://www.amazon.ca/x", "https://accounts.amazon.ca/")
    assert ok(
        "https://accounts.amazon.ca/x", "https://accounts.amazon.ca/"
    )  # same page host
    assert not ok("https://accounts.amazon.ca/x", "https://www.amazon.ca/")
    assert not ok("https://attacker.medium.com/x", "https://medium.com/")
    assert not ok("not a url", HOME)


@pytest.mark.parametrize(
    "href",
    [
        "https://www.amazon.ca%2fevil.example/",
        "https://www.amazon.ca%00/",
        "https://%77ww.amazon.ca/",
    ],
)
def test_a_link_whose_host_holds_a_percent_is_not_followed(href):
    trusted = login_discover.trusted_hosts("amazon.ca")
    assert not login_discover._link_ok(href, HOME, trusted, lambda _url: True)
    assert login_discover._link_ok(SIGN_IN, HOME, trusted, lambda _url: True)


async def test_a_step_the_browser_refuses_is_a_clean_tool_error(web):
    site = web(
        {HOME: {"links": [anchor("Sign in", SIGN_IN)]}, SIGN_IN: {"state": BOTH}}
    )
    original = site.navigate

    async def refuse_the_second(tab, url):
        if url == SIGN_IN:
            raise ProtocolException({"code": -32000, "message": "Cannot navigate"})
        return await original(tab, url)

    with mock.patch.object(login_flow, "_navigate", refuse_the_second):
        with pytest.raises(ToolError, match=r"refused a step.*-32000") as caught:
            await find(site_entry())
    assert "Cannot navigate" not in str(caught.value)  # never the browser's own text


async def test_a_link_that_cannot_load_is_the_outcome_not_an_exception(web):
    web({HOME: {"links": [anchor("Sign in", "https://amazon.ca/gone")]}})
    outcome, detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user" and "could not be loaded" in detail


# ------------------------------------------------------------------ LOW-8: the budget


async def test_the_walk_is_bounded_by_its_budget(web, monkeypatch):
    """A page that shows nothing is waited on for :data:`WAIT_S` per page; the budget
    ends the whole walk first."""
    site = web({HOME: {}})
    monkeypatch.setattr(login_discover, "WAIT_S", 30.0)
    monkeypatch.setattr(login_discover, "POLL_S", 0.01)
    ops = login_flow.ops(None, vault_site.hosts_of(site_entry()))
    started = time.monotonic()
    found = await login_discover.discover(
        ops, HOME, login_discover.trusted_hosts("amazon.ca"), 0.2
    )
    assert isinstance(found, str) and "took longer than 0.2 s" in found
    assert time.monotonic() - started < 5
    assert site.visits == [HOME]


async def test_a_site_only_login_walks_for_its_site_budget_and_a_url_for_the_fallbacks(
    web, monkeypatch
):
    spent = []

    async def spy(_ops, home, _trusted, budget):
        spent.append((home, budget))
        return "nothing"

    monkeypatch.setattr(login_discover, "discover", spy)
    web({LOGIN: {}})
    await find(site_entry())
    await find(url_entry(LOGIN, ["accounts.example.com"], "example.com"))
    # the look at the home page (``login_session.already``) comes out of the budget
    assert [home for home, _budget in spent] == [
        "https://amazon.ca/",
        "https://accounts.example.com/",
    ]
    assert spent[0][1] == pytest.approx(login_discover.SITE_BUDGET_S, abs=2.0)
    assert spent[1][1] == pytest.approx(login_discover.FALLBACK_BUDGET_S, abs=2.0)


def test_finding_the_form_and_typing_it_fit_the_login_budget():
    typing = 70.0  # a two-step login with every wait spent (the comment on the budget)
    # the login URL's wait, its second visit and their re-reads
    first_try = login_flow.FIELD_WAIT_S + login_flow.RELOAD_WAIT_S + 2.0
    assert login_discover.SITE_BUDGET_S + typing <= login_flow.LOGIN_BUDGET_S
    assert (
        first_try + login_discover.FALLBACK_BUDGET_S + typing
        <= login_flow.LOGIN_BUDGET_S
    )


# ------------------------------------------------------------------ the host, said


class _Browser:
    config = type("Config", (), {"port": 9})()


class _Manager:
    async def get_instance(self, _instance_id):
        return {"browser": _Browser(), "options": None}


@pytest.fixture
def one_login(monkeypatch):
    """``login_flow.run`` with everything that touches Chrome replaced, and the walk's
    answer scripted: what is real is how ``run`` reports where the form was found."""
    import contextlib

    from stealth_chrome_devtools_mcp.embedded import (
        debug_port_guard,
        login_seal,
        vault_store,
    )

    entry = {"kind": "password", "site": "amazon.ca", "frozen": None}
    audits: list[tuple[tuple, dict]] = []

    async def nothing(*_args):
        return None

    async def closed(*_args):
        return True

    @contextlib.asynccontextmanager
    async def watch(_browser):
        yield

    async def sealed(_tab, _entry):
        login_flow._FORM_HOST.set("accounts.amazon.ca")
        return "logged_in", "signed in (a session cookie)"

    monkeypatch.setattr(vault_store, "entry", lambda _label: entry)
    monkeypatch.setattr(vault_store, "audit", lambda *a, **k: audits.append((a, k)))
    monkeypatch.setattr(login_launch, "check", nothing)
    monkeypatch.setattr(login_flow, "_open_sealed_tab", nothing)
    monkeypatch.setattr(login_flow, "_sealed_login", sealed)
    monkeypatch.setattr(login_flow, "_finish", closed)
    monkeypatch.setattr(login_seal, "begin", lambda *_a: None)
    monkeypatch.setattr(debug_port_guard, "watch", watch)
    monkeypatch.setattr(debug_port_guard, "closed_windows", lambda _b: 0)
    return audits


async def test_the_result_and_the_audit_line_say_where_the_form_was_found(one_login):
    result = await login_flow.run(_Manager(), "inst-1", "amazon", "agent")
    assert result["outcome"] == "logged_in"
    assert result["detail"].endswith(
        "(the sign-in form was found on accounts.amazon.ca)"
    )
    [(args, kwargs)] = one_login
    assert args == ("amazon", "inst-1", "agent", "logged_in")
    assert kwargs["host"] == "accounts.amazon.ca"
    assert kwargs["trace"][-1]["did"] == "finished"  # the audit line carries the trace


async def test_a_login_the_walk_did_not_help_leaves_the_result_and_audit_as_before(
    one_login, monkeypatch
):
    async def sealed(_tab, _entry):
        return "logged_in", "signed in (a session cookie)"

    monkeypatch.setattr(login_flow, "_sealed_login", sealed)
    result = await login_flow.run(_Manager(), "inst-1", "amazon", "agent")
    assert result["detail"] == "signed in (a session cookie)"
    [(args, kwargs)] = one_login
    assert args == ("amazon", "inst-1", "agent", "logged_in")
    assert kwargs["host"] is None


async def test_a_login_that_lands_on_an_unrecorded_host_says_which_and_what_to_run(
    one_login, monkeypatch
):
    """T-23723: the whole answer an agent gets: the outcome, the cause, the sentence
    and the one command a PERSON runs. Nothing was typed."""
    from stealth_chrome_devtools_mcp.embedded import login_frames

    async def sealed(_tab, _entry):
        return login_frames.not_allowed(
            "amazon", HOSTS, "accounts.amazon.ca", "amazon.ca"
        )

    monkeypatch.setattr(login_flow, "_sealed_login", sealed)
    result = await login_flow.run(_Manager(), "inst-1", "amazon", "agent")
    assert result["outcome"] == "needs_user"
    assert result["cause"] == "host_not_allowed"
    assert result["next"] == (
        "`stealthy login edit amazon --host amazon.ca --host www.amazon.ca "
        "--host accounts.amazon.ca`"
    )
    assert result["detail"].startswith(
        "the sign-in is on accounts.amazon.ca, which this login does not allow (it may "
        "be typed on amazon.ca, www.amazon.ca only), so nothing was typed; if that is "
        "this site's own sign-in host, a person can run "
    )
    [(args, kwargs)] = one_login
    assert args[3] == "needs_user"
    assert kwargs["facts"]["cause"] == "host_not_allowed"


async def test_a_login_is_typed_under_the_plain_list_of_its_hosts_never_a_walk_gate(
    monkeypatch,
):
    """T-23723: what ``_sealed_login`` hands the walk, the field checks and the typing
    is ``hosts_of(entry)``, a plain list. The person's discovery gate
    (``DiscoveryHosts``, every host of the site) must never stand in for it."""
    seen = []

    async def find(_tab, _entry, hosts):
        seen.append(hosts)
        return "needs_user", "stopped here"

    monkeypatch.setattr(login_flow, "_find_form", find)
    entry = site_entry(hosts=["amazon.ca", "www.amazon.ca", "accounts.amazon.ca"])
    assert await login_flow._sealed_login(None, entry) == ("needs_user", "stopped here")
    [hosts] = seen
    assert type(hosts) is list
    assert hosts == ["amazon.ca", "www.amazon.ca", "accounts.amazon.ca"]
    assert not login_flow.origin_allowed("https://other.amazon.ca/", hosts)


def test_a_percent_host_is_dropped_even_when_it_is_the_pages_own_host():
    """The one case the host rules alone would let through: the page the browser is on
    and the link name the same ``%`` host, which Chrome does not parse as written."""
    trusted = login_discover.trusted_hosts("amazon.ca")
    here = "https://www.amazon.ca%2fevil.example/"
    assert not login_discover._link_ok(
        "https://www.amazon.ca%2fevil.example/login", here, trusted, lambda _u: True
    )


# ------------------------------------------------- did the sign-in take? (live, amazon.ca)
#
# Found live: a site-only login signed in, and `login` still answered needs_user,
# because the confirmation revisited the sign-in URL the walk had found. That URL
# carries one-time parameters and shows its form again for a person who is signed in.
# A form that was FOUND BY WALKING is confirmed on the page the walk started from.

SESSION = frozenset({("session-id", "www.amazon.ca", "/", "0123456789abcdef")})
HOSTS = ["amazon.ca", "www.amazon.ca"]
ACCOUNT = "https://www.amazon.ca/gp/css/homepage.html"
SIGNED_OUT_HOME = {"links": [anchor("Hello, sign in", SIGN_IN)]}
SIGNED_IN_HOME = {
    "links": [
        anchor("Hello, Amin Account & Lists", ACCOUNT),
        anchor("Your Orders", "https://www.amazon.ca/gp/css/order-history", 1),
        anchor("Switch Accounts", "https://www.amazon.ca/ap/signin?switch=1", 2),
        anchor("Sign Out", "https://www.amazon.ca/gp/flex/sign-out.html", 3),
    ]
}
FORM_PAGE = {"state": USERNAME_STEP}  # the sign-in URL: its form, signed in or not


@pytest.fixture
def after_sign_in(web, monkeypatch):
    """The scripted web at the moment the password's Enter has been answered: a
    session cookie is new, the tab is on the account page, and the verdict is asked.
    ``verdict(home, pages, redirects)``: ``home`` is the baseline's (``None`` for an
    entry's own login URL); ``pages`` must hold ``HOME``."""
    from stealth_chrome_devtools_mcp.embedded import login_evidence

    async def marks(_tab, _urls):
        return SESSION

    monkeypatch.setattr(login_evidence, "session_marks", marks)
    monkeypatch.setattr(login_discover, "SETTLE_S", 0.0)
    monkeypatch.setattr(login_discover, "CONFIRM_WAIT_S", 0.1)

    async def verdict(home, pages, redirects=None):
        site = web({SIGN_IN: FORM_PAGE, **pages}, redirects)
        site.pages[ACCOUNT] = {}
        site.url = ACCOUNT
        baseline = login_flow._Baseline([SIGN_IN], frozenset(), SIGN_IN, False, home)
        return site, await login_flow._verdict(None, HOSTS, ACCOUNT, baseline)

    return verdict


async def test_a_walked_form_is_confirmed_on_the_home_page_not_the_form_url(
    after_sign_in,
):
    site, answer = await after_sign_in(HOME, {HOME: SIGNED_IN_HOME})
    assert answer[0] == "logged_in", answer
    assert site.visits == [HOME]  # the sign-in URL, which shows its form, is not asked


ROOT = "https://www.amazon.ca/"


async def test_an_entry_with_a_login_url_is_confirmed_on_its_hosts_root_too(
    after_sign_in,
):
    """ONE rule for every kind of entry (T-22231): the form's own URL is no judge
    (it shows its form again for a person who is signed in), so the root of the host
    the page landed on is asked, exactly as for a walked entry."""
    site, answer = await after_sign_in(None, {ROOT: SIGNED_IN_HOME})
    assert answer[0] == "logged_in", answer
    assert site.visits == [ROOT]  # not the sign-in URL


async def test_a_login_url_redirected_with_a_cookie_but_still_offering_sign_in_is_not_logged_in(
    after_sign_in,
):
    """The false positive found on a real site: the sign-in URL sends the browser on
    and a cookie is set (sites do both for reasons other than a session), and the
    landing page still shows its "Sign in" header link."""
    site, answer = await after_sign_in(None, {ROOT: SIGNED_OUT_HOME})
    assert answer[0] == "needs_user", answer
    assert "still offers to sign in" in answer[1]
    assert site.visits == [ROOT]


async def test_leaving_the_login_hosts_is_a_reason_to_ask_not_proof(web, monkeypatch):
    """The old shortcut (a page on another host is logged_in) is gone: the login
    host's own root is asked, and a sign-in offer there is needs_user."""
    monkeypatch.setattr(login_discover, "SETTLE_S", 0.0)
    monkeypatch.setattr(login_discover, "CONFIRM_WAIT_S", 0.1)
    site = web({ROOT: SIGNED_OUT_HOME, "https://app.other.example/": {}})
    site.url = "https://app.other.example/"
    baseline = login_flow._Baseline([SIGN_IN], frozenset(), SIGN_IN, False, None)
    answer = await login_flow._verdict(
        None, HOSTS, "https://app.other.example/", baseline
    )
    assert answer[0] == "needs_user", answer
    assert answer[1].startswith("the page left the login's hosts, but")
    assert site.visits == [ROOT]
    site = web({ROOT: SIGNED_IN_HOME, "https://app.other.example/": {}})
    site.url = "https://app.other.example/"
    answer = await login_flow._verdict(
        None, HOSTS, "https://app.other.example/", baseline
    )
    assert answer[0] == "logged_in", answer


async def test_a_home_page_that_still_offers_to_sign_in_is_needs_user(after_sign_in):
    site, answer = await after_sign_in(HOME, {HOME: SIGNED_OUT_HOME})
    assert answer[0] == "needs_user"
    assert "still offers to sign in" in answer[1]
    assert site.visits == [HOME]


@pytest.mark.parametrize(
    "records",
    [
        [anchor("Sign in with Google", "https://www.amazon.ca/g", 0)],
        [link("", None, 0, label="Sign in")],
        [anchor("", "https://www.amazon.ca/users/sign_in", 0)],
        [anchor("Se connecter", "https://www.amazon.ca/c", 0)],
    ],
    ids=["sign-in-with-google", "aria-label", "icon-href", "french"],
)
async def test_any_wording_of_sign_in_on_the_home_page_is_an_offer(
    after_sign_in, records
):
    _site, answer = await after_sign_in(HOME, {HOME: {"links": records}})
    assert answer[0] == "needs_user", answer


async def test_a_home_page_that_shows_the_form_is_needs_user(after_sign_in):
    page = {"links": SIGNED_IN_HOME["links"], "state": BOTH}
    _site, answer = await after_sign_in(HOME, {HOME: page})
    assert answer[0] == "needs_user"


async def test_a_newsletter_box_on_the_home_page_is_not_a_form(after_sign_in):
    page = {"links": SIGNED_IN_HOME["links"], "state": NEWSLETTER}
    _site, answer = await after_sign_in(HOME, {HOME: page})
    assert answer[0] == "logged_in"


async def test_a_page_with_nothing_on_it_is_never_taken_for_signed_in(after_sign_in):
    """No form, no offer, and no controls at all: a blank page or a wall, not a
    session. Never a guessed ``logged_in``."""
    _site, answer = await after_sign_in(HOME, {HOME: {"links": []}})
    assert answer[0] == "needs_user"
    assert "never settled" in answer[1]


async def test_a_home_page_that_leaves_the_site_is_needs_user(after_sign_in):
    other = "https://elsewhere.example/"
    _site, answer = await after_sign_in(
        HOME, {HOME: SIGNED_IN_HOME, other: SIGNED_IN_HOME}, {HOME: other}
    )
    assert answer[0] == "needs_user"
    assert "outside the site" in answer[1]


async def test_a_home_page_that_cannot_be_loaded_is_needs_user(after_sign_in):
    _site, answer = await after_sign_in(HOME, {})  # no such page: net::ERR_
    assert answer[0] == "needs_user"
    assert "could not be loaded" in answer[1]


async def test_a_header_drawn_late_is_not_read_as_a_signed_in_page(
    after_sign_in, monkeypatch
):
    """The first reads show controls but no sign-in link yet; the link arrives before
    the page has held "clean" for the settle time: needs_user, not logged_in."""
    monkeypatch.setattr(login_discover, "SETTLE_S", 0.3)
    monkeypatch.setattr(login_discover, "CONFIRM_WAIT_S", 2.0)
    monkeypatch.setattr(login_discover, "POLL_S", 0.01)
    started = time.monotonic()

    def links():
        late = time.monotonic() - started > 0.1
        base = [anchor("Cart", "https://www.amazon.ca/cart", 0)]
        return base + ([anchor("Hello, sign in", SIGN_IN, 1)] if late else [])

    _site, answer = await after_sign_in(HOME, {HOME: {"links": links}})
    assert answer[0] == "needs_user", answer


async def test_the_walk_that_found_the_form_names_where_it_started(web):
    """``discover`` sets ``home``; a login URL's own form has none."""
    web({HOME: SIGNED_OUT_HOME, SIGN_IN: FORM_PAGE})
    found = await find(site_entry())
    assert found.home == HOME
    assert found.form_url == SIGN_IN


# --------------------------------------------------------- offers_sign_in, on its own


@pytest.mark.parametrize(
    ("record", "offers"),
    [
        (link("Sign in"), True),
        (link("Hello, sign in"), True),
        (link("Sign in with Google"), True),
        (link("Se connecter"), True),
        (link("", None, label="Sign in"), True),
        (link("", None, title="Log in"), True),
        (link("", "https://example.com/login"), True),
        (link("Sign Out"), False),
        (link("Log out"), False),
        (link("Déconnexion"), False),
        (link("Account & Lists"), False),
        (link("Your Orders"), False),
        (link("Sign up"), False),
        (link("", "https://example.com/home"), False),
    ],
)
def test_offers_sign_in(record, offers):
    assert login_form.offers_sign_in([record]) is offers


def test_a_switch_accounts_link_to_sign_in_is_an_offer_only_on_a_page_with_no_sign_out():
    """M5 widened the href rule (a control counts by where it leads); the live amazon.ca
    case stays: on a page that has a sign-out control the page is signed in."""
    switch = link("Switch Accounts", "https://www.amazon.ca/ap/signin?switch=1")
    assert login_form.offers_sign_in([switch]) is True
    assert login_form.offers_sign_in([switch, link("Sign Out")]) is False


def _on_the_site(href: str) -> bool:
    return login_flow.origin_allowed(href, ["example.com"])


def test_words_in_a_comment_about_logging_out_do_not_make_a_signed_in_page():
    """N9: "log out" in content (a comment's link to another site, a sentence on a
    clickable row) was a sign-out control, which suppressed every href-only sign-in
    offer: the page below is signed OUT, its only way in an icon-only /login link."""
    comment_link = link("log out", "https://forum.example.org/how-to-log-out")
    comment_row = link("I could not log out of my account on my phone, help")
    icon_only = link("", "https://example.com/login")
    page = [comment_link, comment_row, icon_only]
    assert login_signout.has_sign_out(page, _on_the_site) is False
    assert login_form.offers_sign_in(page, _on_the_site) is True


def test_a_sign_out_control_is_a_short_label_or_a_logout_path_on_the_sites_hosts():
    assert login_signout.has_sign_out([link("Log out")], _on_the_site) is True
    assert login_signout.has_sign_out([link("", None, label="Sign out")], _on_the_site)
    assert login_signout.has_sign_out(
        [link("", "https://example.com/account/logout")], _on_the_site
    )
    assert login_signout.has_sign_out(
        [link("", "https://example.com/gp/sign-out.html")], _on_the_site
    )
    elsewhere = link("Log out", "https://forum.example.org/members")
    assert login_signout.has_sign_out([elsewhere], _on_the_site) is False
    assert login_signout.has_sign_out([elsewhere]) is True  # no gate given: not asked
    query_only = link("", "https://example.com/home?next=/logout")
    assert login_signout.has_sign_out([query_only], _on_the_site) is False


def test_a_sign_out_that_runs_a_script_or_goes_nowhere_is_judged_by_its_words():
    """2.5: ``javascript:void(0)`` failed the host gate before its words were read, so
    an amazon-style page whose "Sign out" is such a link was never signed in."""
    for href in ("javascript:void(0)", "https://example.com/account#", ""):
        assert login_signout.has_sign_out([link("Sign out", href)], _on_the_site), href
    assert not login_signout.has_sign_out([link("Account", "javascript:void(0)")])
    assert not login_signout.has_sign_out(
        [link("Sign out", "mailto:help@example.com")], _on_the_site
    )


def test_a_logout_path_on_another_host_counts_with_the_words_but_neither_alone_does():
    """2.5 + N2: the site's single sign-on host (off the login's hosts) ends the session
    at its logout path, and the control says so; an off-site link that only SAYS "Sign
    out", or only has the path, is somebody else's."""
    sso = link("Sign out", "https://sso.example.net/oauth2/logout")
    assert login_signout.has_sign_out([sso], _on_the_site) is True
    assert login_signout.has_sign_out(
        [link("Sign out", "https://sso.example.net/signout")], _on_the_site
    )
    words_only = link("Sign out", "https://sso.example.net/members")
    assert login_signout.has_sign_out([words_only], _on_the_site) is False
    page = [words_only, link("", SIGN_IN_ON_SITE)]
    assert login_form.offers_sign_in(page, _on_the_site) is True
    signed_in = [sso, link("Switch Accounts", SIGN_IN_ON_SITE)]
    assert login_form.offers_sign_in(signed_in, _on_the_site) is False


@pytest.mark.parametrize(
    "words",
    [
        "",  # an icon
        "Read my story",
        "Here is why I wrote to support and asked them to log out my old devices",
    ],
)
def test_an_off_site_logout_path_without_the_words_is_not_a_sign_out(words):
    """N2: user content can link to ``https://evil.example/logout`` from a signed-OUT
    page; with no sign-out words in a few, it is no sign-out control, so the icon-only
    sign-in link is still an offer and the page is not "logged in"."""
    evil = link(words, "https://evil.example/logout")
    page = [evil, link("", SIGN_IN_ON_SITE)]
    assert login_signout.has_sign_out([evil], _on_the_site) is False
    assert login_signout.has_sign_out(page, _on_the_site) is False
    assert login_form.offers_sign_in(page, _on_the_site) is True


@pytest.mark.parametrize("words", ["Design Outlet", "Catalog Outlet", "Design Outfits"])
def test_a_word_that_merely_holds_sign_out_is_no_sign_out_control(words):
    """2.4: "Design Outlet" holds "sign out" and "Catalog Outlet" holds "log out", so
    a signed-OUT page with an outlet link and an icon-only /ap/signin link read as
    signed in, and the link that is its only way in was not an offer."""
    page = [link(words, "https://example.com/outlet"), link("", SIGN_IN_ON_SITE)]
    assert login_signout.has_sign_out(page, _on_the_site) is False
    assert login_form.offers_sign_in(page, _on_the_site) is True
    assert login_form.rank_links([link(words, None)], _everything) == []


@pytest.mark.parametrize(
    "words",
    ["Sign out", "SIGN-OUT", "Log out", "Logout", "Déconnexion", "Cerrar sesión"],
)
def test_the_sign_out_words_in_every_language_still_count_as_whole_words(words):
    assert login_signout.has_sign_out([link(words)], _on_the_site) is True
    assert login_signout.has_sign_out([link(f"{words}!")], _on_the_site) is True


SIGN_IN_ON_SITE = "https://example.com/ap/signin"


def test_nothing_to_press_offers_nothing():
    assert login_form.offers_sign_in([]) is False


# ------------------------------------------- T-23723: the walk a person's `add` makes


@pytest.fixture
def no_form_notes(monkeypatch):
    """The form's own frame and action are read in a real browser
    (``test_login_form``); here the walk's hosts are what is under test."""

    async def none(_tab, _scope, _state):
        return []

    monkeypatch.setattr(login_pin, "_form_hosts", none)


async def test_the_walk_records_the_site_www_and_every_host_of_the_site_it_used(
    web, no_form_notes
):
    accounts = "https://accounts.amazon.ca/signin"
    web({accounts: {"state": USERNAME_STEP}}, {HOME: accounts})
    answer = await login_pin._walk(None, "amazon.ca")
    assert answer == {
        "found": True,
        "hosts": ["amazon.ca", "www.amazon.ca", "accounts.amazon.ca"],
        "form_host": "accounts.amazon.ca",
        "notes": [],
    }


async def test_a_site_that_signs_in_on_www_records_the_two_it_always_had(
    web, no_form_notes
):
    web({SIGN_IN: {"state": USERNAME_STEP}}, {HOME: SIGN_IN})
    answer = await login_pin._walk(None, "amazon.ca")
    assert answer["hosts"] == ["amazon.ca", "www.amazon.ca"]
    assert answer["form_host"] == "www.amazon.ca"


async def test_the_walk_never_records_a_host_that_is_not_of_the_site(
    web, no_form_notes
):
    web(
        {
            HOME: {"links": [anchor("Sign in", "https://evil.example/login")]},
            "https://evil.example/": {"state": BOTH},
        },
    )
    answer = await login_pin._walk(None, "amazon.ca")
    assert answer["found"] is False
    assert answer["reason"].startswith("no sign-in form was found")


async def test_a_walk_that_finds_no_form_says_so_in_a_sentence_not_a_page(
    web, no_form_notes
):
    web({HOME: {}})
    answer = await login_pin._walk(None, "amazon.ca")
    assert answer == {
        "found": False,
        "reason": "no sign-in form was found (no sign-in form, link or button was "
        "found); this can be because the browser used to look is already signed in "
        "to amazon.ca, which then shows no sign-in form",
    }


# ------------------------- T-23723 review: where the walk goes, and where it must not

ACCOUNTS = "https://accounts.amazon.ca/signin"
WWW_HOME = "https://www.amazon.ca/"


async def test_the_walk_follows_a_sign_in_link_to_another_host_of_the_site_and_records_it(
    web, no_form_notes
):
    """The commonest shape: the site's page links to ``accounts.<site>``. A person's
    walk goes there (it types nothing) and the host is what ``add`` records."""
    site = web(
        {
            WWW_HOME: {"links": [anchor("Sign in", ACCOUNTS)]},
            ACCOUNTS: {"state": USERNAME_STEP},
        },
        {HOME: WWW_HOME},
    )
    answer = await login_pin._walk(None, "amazon.ca")
    assert answer == {
        "found": True,
        "hosts": ["amazon.ca", "www.amazon.ca", "accounts.amazon.ca"],
        "form_host": "accounts.amazon.ca",
        "notes": [],
    }
    assert site.visits == [HOME, ACCOUNTS]


async def test_the_walk_still_never_follows_a_link_to_another_site(web, no_form_notes):
    site = web(
        {
            HOME: {
                "links": [
                    anchor("Sign in", "https://evil.example/login", 0),
                    anchor("Sign in", "https://amazon.ca.evil.com/login", 1),
                    anchor("Sign in", "http://accounts.amazon.ca/login", 2),
                ]
            },
        }
    )
    answer = await login_pin._walk(None, "amazon.ca")
    assert answer["found"] is False
    assert site.visits == [HOME]


async def test_a_login_with_only_the_site_and_www_recorded_does_not_follow_that_link(
    web,
):
    """The login's link rule is as narrow as it was: the plain list of recorded hosts.
    The host is named with the command that a person runs to record it."""
    site = web(
        {
            HOME: {"links": [anchor("Sign in", ACCOUNTS)]},
            ACCOUNTS: {"state": USERNAME_STEP},
        }
    )
    login_flow._LABEL.set("amazon")
    login_flow._SITE.set("amazon.ca")
    outcome, detail = gave_up(await find(site_entry()))
    assert outcome == "needs_user"
    assert "accounts.amazon.ca, which this login does not allow" in detail
    assert (
        "`stealthy login edit amazon --host amazon.ca --host www.amazon.ca "
        "--host accounts.amazon.ca`"
    ) in detail
    assert site.visits == [HOME]  # the link was not followed


async def test_a_login_with_that_host_recorded_follows_the_link(web):
    site = web(
        {
            HOME: {"links": [anchor("Sign in", ACCOUNTS)]},
            ACCOUNTS: {"state": USERNAME_STEP},
        }
    )
    entry = site_entry(hosts=["amazon.ca", "www.amazon.ca", "accounts.amazon.ca"])
    assert (await find(entry)).url == ACCOUNTS
    assert site.visits == [HOME, ACCOUNTS]


async def test_the_walk_says_when_it_saw_a_host_name_that_cannot_be_recorded(
    web, no_form_notes
):
    """Chrome keeps ``_`` in a host name; an entry cannot store it. It is never in the
    hosts, and the person is told, so what they are shown is what will be written."""
    odd = "https://my_sso.amazon.ca/signin"
    web({HOME: {"links": [anchor("Sign in", odd)]}, odd: {"state": USERNAME_STEP}})
    answer = await login_pin._walk(None, "amazon.ca")
    assert answer["found"] is True
    assert answer["hosts"] == ["amazon.ca", "www.amazon.ca"]
    assert answer["notes"] == [
        "my_sso.amazon.ca is not a name that can be recorded, so it was not"
    ]
    assert vault_site.hosts_problem(answer["hosts"]) is None


# --------------------------- the second step of a sign-in, on another host


@pytest.fixture
def second_step(monkeypatch):
    """``_after_username`` after Enter: the page the wait ended on."""

    async def enter(_tab, _field, _kind="password"):
        return None

    def lands(state, url):
        async def wait(_tab, _seconds, _ready, _hosts=None, early=None):
            return state, url

        monkeypatch.setattr(login_flow, "_wait_for", wait)

    monkeypatch.setattr(login_flow.login_frames, "press_enter", enter)
    return lands


AMAZON_HOSTS = ["amazon.ca", "www.amazon.ca"]


async def test_a_password_step_on_an_unrecorded_host_is_the_refusal_naming_it(
    second_step,
):
    """The walk types nothing, so it cannot record the host of a second step; the login
    must say which host and the command, not that no password was asked for."""
    login_flow._LABEL.set("amazon")
    login_flow._SITE.set("amazon.ca")
    second_step(NO_FORM, "https://accounts.amazon.ca/ap/pwd")
    token = login_trace.start("amazon")  # the commands the product builds are its own
    try:
        outcome, detail = await login_flow._after_username(None, AMAZON_HOSTS, None)
        fixed = login_cause.fix("host_not_allowed", "amazon", detail)
    finally:
        login_trace.end(token)
    assert outcome == "needs_user"
    assert detail == (
        "the password step is on accounts.amazon.ca, which this login does not allow "
        "(it may be typed on amazon.ca, www.amazon.ca only), so no password was typed; "
        "if that is this site's own sign-in host, a person can run "
        "`stealthy login edit amazon --host amazon.ca --host www.amazon.ca "
        "--host accounts.amazon.ca`"
    )
    assert login_cause.of(outcome, detail) == "host_not_allowed"
    assert fixed == (
        "`stealthy login edit amazon --host amazon.ca --host www.amazon.ca "
        "--host accounts.amazon.ca`"
    )


async def test_a_password_step_on_another_domain_gets_no_ready_made_command(
    second_step,
):
    login_flow._LABEL.set("amazon")
    login_flow._SITE.set("amazon.ca")
    second_step(NO_FORM, "https://sso.partner.test/pwd")
    token = login_trace.start("amazon")
    try:
        outcome, detail = await login_flow._after_username(None, AMAZON_HOSTS, None)
        fixed = login_cause.fix("host_not_allowed", "amazon", detail)
    finally:
        login_trace.end(token)
    assert outcome == "needs_user"
    assert (
        "the password step is on sso.partner.test, which this login does not" in detail
    )
    assert "not a host of amazon.ca" in detail
    assert "--host sso.partner.test" not in detail
    assert login_cause.of(outcome, detail) == "host_not_allowed"
    assert fixed == "`stealthy login why amazon`"  # nothing of the product's to run


async def test_a_page_that_stays_on_the_hosts_and_asks_for_no_password_says_what_it_did(
    second_step,
):
    login_flow._LABEL.set("amazon")
    login_flow._SITE.set("amazon.ca")
    second_step(NO_FORM, "https://www.amazon.ca/ap/signin")
    outcome, detail = await login_flow._after_username(None, AMAZON_HOSTS, None)
    assert (outcome, detail) == (
        "needs_user",
        "the page did not ask for a password after the username",
    )


async def test_a_page_that_went_to_another_domains_host_is_named_and_not_called_signed_in(
    web, no_form_notes
):
    """T-23723 round 3 (en.wikipedia.org signs in on auth.wikimedia.org): the reason
    names the host and says what a login for it needs; "already signed in" is not the
    reason here and is not said."""
    web(
        {"https://auth.wikimedia.org/": {"state": BOTH}},
        {HOME: "https://auth.wikimedia.org/"},
    )
    answer = await login_pin._walk(None, "amazon.ca")
    assert answer == {
        "found": False,
        "reason": "the page moved to auth.wikimedia.org, a host outside the site; "
        "amazon.ca signs in on another domain's host, so a login for it needs its "
        "sign-in page given with `--login-url https://...`",
    }


async def test_a_walk_that_ran_out_of_time_gets_no_explanation(
    web, no_form_notes, monkeypatch
):
    web({HOME: {}})
    monkeypatch.setattr(login_discover, "WAIT_S", 30.0)
    monkeypatch.setattr(login_discover, "POLL_S", 0.01)
    monkeypatch.setattr(login_discover, "SITE_BUDGET_S", 0.2)
    answer = await login_pin._walk(None, "amazon.ca")
    assert answer == {
        "found": False,
        "reason": "no sign-in form was found (the search took longer than 0.2 s)",
    }


def test_only_a_site_that_offered_no_form_link_or_button_may_be_signed_in():
    walked = login_pin._unfound
    assert "already signed in" in walked("amazon.ca", login_discover.NO_FORM)["reason"]
    for reason in (
        "the link could not be loaded (net::ERR)",
        "no sign-in form was reached within 3 steps",
        login_discover.Blocked("accounts.amazon.ca"),
    ):
        assert "already signed in" not in walked("amazon.ca", reason)["reason"]
