"""A login's site: the host gate, the refused suffixes, the label (T-22231).

No browser and no vault: ``embedded.vault_site`` is pure, and ``login_flow.origin_allowed``
is the one function that decides where a password may be typed, so the gate is asked
through it.
"""

from __future__ import annotations

import time

import pytest

from stealth_chrome_devtools_mcp.embedded import login_evidence, login_flow, vault_site
from vault_helpers import password_entry

# ------------------------------------------------------------ what the first word is


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("work", vault_site.Target(label="work")),
        ("my-bank2", vault_site.Target(label="my-bank2")),
        ("amazon.ca", vault_site.Target(site="amazon.ca")),
        ("Amazon.CA", vault_site.Target(site="amazon.ca")),
        # ``www.`` is the same word for a bare site and for a URL's host
        ("www.amazon.ca", vault_site.Target(site="amazon.ca")),
        (
            "https://www.amazon.ca/ap/signin",
            vault_site.Target(
                login_url="https://www.amazon.ca/ap/signin", site="amazon.ca"
            ),
        ),
        (
            "https://accounts.example.com/signin?x=1",
            vault_site.Target(
                login_url="https://accounts.example.com/signin?x=1",
                site="accounts.example.com",
            ),
        ),
    ],
)
def test_the_first_word_is_a_url_a_site_or_a_label(word, expected):
    assert vault_site.parse_target(word) == expected


def test_www_is_stripped_the_same_way_from_a_url_and_a_bare_word():
    assert (
        vault_site.parse_target("www.amazon.ca").site
        == vault_site.parse_target("https://www.amazon.ca/").site
        == "amazon.ca"
    )


@pytest.mark.parametrize(
    "word",
    [
        "amazon.ca/signin",  # a path
        "amazon.ca:8443",  # a port
        "me@amazon.ca",  # credentials
        "*.amazon.ca",  # a wildcard
        ".amazon.ca",
        "amazon.ca.",
        "a..b.com",
        "amazon .ca",
        "café.ca",  # not punycode
        "1.2.3.4",  # an address
        "localhost.",  # one label and a dot
    ],
)
def test_a_word_with_a_dot_that_is_not_a_bare_host_is_refused(word):
    with pytest.raises(vault_site.SiteError):
        vault_site.parse_target(word)


@pytest.mark.parametrize(
    "site",
    [
        "co.uk", "com.au", "co.jp", "qc.ca", "github.io", "herokuapp.com",
        "vercel.app", "netlify.app", "pages.dev", "blogspot.com", "web.app",
        "firebaseapp.com", "azurewebsites.net", "cloudfront.net", "appspot.com",
        # not in the old hand-written list: the vendored Public Suffix List knows them
        "k12.ca.us", "cc.ca.us", "x.kawasaki.jp", "foo.ck", "dyndns.org", "gov.br",
        "s3.amazonaws.com", "org.il", "cdn.cloudflare.net",
    ],
)  # fmt: skip
def test_a_public_suffix_or_shared_hosting_parent_is_refused(site):
    with pytest.raises(vault_site.SiteError, match="--login-url"):
        vault_site.parse_target(site)


def test_a_site_under_a_shared_parent_is_its_owners_and_is_accepted():
    for site in (
        "you.github.io", "bbc.co.uk", "app.vercel.app", "amazon.ca", "ox.ac.uk",
        "city.kawasaki.jp",  # an exception rule of the list: it IS registrable
        "www.ck.com",
    ):  # fmt: skip
        assert vault_site.site_problem(site) is None


def test_a_site_with_one_label_is_refused():
    assert "one label" in vault_site.site_problem("amazon")
    assert vault_site.site_problem("") is not None
    assert vault_site.site_problem(None) is not None


# ------------------------------------------------------------ the label


@pytest.mark.parametrize(
    ("host", "label"),
    [
        ("amazon.ca", "amazon"),
        ("www.amazon.ca", "amazon"),
        ("accounts.google.com", "google"),
        ("bbc.co.uk", "bbc"),
        ("www.bbc.co.uk", "bbc"),
        ("you.github.io", "you"),
        ("shop.example.org", "example"),
        ("my-bank2.com", "my-bank2"),
        ("ox.ac.uk", "ox"),
        ("login.k12.ca.us", "login"),
        ("city.kawasaki.jp", "city"),
        ("xn--bcher-kva.de", "xn--bcher-kva"),
    ],
)
def test_the_label_is_the_name_left_of_the_public_suffix(host, label):
    assert vault_site.default_label(host) == label


def test_an_address_has_no_name_to_use():
    with pytest.raises(vault_site.SiteError, match="IP address"):
        vault_site.default_label("127.0.0.1")


