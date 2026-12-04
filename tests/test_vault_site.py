"""A login's site: the host gate, the refused suffixes, the label (T-22231, T-23723).

No browser and no vault: ``embedded.vault_site`` is pure, and ``login_flow.origin_allowed``
is the one function that decides where a password may be typed, so the gate is asked
through it. A site-only login is typed on the site, ``www.`` and the hosts recorded for it
and NOWHERE ELSE: no host joins the gate while a login runs.
"""

from __future__ import annotations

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
def test_the_default_hosts_are_the_site_and_www_and_nothing_else(site):
    assert vault_site.default_hosts(site) == ["amazon.ca", "www.amazon.ca"]


def test_a_site_only_entry_is_typed_on_https_pages_of_the_site_and_www_only():
    hosts = vault_site.hosts_of({"kind": "password", "site": "amazon.ca"})
    assert hosts == ["amazon.ca", "www.amazon.ca"]
    allowed = login_flow.origin_allowed
    assert allowed("https://www.amazon.ca/ap/signin", hosts)
    assert allowed("https://amazon.ca/", hosts)
    assert not allowed("https://accounts.amazon.ca/", hosts)  # a subdomain is not it
    assert not allowed("http://www.amazon.ca/ap/signin", hosts)  # https only
    assert not allowed("https://www.amazon.ca:8443/", hosts)  # the default port only
    assert not allowed("https://evilamazon.ca/", hosts)
    assert not allowed("https://amazon.ca.evil.com/", hosts)
    assert not allowed("https://amazon.ca@evil.com/", hosts)  # userinfo trick
    assert not allowed("https://user:pw@www.amazon.ca/", hosts)
    assert not allowed("chrome-error://chromewebdata/", hosts)


def test_the_recorded_hosts_are_the_gate_after_the_site_and_www_without_repeats():
    entry = {
        "kind": "password",
        "site": "amazon.ca",
        "hosts": ["accounts.amazon.ca", "www.amazon.ca", "accounts.amazon.ca"],
    }
    assert vault_site.hosts_of(entry) == [
        "amazon.ca",
        "www.amazon.ca",
        "accounts.amazon.ca",
    ]
    hosts = vault_site.hosts_of(entry)
    assert login_flow.origin_allowed("https://accounts.amazon.ca/signin", hosts)
    assert not login_flow.origin_allowed("https://other.amazon.ca/", hosts)
    assert not login_flow.origin_allowed("https://evil.example/", hosts)


def test_the_gate_of_a_login_never_changes_while_it_runs():
    """T-23723: a login's gate is a plain list. Asking it where a password may go, any
    number of times, with any address, adds nothing to it (it once grew when the tab
    landed on a subdomain)."""
    hosts = vault_site.hosts_of({"kind": "password", "site": "amazon.ca"})
    assert type(hosts) is list
    login_flow.land(hosts, "https://accounts.amazon.ca/signin")
    login_flow.land(hosts, "https://www.amazon.ca/")
    login_flow.land(hosts, "https://accounts.amazon.ca/signin")
    assert hosts == ["amazon.ca", "www.amazon.ca"]
    assert not login_flow.origin_allowed("https://accounts.amazon.ca/x", hosts)


def test_an_entry_with_a_login_url_keeps_its_exact_host_list():
    """Existing entries are not widened: no subdomain, no parent, no site match."""
    entry = password_entry()  # site example.com, hosts [accounts.example.com]
    hosts = vault_site.hosts_of(entry)
    assert hosts == ["accounts.example.com"]
    allowed = login_flow.origin_allowed
    assert allowed("https://accounts.example.com/signin", hosts)
    assert not allowed("https://www.example.com/", hosts)  # the site is not the gate
    assert not allowed("https://example.com/", hosts)
    assert not allowed("https://x.accounts.example.com/", hosts)  # no subdomains


def test_a_host_the_person_named_with_host_is_always_allowed():
    entry = password_entry(hosts=["accounts.medium.com", "attacker.medium.com"])
    hosts = vault_site.hosts_of(entry)
    assert login_flow.origin_allowed("https://attacker.medium.com/x", hosts)


def test_the_cookie_read_covers_every_host_on_the_gate():
    entry = {"kind": "password", "site": "amazon.ca", "hosts": ["accounts.amazon.ca"]}
    hosts = vault_site.hosts_of(entry)
    urls = login_evidence.urls_for(hosts, "https://www.amazon.ca/ap/signin?x=1")
    assert sorted(urls) == [
        "https://accounts.amazon.ca/",
        "https://amazon.ca/",
        "https://www.amazon.ca/",
    ]


@pytest.mark.parametrize("site", ["com", "co.uk", "github.io", "", "a b.com"])
def test_a_site_only_entry_with_a_site_that_cannot_bound_a_password_has_no_gate(site):
    """The CLI never stores one; a vault file edited by hand must not turn ``com`` into
    "every .com host" for a password."""
    with pytest.raises(vault_site.SiteError):
        vault_site.hosts_of({"kind": "password", "site": site})


def test_the_gate_text_names_every_host_it_allows():
    text = vault_site.gate_text("www.amazon.ca")
    assert text == "it may be typed on https://amazon.ca/, https://www.amazon.ca/ only"
    more = vault_site.gate_text("amazon.ca", ["amazon.ca", "accounts.amazon.ca"])
    assert (
        more
        == "it may be typed on https://amazon.ca/, https://accounts.amazon.ca/ only"
    )


