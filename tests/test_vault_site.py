"""A login's site: the host gate, the refused suffixes, the label (T-22231).

No browser and no vault: ``embedded.vault_site`` is pure, and ``login_flow.origin_allowed``
is the one function that decides where a password may be typed, so the gate is asked
through it.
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
        ("www.amazon.ca", vault_site.Target(site="www.amazon.ca")),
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
        "wordpress.com",
    ],
)  # fmt: skip
def test_a_public_suffix_or_shared_hosting_parent_is_refused(site):
    with pytest.raises(vault_site.SiteError, match="--login-url"):
        vault_site.parse_target(site)


def test_a_site_under_a_shared_parent_is_its_owners_and_is_accepted():
    for site in ("you.github.io", "bbc.co.uk", "app.vercel.app", "amazon.ca"):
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
    ],
)
def test_the_label_is_the_name_left_of_the_public_suffix(host, label):
    assert vault_site.default_label(host) == label


def test_an_address_has_no_name_to_use():
    with pytest.raises(vault_site.SiteError, match="IP address"):
        vault_site.default_label("127.0.0.1")


# ------------------------------------------------------------ the gate


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("amazon.ca", True),
        ("www.amazon.ca", True),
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
    assert (host in vault_site.SiteHosts("amazon.ca")) is allowed


def test_a_site_only_entry_is_typed_on_https_pages_of_the_site_only():
    hosts = vault_site.hosts_of({"kind": "password", "site": "amazon.ca"})
    allowed = login_flow.origin_allowed
    assert allowed("https://www.amazon.ca/ap/signin", hosts)
    assert allowed("https://amazon.ca/", hosts)
    assert not allowed("http://www.amazon.ca/ap/signin", hosts)  # https only
    assert not allowed("https://www.amazon.ca:8443/", hosts)  # the default port only
    assert not allowed("https://evilamazon.ca/", hosts)
    assert not allowed("https://amazon.ca.evil.com/", hosts)
    assert not allowed("https://amazon.ca@evil.com/", hosts)  # userinfo trick
    assert not allowed("https://user:pw@www.amazon.ca/", hosts)
    assert not allowed("chrome-error://chromewebdata/", hosts)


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


def test_the_cookie_read_covers_the_site_and_the_subdomain_the_page_is_on():
    hosts = vault_site.hosts_of({"kind": "password", "site": "amazon.ca"})
    urls = login_evidence.urls_for(hosts, "https://www.amazon.ca/ap/signin?x=1")
    assert urls == ["https://amazon.ca/", "https://www.amazon.ca/"]
    assert login_evidence.urls_for(hosts, "https://evil.example/") == [
        "https://amazon.ca/"
    ]


@pytest.mark.parametrize("site", ["com", "co.uk", "github.io", "", "a b.com"])
def test_a_site_only_entry_with_a_site_that_cannot_bound_a_password_has_no_gate(site):
    """The CLI never stores one; a vault file edited by hand must not turn ``com`` into
    "every .com host" for a password."""
    with pytest.raises(vault_site.SiteError):
        vault_site.hosts_of({"kind": "password", "site": site})