def test_a_public_suffix_has_no_name_to_use():
    with pytest.raises(vault_site.SiteError, match="public suffix"):
        vault_site.default_label("co.uk")


# ------------------------------------------------------------ the gate


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("amazon.ca", True),
        ("a.b.amazon.ca", True),
        ("evilamazon.ca", False),
        ("amazon.ca.evil.com", False),
        ("notamazon.ca", False),
        ("amazon.com", False),
        ("ca", False),
        ("", False),
    ],
)
def test_the_site_matches_on_a_dot_boundary(host, allowed):
    assert vault_site.host_in_site(host, "amazon.ca") is allowed


@pytest.mark.parametrize("site", ["amazon.ca", "www.amazon.ca"])
def test_the_gate_starts_as_the_site_and_www_and_nothing_else(site):
    hosts = vault_site.SiteHosts(site)
    assert list(hosts) == ["amazon.ca", "www.amazon.ca"]
    for host in ("accounts.amazon.ca", "a.b.amazon.ca", "evilamazon.ca", "amazon.ca."):
        assert host not in hosts


def test_a_site_only_entry_is_typed_on_https_pages_of_the_site_and_www_only():
    hosts = vault_site.hosts_of({"kind": "password", "site": "amazon.ca"})
    allowed = login_flow.origin_allowed
    assert allowed("https://www.amazon.ca/ap/signin", hosts)
    assert allowed("https://amazon.ca/", hosts)
    assert not allowed(
        "https://accounts.amazon.ca/", hosts
    )  # not until it is landed on
    assert not allowed("http://www.amazon.ca/ap/signin", hosts)  # https only
    assert not allowed("https://www.amazon.ca:8443/", hosts)  # the default port only
    assert not allowed("https://evilamazon.ca/", hosts)
    assert not allowed("https://amazon.ca.evil.com/", hosts)
    assert not allowed("https://amazon.ca@evil.com/", hosts)  # userinfo trick
    assert not allowed("https://user:pw@www.amazon.ca/", hosts)
    assert not allowed("chrome-error://chromewebdata/", hosts)


def test_a_host_the_tab_lands_on_from_the_gate_joins_it_when_it_is_in_the_site():
    hosts = vault_site.SiteHosts("amazon.ca")
    hosts.land("https://accounts.amazon.ca/signin")  # a redirect from amazon.ca
    assert "accounts.amazon.ca" in hosts
    assert login_flow.origin_allowed("https://accounts.amazon.ca/x", hosts)
    assert not login_flow.origin_allowed("https://other.amazon.ca/x", hosts)
    assert not login_flow.origin_allowed("https://evil.example/", hosts)


@pytest.mark.parametrize(
    "url",
    [
        "https://evilamazon.ca/",  # another site
        "https://amazon.ca.evil.com/",
        "http://accounts.amazon.ca/",  # not https
        "https://accounts.amazon.ca:8443/",  # not the default port
        "https://user@accounts.amazon.ca/",  # userinfo
        "https://amazon.ca@accounts.evil.com/",
    ],
)
def test_a_landing_that_is_not_https_on_the_site_does_not_join_the_gate(url):
    hosts = vault_site.SiteHosts("amazon.ca")
    hosts.land(url)
    assert list(hosts) == ["amazon.ca", "www.amazon.ca"]


def test_coming_back_from_another_site_does_not_join_the_gate():
    hosts = vault_site.SiteHosts("amazon.ca")
    hosts.land("https://sso.example/")  # off the gate
    hosts.land("https://accounts.amazon.ca/")  # it did not come from the gate
    assert "accounts.amazon.ca" not in hosts
    hosts.land("https://www.amazon.ca/")  # back on the gate
    hosts.land("https://accounts.amazon.ca/")
    assert "accounts.amazon.ca" in hosts


def test_a_page_that_is_not_a_web_page_says_nothing_about_where_the_tab_came_from():
    hosts = vault_site.SiteHosts("amazon.ca")
    hosts.land("about:blank")
    hosts.land("chrome-error://chromewebdata/")
    hosts.land("https://accounts.amazon.ca/")
    assert "accounts.amazon.ca" in hosts


def test_an_entry_with_a_login_url_keeps_its_exact_host_list():
    """Existing entries are not widened: no subdomain, no parent, no site match."""
    entry = password_entry()  # site example.com, hosts [accounts.example.com]
    hosts = vault_site.hosts_of(entry)
    assert hosts == ["accounts.example.com"]
    assert not isinstance(hosts, vault_site.SiteHosts)
    allowed = login_flow.origin_allowed
    assert allowed("https://accounts.example.com/signin", hosts)
    assert not allowed("https://www.example.com/", hosts)  # the site is not the gate
    assert not allowed("https://example.com/", hosts)
    assert not allowed("https://x.accounts.example.com/", hosts)  # no subdomains