@pytest.mark.parametrize(
    ("hosts", "ok"),
    [
        (["amazon.ca"], True),
        (["a.b-c.example"], True),
        ([], False),
        ("amazon.ca", False),
        (["Amazon.ca"], False),
        (["https://amazon.ca"], False),
        (["amazon.ca:8443"], False),
        (["amazon.ca/x"], False),
        (["*.amazon.ca"], False),
        ([5], False),
    ],
)
def test_the_recorded_hosts_are_bare_lowercase_hostnames(hosts, ok):
    assert (vault_site.hosts_problem(hosts) is None) is ok


# ------------------------------------------- the walk a person makes (nothing typed)


def test_a_discovery_gate_reaches_any_host_of_the_site_but_lists_only_two():
    walk = vault_site.DiscoveryHosts("www.amazon.ca")
    assert list(walk) == ["amazon.ca", "www.amazon.ca"]
    for host in ("accounts.amazon.ca", "a.b.amazon.ca"):
        assert host in walk
    for host in ("evilamazon.ca", "amazon.ca.evil.com", "amazon.com", ""):
        assert host not in walk
    assert login_flow.origin_allowed("https://accounts.amazon.ca/signin", walk)
    assert not login_flow.origin_allowed("http://accounts.amazon.ca/signin", walk)
    assert not login_flow.origin_allowed("https://accounts.amazon.ca:8443/", walk)


def test_a_discovery_gate_remembers_each_https_host_of_the_site_it_landed_on():
    walk = vault_site.DiscoveryHosts("amazon.ca")
    for url in (
        "https://amazon.ca/",
        "https://accounts.amazon.ca/signin",
        "https://accounts.amazon.ca/again",
        "http://plain.amazon.ca/",  # not https
        "https://evilamazon.ca/",  # not of the site
        "https://x.amazon.ca:8443/",  # not the default port
        "https://user@u.amazon.ca/",  # userinfo
        "about:blank",
        "chrome-error://chromewebdata/",
    ):
        walk.land(url)
    assert walk.seen == ["amazon.ca", "accounts.amazon.ca"]


# ------------------------------------------------------------ odd spellings of a host

TRAILING_DOT = "https://amazon.ca./ap/signin"
PUNYCODE = "xn--bcher-kva.de"


def test_a_host_with_a_trailing_dot_is_another_host_and_is_refused():
    hosts = ["amazon.ca"]
    assert not login_flow.origin_allowed(TRAILING_DOT, hosts)
    assert not login_flow.origin_allowed("https://www.amazon.ca./", hosts)
    assert login_flow.origin_allowed("https://amazon.ca/ap/signin", hosts)


def test_a_host_is_compared_in_the_form_a_url_has_it():
    """Chrome hands a URL's host as lower-case punycode: a stored punycode host
    matches that, and the Unicode spelling or a look-alike does not."""
    hosts = [PUNYCODE]
    assert login_flow.origin_allowed(f"https://{PUNYCODE}/login", hosts)
    assert login_flow.origin_allowed(f"https://{PUNYCODE.upper()}/login", hosts)
    assert not login_flow.origin_allowed("https://bücher.de/login", hosts)
    assert not login_flow.origin_allowed("https://xn--bcher-kva.de./login", hosts)
    assert not login_flow.origin_allowed("https://xn--bcher-kvb.de/login", hosts)


def test_a_site_must_be_written_as_punycode_not_unicode():
    assert vault_site.site_problem(PUNYCODE) is None
    assert vault_site.site_problem("bücher.de") is not None


# ------------------------------------------------------- T-23723 review


def test_the_walks_gate_keeps_only_hosts_an_entry_can_store_and_says_the_rest():
    """Chrome keeps ``_`` in a host name; ``hosts_problem`` refuses it. The walk must
    not hand it on as a host to record."""
    gate = vault_site.DiscoveryHosts("amazon.ca")
    gate.land("https://my_sso.amazon.ca/x")
    gate.land("https://accounts.amazon.ca/signin")
    gate.land("https://my_sso.amazon.ca/y")  # once
    assert gate.seen == ["accounts.amazon.ca"]
    assert gate.unrecordable == ["my_sso.amazon.ca"]
    assert vault_site.hosts_problem(gate.seen) is None


@pytest.mark.parametrize("site", ["www.github.io", "www.co.uk", "www.herokuapp.com"])
def test_a_site_is_judged_without_its_www_so_www_hides_no_public_suffix(site):
    """``www.`` is dropped by every user of a site (the gate, the walk), so the
    public-suffix judgement is of the name they use: ``www.github.io`` is
    ``github.io``, every name under which is someone else's."""
    assert vault_site.site_problem(site) is not None
    assert vault_site.site_problem(site.removeprefix("www.")) is not None
    with pytest.raises(vault_site.SiteError):
        vault_site.hosts_of({"kind": "password", "site": site})


def test_a_registrable_site_with_www_is_still_a_site():
    assert vault_site.site_problem("www.amazon.ca") is None
    assert vault_site.site_problem("www.you.github.io") is None
    assert vault_site.site_problem("www.") is not None  # nothing after it


def test_the_one_command_that_names_a_host_is_additive_and_has_a_form_for_a_host_to_name():
    both = ["amazon.ca", "www.amazon.ca"]
    assert vault_site.allow_command("amazon", both, "accounts.amazon.ca") == (
        "stealthy login edit amazon --host amazon.ca --host www.amazon.ca "
        "--host accounts.amazon.ca"
    )
    assert vault_site.allow_command("amazon", both, vault_site.ANY_HOST) == (
        "stealthy login edit amazon --host amazon.ca --host www.amazon.ca --host HOST"
    )
    # a piece a shell would read as more than a name: the bare command
    assert vault_site.allow_command("amazon", ["a$b.ca"], "x.ca") == (
        "stealthy login edit amazon"
    )
