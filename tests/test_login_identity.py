"""``login_identity``: the one identity page of another domain a provider login's walk
may read and press the provider's button on, and what it will not admit."""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import login_identity, vault_site

SITE = "seller.example"
BACK = "https://seller.example/login/ssoLogin.as"


def identity(host="account.vendor.example", **query):
    query = {"client_id": "x", "redirect_uri": BACK, **query}
    from urllib.parse import urlencode

    return f"https://{host}/iam/oauth2/authorize?{urlencode(query)}"


def gate():
    scope = vault_site.DiscoveryHosts(SITE)
    base = lambda url: vault_site.host_in_site(  # noqa: E731  PERMANENT(a one-line stand-in for the walk's host gate)
        vault_site.https_host(url) or "", SITE
    )
    return login_identity.Gate(base, scope)


def test_an_authorize_page_that_sends_back_to_the_site_is_an_identity_page():
    scope = vault_site.DiscoveryHosts(SITE)
    assert login_identity.identity_host(identity(), scope) == "account.vendor.example"


@pytest.mark.parametrize(
    "redirect",
    [
        "https://evil.example/login/ssoLogin.as",
        "https://seller.example.evil.example/x",
        "http://seller.example/login/ssoLogin.as",
        "https://seller.example:8443/x",
        "https://user:pw@seller.example/x",
        "not a url",
        "",
    ],
)
def test_a_page_whose_redirect_uri_is_not_the_site_is_not_admitted(redirect):
    scope = vault_site.DiscoveryHosts(SITE)
    assert login_identity.identity_host(identity(redirect_uri=redirect), scope) is None


def test_a_page_with_no_redirect_uri_is_not_admitted():
    scope = vault_site.DiscoveryHosts(SITE)
    url = "https://account.vendor.example/iam/oauth2/authorize?client_id=x"
    assert login_identity.identity_host(url, scope) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://account.vendor.example/a?redirect_uri=" + BACK,
        "https://account.vendor.example:8443/a?redirect_uri=" + BACK,
        "https://u:p@account.vendor.example/a?redirect_uri=" + BACK,
        "https://acc%6funt.vendor.example/a?redirect_uri=" + BACK,
        "https://acc ount.example/a?redirect_uri=" + BACK,
    ],
)
def test_the_identity_page_itself_must_be_plain_https(url):
    scope = vault_site.DiscoveryHosts(SITE)
    assert login_identity.identity_host(url, scope) is None


def test_a_redirect_uri_on_a_subdomain_of_the_site_counts():
    scope = vault_site.DiscoveryHosts(SITE)
    url = identity(redirect_uri="https://sso.seller.example/back")
    assert login_identity.identity_host(url, scope) == "account.vendor.example"


def test_the_gate_still_allows_the_sites_own_hosts_and_notes_no_identity_host():
    allowed = gate()
    assert allowed("https://seller.example/login")
    assert allowed("https://www.seller.example/")
    assert allowed.host is None
    assert not allowed("https://evil.example/")


def test_the_gate_admits_the_first_identity_host_and_only_that_one():
    allowed = gate()
    assert allowed(identity())
    assert allowed.host == "account.vendor.example"
    assert allowed(identity(host="account.vendor.example", extra="1"))
    assert not allowed(identity(host="other.vendor.example"))
    assert allowed.host == "account.vendor.example"


def test_the_gate_refuses_a_page_that_only_looks_like_one():
    allowed = gate()
    assert not allowed("https://account.vendor.example/iam/oauth2/authorize")
    assert not allowed(identity(redirect_uri="https://evil.example/x"))
    assert allowed.host is None