def test_the_cookie_read_covers_every_host_on_the_gate():
    hosts = vault_site.hosts_of({"kind": "password", "site": "amazon.ca"})
    assert login_evidence.urls_for(hosts, "https://www.amazon.ca/ap/signin?x=1") == [
        "https://amazon.ca/",
        "https://www.amazon.ca/",
    ]
    hosts.land("https://accounts.amazon.ca/")
    assert "https://accounts.amazon.ca/" in login_evidence.urls_for(
        hosts, "https://evil.example/"
    )


@pytest.mark.parametrize("site", ["com", "co.uk", "github.io", "", "a b.com"])
def test_a_site_only_entry_with_a_site_that_cannot_bound_a_password_has_no_gate(site):
    """The CLI never stores one; a vault file edited by hand must not turn ``com`` into
    "every .com host" for a password."""
    with pytest.raises(vault_site.SiteError):
        vault_site.hosts_of({"kind": "password", "site": site})


def test_the_gate_text_names_both_hosts():
    text = vault_site.gate_text("www.amazon.ca")
    assert "https://amazon.ca/" in text and "https://www.amazon.ca/" in text


# ------------------------------------------------------------ odd spellings of a host

TRAILING_DOT = "https://amazon.ca./ap/signin"
PUNYCODE = "xn--bcher-kva.de"


@pytest.mark.parametrize(
    "hosts",
    [["amazon.ca"], vault_site.SiteHosts("amazon.ca")],
    ids=["exact list", "site only"],
)
def test_a_host_with_a_trailing_dot_is_another_host_and_is_refused(hosts):
    assert not login_flow.origin_allowed(TRAILING_DOT, hosts)
    assert not login_flow.origin_allowed("https://www.amazon.ca./", hosts)
    assert login_flow.origin_allowed("https://amazon.ca/ap/signin", hosts)


def test_a_host_is_compared_in_the_form_a_url_has_it():
    """Chrome hands a URL's host as lower-case punycode: a stored punycode host
    matches that, and the Unicode spelling or a look-alike does not."""
    for hosts in ([PUNYCODE], vault_site.SiteHosts(PUNYCODE)):
        assert login_flow.origin_allowed(f"https://{PUNYCODE}/login", hosts)
        assert login_flow.origin_allowed(f"https://{PUNYCODE.upper()}/login", hosts)
        assert not login_flow.origin_allowed("https://bücher.de/login", hosts)
        assert not login_flow.origin_allowed("https://xn--bcher-kva.de./login", hosts)
        assert not login_flow.origin_allowed("https://xn--bcher-kvb.de/login", hosts)


def test_a_site_must_be_written_as_punycode_not_unicode():
    assert vault_site.site_problem(PUNYCODE) is None
    assert vault_site.site_problem("bücher.de") is not None


class _Tab:
    """A tab that only records its handlers and the commands sent."""

    def __init__(self):
        from types import SimpleNamespace

        self.handlers, self.sent, self.by_type = [], [], {}
        self.target = SimpleNamespace(target_id="TOP")

    def add_handler(self, event_type, callback):
        self.handlers.append(callback)
        self.by_type[event_type.__name__] = callback

    async def send(self, command):
        self.sent.append(command)


def _navigated(url, *, top=True):
    from types import SimpleNamespace

    frame = SimpleNamespace(url=url, parent_id=None if top else "parent")
    return SimpleNamespace(frame=frame)


async def test_a_subdomain_reached_through_an_off_site_hop_between_two_polls_is_refused():
    """L4: the polls sample every 0.4 s, so a chain gate -> off-site -> subdomain looked
    like gate -> subdomain. With the committed navigations in order it ends at the
    off-site page, and the subdomain does not join."""
    hosts = vault_site.SiteHosts("amazon.ca")
    tab = _Tab()
    await hosts.watch(tab)
    committed = tab.by_type["FrameNavigated"]
    for url in (
        "https://www.amazon.ca/",
        "https://attacker.example/",
        "https://accounts.amazon.ca/ap/signin",
    ):
        committed(_navigated(url))
        hosts.land(url)  # the poll that happens to see the last page only
    assert "accounts.amazon.ca" not in hosts
    assert list(hosts) == ["amazon.ca", "www.amazon.ca"]


async def test_a_subdomain_the_site_sends_the_browser_to_still_joins_when_watched():
    hosts = vault_site.SiteHosts("amazon.ca")
    tab = _Tab()
    await hosts.watch(tab)
    committed, requested = (
        tab.by_type["FrameNavigated"],
        tab.by_type["RequestWillBeSent"],
    )
    committed(_navigated("https://www.amazon.ca/"))
    requested(_requested("https://www.amazon.ca/gp/sign-in"))
    requested(_requested("https://accounts.amazon.ca/ap/signin", redirected=True))
    committed(_navigated("https://accounts.amazon.ca/ap/signin"))
    committed(_navigated("https://ads.example/", top=False))  # a child frame: ignored
    assert "accounts.amazon.ca" in hosts
    assert "ads.example" not in hosts


async def test_a_commit_with_no_server_redirect_behind_it_joins_nothing_when_watched():
    """Without a 3xx from the gate on record, nothing says the SERVER sent the browser."""
    hosts = vault_site.SiteHosts("amazon.ca")
    tab = _Tab()
    await hosts.watch(tab)
    committed = tab.by_type["FrameNavigated"]
    committed(_navigated("https://www.amazon.ca/"))
    committed(_navigated("https://accounts.amazon.ca/ap/signin"))
    assert "accounts.amazon.ca" not in hosts


async def test_a_poll_alone_lands_nothing_once_the_gate_is_watched():
    hosts = vault_site.SiteHosts("amazon.ca")
    await hosts.watch(_Tab())
    hosts.land("https://accounts.amazon.ca/ap/signin")
    assert "accounts.amazon.ca" not in hosts


def _requested(url, *, redirected=False, frame="TOP", kind="DOCUMENT"):
    """A ``Network.requestWillBeSent`` for ``url``; ``redirected`` when it is a hop
    (the previous request got a 3xx and this is where it pointed)."""
    from types import SimpleNamespace

    from nodriver import cdp

    return SimpleNamespace(
        request=SimpleNamespace(url=url),
        redirect_response=SimpleNamespace(status=302) if redirected else None,
        type_=getattr(cdp.network.ResourceType, kind),
        frame_id=frame,
    )


async def _watched():
    hosts = vault_site.SiteHosts("medium.com")
    tab = _Tab()
    await hosts.watch(tab)
    return hosts, tab.by_type["FrameNavigated"], tab.by_type["RequestWillBeSent"], tab


async def test_watching_also_asks_the_browser_for_the_requests_of_the_top_document():
    _hosts, _committed, _requested_handler, tab = await _watched()
    assert len(tab.sent) == 2  # Page.enable and Network.enable
    assert set(tab.by_type) == {"FrameNavigated", "RequestWillBeSent"}


async def test_a_subdomain_reached_through_a_redirect_hop_off_the_site_is_refused():
    """L4 (N4): ``medium.com`` -> ``/r/?url=evil.example`` -> 302 -> ``evil.example`` ->
    302 -> ``attacker.medium.com``. Only the last page commits, and it is on the site,
    so ``Page.frameNavigated`` alone saw gate -> subdomain. The hops say otherwise."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/r/?url=https://evil.example/"))
    requested(_requested("https://evil.example/", redirected=True))
    requested(_requested("https://attacker.medium.com/", redirected=True))
    committed(_navigated("https://attacker.medium.com/"))
    assert "attacker.medium.com" not in hosts
    assert list(hosts) == ["medium.com", "www.medium.com"]


async def test_the_chain_that_left_the_site_stays_ended_for_the_pages_after_it():
    """The page it ended on is not on the gate, so nothing reached from it joins either,
    until a navigation lands on the gate again."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://evil.example/"))
    committed(_navigated("https://evil.example/"))
    requested(_requested("https://accounts.medium.com/", redirected=False))
    committed(_navigated("https://accounts.medium.com/"))
    assert "accounts.medium.com" not in hosts
    committed(_navigated("https://www.medium.com/"))  # back on the gate
    requested(_requested("https://www.medium.com/login"))
    requested(_requested("https://accounts.medium.com/signin", redirected=True))
    committed(_navigated("https://accounts.medium.com/signin"))
    assert "accounts.medium.com" in hosts


async def test_a_chain_of_hops_that_stays_on_the_site_still_joins_the_subdomain():
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/go"))
    requested(_requested("https://sso.medium.com/", redirected=True))
    requested(_requested("https://accounts.medium.com/signin", redirected=True))
    committed(_navigated("https://accounts.medium.com/signin"))
    assert "accounts.medium.com" in hosts


async def test_a_plain_http_hop_ends_the_chain_too():
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/go"))
    requested(_requested("http://medium.com/downgraded", redirected=True))
    requested(_requested("https://accounts.medium.com/", redirected=True))
    committed(_navigated("https://accounts.medium.com/"))
    assert "accounts.medium.com" not in hosts


async def test_requests_that_are_not_the_top_documents_are_not_hops():
    """An ad's script or a child frame's page is not the navigation of the top frame."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://ads.example/x.js", kind="SCRIPT"))
    requested(_requested("https://ads.example/frame", frame="CHILD"))
    requested(_requested("https://medium.com/login"))
    requested(_requested("https://accounts.medium.com/signin", redirected=True))
    committed(_navigated("https://accounts.medium.com/signin"))
    assert "accounts.medium.com" in hosts


async def test_an_on_site_redirector_pointed_at_a_subdomain_does_not_admit_it():
    """2.7: ``medium.com/r/?url=https://attacker.medium.com`` -> 302 ->
    ``attacker.medium.com``. No hop is off the site, but the redirector's own query
    names the host it sends the browser to, in the raw query or once decoded."""
    for query in (
        "url=https://attacker.medium.com",
        "url=https%3A%2F%2Fattacker.medium.com%2F",
        "url=https://ATTACKER.Medium.com/x",
        "u=attacker%2Emedium.com",
    ):
        hosts, committed, requested, _tab = await _watched()
        committed(_navigated("https://medium.com/"))
        requested(_requested(f"https://medium.com/r/?{query}"))
        requested(_requested("https://attacker.medium.com/", redirected=True))
        committed(_navigated("https://attacker.medium.com/"))
        assert "attacker.medium.com" not in hosts, query
        assert list(hosts) == ["medium.com", "www.medium.com"]


async def test_a_hop_named_two_hops_back_does_not_admit_it_either():
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/r/?url=https://attacker.medium.com"))
    requested(_requested("https://www.medium.com/hop", redirected=True))
    requested(_requested("https://attacker.medium.com/", redirected=True))
    committed(_navigated("https://attacker.medium.com/"))
    assert "attacker.medium.com" not in hosts


async def test_a_normal_redirect_whose_query_does_not_name_the_host_still_admits_it():
    """The control: the site's own ``/login`` sends the browser to ``accounts``."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/login?source=nav&next=%2Fme"))
    requested(_requested("https://accounts.medium.com/signin", redirected=True))
    committed(_navigated("https://accounts.medium.com/signin"))
    assert "accounts.medium.com" in hosts


async def test_a_later_navigation_does_not_inherit_the_queries_of_an_earlier_chain():
    """The page the redirector ended on may start a navigation of its own. That is not
    a 3xx from the gate, so it admits nothing, whatever the earlier chain carried."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/r/?url=https://accounts.medium.com"))
    committed(_navigated("https://medium.com/r/"))  # that chain ended on the gate
    requested(_requested("https://medium.com/login"))  # a new chain: starting
    requested(_requested("https://accounts.medium.com/signin", redirected=True))
    committed(_navigated("https://accounts.medium.com/signin"))
    assert "accounts.medium.com" in hosts  # its own chain carries no address


# ------------------------------------------------ an open redirector ON the site


async def _refusal(hosts, url):
    """What typing a password at ``url`` is told, with the gate as it now stands."""
    from types import SimpleNamespace

    from stealth_chrome_devtools_mcp.embedded import login_frames

    async def url_in(_tab, _tree, _frame):
        return url

    class Tab:
        async def send(self, _command):
            return SimpleNamespace(frame=SimpleNamespace(id_="MAIN", url=url))

    gate = login_frames.Gate(
        hosts, "medium", url_in, login_flow.origin_allowed, lambda _hosts, _url: None
    )
    return await login_frames.type_gate(Tab(), gate, "password", None)


async def _says_how_to_allow(hosts, host):
    clause = await _refusal(hosts, f"https://{host}/")
    assert f"is on {host}" in clause
    assert f"--host {host}" in clause
    assert "stealthy login edit medium" in clause


REDIRECTORS = [
    ("encoded once", "/r/?url=https%3A%2F%2Fattacker.medium.com%2F"),
    ("encoded twice", "/r/?url=https://attacker%252emedium%252ecom"),
    ("fully encoded twice", "/r/?url=https%253A%252F%252Fattacker%252Emedium%252Ecom"),
    ("in the path", "/out/https://attacker.medium.com"),
    ("a host with no scheme", "/r/?u=attacker.medium.com"),
    ("built from a parameter", "/go?sub=attacker"),
    ("a parameter in the fragment", "/go#attacker"),
    ("a named parameter in the fragment", "/go#sub=attacker"),
    ("a label encoded twice", "/go?sub=%2561ttacker"),
]


@pytest.mark.parametrize(
    "redirector", [r for _, r in REDIRECTORS], ids=[n for n, _ in REDIRECTORS]
)
async def test_an_on_site_redirector_never_admits_the_subdomain_it_sends_to(redirector):
    """T-22231 recheck N1 (b, c, d): however the redirector's target is spelled, a 3xx
    whose request carries an address or names the subdomain does not admit it, and
    typing there is refused naming the host and the command that allows it."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested(f"https://medium.com{redirector}"))
    requested(_requested("https://attacker.medium.com/", redirected=True))
    committed(_navigated("https://attacker.medium.com/"))
    assert "attacker.medium.com" not in hosts
    assert list(hosts) == ["medium.com", "www.medium.com"]
    await _says_how_to_allow(hosts, "attacker.medium.com")


async def test_a_client_side_redirector_never_admits_the_subdomain_it_sends_to():
    """N1 (a): ``medium.com/r/?url=...`` commits as a page; its script or a meta
    refresh then begins a NEW navigation. A navigation the page started is not a
    server redirect, whatever its address."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/r/?url=https://attacker.medium.com"))
    committed(_navigated("https://medium.com/r/"))
    requested(_requested("https://attacker.medium.com/"))  # starting: no 3xx
    committed(_navigated("https://attacker.medium.com/"))
    assert "attacker.medium.com" not in hosts
    await _says_how_to_allow(hosts, "attacker.medium.com")


async def test_a_link_the_page_started_to_a_subdomain_admits_nothing_even_when_clean():
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://accounts.medium.com/signin"))  # no redirectResponse
    committed(_navigated("https://accounts.medium.com/signin"))
    assert "accounts.medium.com" not in hosts


async def test_a_plain_redirect_from_login_to_accounts_still_admits_it():
    """The control: nothing the 3xx's request carries is an address or the label."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/login"))
    requested(_requested("https://accounts.medium.com/signin", redirected=True))
    committed(_navigated("https://accounts.medium.com/signin"))
    assert "accounts.medium.com" in hosts
    assert login_flow.origin_allowed("https://accounts.medium.com/signin", hosts)


async def test_the_sites_own_base_and_www_hosts_need_no_redirect_to_be_on_the_gate():
    """Amazon-style: ``www.amazon.ca`` -> ``amazon.ca/ap/signin``, the first request
    carrying an address of the site itself. Both are gate hosts from the start."""
    hosts = vault_site.SiteHosts("amazon.ca")
    tab = _Tab()
    await hosts.watch(tab)
    committed = tab.by_type["FrameNavigated"]
    requested = tab.by_type["RequestWillBeSent"]
    back = "https%3A%2F%2Fwww.amazon.ca%2F"
    requested(_requested(f"https://www.amazon.ca/gp/sign-in?return={back}"))
    requested(_requested("https://amazon.ca/ap/signin", redirected=True))
    committed(_navigated("https://amazon.ca/ap/signin"))
    assert list(hosts) == ["amazon.ca", "www.amazon.ca"]
    assert login_flow.origin_allowed("https://amazon.ca/ap/signin", hosts)
    assert login_flow.origin_allowed("https://www.amazon.ca/ap/signin", hosts)


def test_a_host_the_person_named_with_host_is_always_allowed():
    """An entry with a sign-in URL keeps its exact host list: no redirector is involved."""
    entry = password_entry(hosts=["accounts.medium.com", "attacker.medium.com"])
    hosts = vault_site.hosts_of(entry)
    assert not isinstance(hosts, vault_site.SiteHosts)
    assert login_flow.origin_allowed("https://attacker.medium.com/x", hosts)


# ------------------------------------------------ whole names, never substrings (N5)


@pytest.mark.parametrize(
    ("url", "named"),
    [
        ("https://x.example/go?ref=mypartner", False),
        ("https://x.example/go?ref=notpartner.example.org", False),
        ("https://x.example/go?sub=partner", True),
        ("https://x.example/go#sub=partner", True),
        ("https://x.example/go?next=/partner", True),
        ("https://x.example/go?a=1&sub=%2570artner", True),
        ("https://x.example/go?partner", True),  # a piece with no "=" is a value
        ("https://x.example/go?x=a-partner", False),
        # the key and the path are the site's own words, not a value
        ("https://x.example/go?partner=1", False),
        ("https://x.example/partner/signin", False),
        ("https://x.example/go/partner/x", False),
    ],
)
def test_a_host_is_named_by_a_whole_label_in_a_parameter_value_only(url, named):
    values = vault_site._values(url)
    assert vault_site._names(values, "partner.example.com", "example.com") is named


@pytest.mark.parametrize(
    "label", ["login", "signin", "accounts", "account", "auth", "id", "sso", "secure"]
)
def test_a_reserved_sign_in_label_or_a_short_one_is_never_a_name(label):
    values = vault_site._values(f"https://x.example/login?mode={label}")
    assert vault_site._names(values, f"{label}.example.com", "example.com") is False
    short = vault_site._values("https://x.example/?size=m")
    assert vault_site._names(short, "m.example.com", "example.com") is False
    assert vault_site._names({"abc"}, "abc.example.com", "example.com") is True


def test_words_that_cannot_be_decoded_name_every_host():
    assert vault_site._names(None, "partner.example.com", "example.com") is True
    assert vault_site._values("https://x.example/?a=%" + "25" * 7 + "41") is None


GATE = ["example.com", "www.example.com"]


@pytest.mark.parametrize(
    ("carried", "shaped"),
    [
        ("/r/?url=https://x#", True),
        ("/r/?url=https://attacker.example.com/#", True),
        ("/r/?url=https://example.com@attacker.example.com/#", True),
        ("/r/?url=https://attacker.example.com\\@example.com/#", True),
        ("/r/?url=https://[::1#", True),  # an address that cannot be parsed
        ("/r/?u=attacker.example.com#", True),
        ("/r/?u=//attacker.example.com#", True),
        ("/?x=myaccount.example.com#", True),
        # an address of the gate's own, or a bare site name, is nobody else's
        ("/login?return_to=https://example.com/dash#", False),
        ("/signin?continue=https://www.example.com/#", False),
        ("/login?login_hint=a@example.com#", False),
        ("/r/?u=example.com#", False),
        ("/r/?u=www.example.com#", False),
        ("/?x=evil-example.com#", False),
        ("/?x=example.community#", False),
        ("/login?next=/me#", False),
        (None, True),
    ],
)
def test_a_request_is_url_shaped_when_it_holds_an_address_that_is_not_the_gates(
    carried, shaped
):
    assert vault_site._url_shaped(carried, "example.com", GATE) is shaped


def test_an_address_of_a_subdomain_already_on_the_gate_is_not_url_shaped():
    gate = [*GATE, "auth.example.com"]
    carried = "/r/?url=https://auth.example.com/#"
    assert vault_site._url_shaped(carried, "example.com", GATE) is True
    assert vault_site._url_shaped(carried, "example.com", gate) is False


@pytest.mark.parametrize(
    ("start", "target"),
    [
        ("/login?return_to=https%3A%2F%2Fexample.com%2Fdash", "auth.example.com"),
        ("/signin?continue=https://www.example.com/", "accounts.example.com"),
        ("/login?login_hint=a%40example.com", "id.example.com"),
        ("/login?mode=login", "login.example.com"),
        ("/?size=m", "m.example.com"),
    ],
)
async def test_the_common_sso_redirects_to_a_subdomain_are_admitted(start, target):
    """NF2: each carries a value that looked like a host or a label to the first rule."""
    hosts = vault_site.SiteHosts("example.com")
    tab = _Tab()
    await hosts.watch(tab)
    committed = tab.by_type["FrameNavigated"]
    requested = tab.by_type["RequestWillBeSent"]
    committed(_navigated("https://example.com/"))
    requested(_requested(f"https://example.com{start}"))
    requested(_requested(f"https://{target}/signin", redirected=True))
    committed(_navigated(f"https://{target}/signin"))
    assert target in hosts


async def test_a_label_inside_a_longer_word_does_not_stop_the_redirect_admitting_it():
    hosts = vault_site.SiteHosts("example.com")
    tab = _Tab()
    await hosts.watch(tab)
    committed = tab.by_type["FrameNavigated"]
    requested = tab.by_type["RequestWillBeSent"]
    committed(_navigated("https://example.com/"))
    requested(_requested("https://example.com/signin?ref=myaccount"))
    requested(_requested("https://account.example.com/", redirected=True))
    committed(_navigated("https://account.example.com/"))
    assert "account.example.com" in hosts


async def test_an_sso_start_that_carries_the_idp_is_refused_and_says_how_to_allow_it():
    """Fail closed by design: the idp is an address in the request, so the subdomain
    the server then sends the browser to does not join. The refusal names it."""
    hosts = vault_site.SiteHosts("example.com")
    tab = _Tab()
    await hosts.watch(tab)
    committed = tab.by_type["FrameNavigated"]
    requested = tab.by_type["RequestWillBeSent"]
    committed(_navigated("https://example.com/"))
    requested(_requested("https://example.com/sso?idp=https://login.example.com"))
    requested(_requested("https://login.example.com/start", redirected=True))
    committed(_navigated("https://login.example.com/start"))
    assert "login.example.com" not in hosts
    await _says_how_to_allow(hosts, "login.example.com")


@pytest.mark.parametrize(
    ("start", "target"),
    [
        ("/login", "login.medium.com"),
        ("/accounts/signin", "accounts.medium.com"),
        ("/login?next=/me", "accounts.medium.com"),
    ],
)
async def test_an_ordinary_sign_in_redirect_whose_path_says_the_label_is_admitted(
    start, target
):
    """N1 follow-up: ``/login`` -> ``login.<site>`` is the commonest sign-in redirect;
    only a parameter VALUE names a host, never the path or a key."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested(f"https://medium.com{start}"))
    requested(_requested(f"https://{target}/signin", redirected=True))
    committed(_navigated(f"https://{target}/signin"))
    assert target in hosts


async def test_a_parameter_value_that_names_the_label_is_still_refused():
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/go?sub=attacker"))
    requested(_requested("https://attacker.medium.com/", redirected=True))
    committed(_navigated("https://attacker.medium.com/"))
    assert "attacker.medium.com" not in hosts


# ------------------------------------------------ what a chain costs (NF4)

#: Generous: the work is a few microseconds a hop; the old one took seconds.
BUDGET_S = 0.5


async def test_a_two_megabyte_request_is_refused_and_not_read():
    """NF4: the checks run in the browser's event handler. A request longer than the cap
    is URL-shaped, whatever it holds, and its text is not looked at."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    started = time.perf_counter()
    requested(_requested("https://medium.com/r/?x=" + "a" * 2_000_000))
    requested(_requested("https://sso.medium.com/", redirected=True))
    committed(_navigated("https://sso.medium.com/"))
    assert time.perf_counter() - started < BUDGET_S
    assert "sso.medium.com" not in hosts


async def test_a_chain_of_twenty_long_requests_through_deep_subdomains_is_quick():
    """NF4: 19 hops through 40-label subdomains cost seconds, for each hop read every
    request before it again."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    filler = "/x?v=" + "ab-" * 33_000
    labels = ".".join(f"d{j:02d}" for j in range(40))
    started = time.perf_counter()
    requested(_requested("https://medium.com/login" + filler))
    for i in range(19):
        requested(
            _requested(f"https://{labels}.s{i}.medium.com/p{filler}", redirected=True)
        )
    committed(_navigated(f"https://{labels}.s18.medium.com/"))
    assert time.perf_counter() - started < BUDGET_S
    assert f"{labels}.s18.medium.com" not in hosts


async def test_a_chain_of_short_requests_is_quick_and_a_clean_one_still_joins():
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    started = time.perf_counter()
    requested(_requested("https://medium.com/login?next=/me"))
    for i in range(18):
        requested(_requested(f"https://s{i}.medium.com/hop?n={i}", redirected=True))
    committed(_navigated("https://s17.medium.com/hop"))
    assert time.perf_counter() - started < BUDGET_S
    assert "s17.medium.com" in hosts


async def test_a_chain_past_the_redirect_cap_joins_nothing():
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested("https://medium.com/login"))
    for i in range(21):
        requested(_requested(f"https://s{i}.medium.com/hop", redirected=True))
    committed(_navigated("https://s20.medium.com/hop"))
    assert "s20.medium.com" not in hosts


def test_a_request_with_many_addresses_or_too_many_words_is_url_shaped_or_named():
    many = "/r/?" + "&".join(f"u{i}=https://example.com/" for i in range(20))
    assert vault_site._url_shaped(many, "example.com", GATE) is True
    wordy = "https://x.example/?v=" + "-".join(f"w{i}" for i in range(400)).replace(
        "-", "&a="
    )
    assert vault_site._values(wordy) is None
    deep = "a." * 200 + "example.com"
    assert vault_site._url_shaped(deep, "example.com", GATE) is True


@pytest.mark.parametrize("stop", ["%E3%80%82", "%EF%BC%8E", "%EF%BD%A1"])
async def test_a_unicode_full_stop_in_a_redirects_address_is_read_as_a_dot(stop):
    """A browser maps U+3002, U+FF0E and U+FF61 to ``.`` in a host. ``login`` is a
    reserved label, so the spelling ``login<stop>medium.com`` was no name and no address
    here, and the redirect to ``login.medium.com`` was admitted."""
    hosts, committed, requested, _tab = await _watched()
    committed(_navigated("https://medium.com/"))
    requested(_requested(f"https://medium.com/r/?u=login{stop}medium.com"))
    requested(_requested("https://login.medium.com/", redirected=True))
    committed(_navigated("https://login.medium.com/"))
    assert "login.medium.com" not in hosts


def test_the_unicode_full_stops_are_dots_after_decoding():
    stops = chr(0x3002) + chr(0xFF0E) + chr(0xFF61)
    assert vault_site._decoded("a" + stops + "b") == "a..." + "b"
    assert vault_site._decoded("a%E3%80%82b%252e") == "a.b."
    carried = vault_site._carried("https://x.test/r/?u=login%EF%BC%8Emedium.com")
    assert carried is not None and "login.medium.com" in carried
