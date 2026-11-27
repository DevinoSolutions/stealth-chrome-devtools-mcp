"""The vendored Public Suffix List and the algorithm that reads it (T-22231)."""

from __future__ import annotations

import pytest

from stealth_chrome_devtools_mcp.embedded import public_suffix


def test_the_snapshot_is_vendored_with_its_source_and_date_and_license():
    head = public_suffix.DATA.read_text(encoding="utf-8").splitlines()[:12]
    text = "\n".join(head)
    assert "https://publicsuffix.org/list/public_suffix_list.dat" in text
    assert "fetched 2026-11-26" in text
    assert "Mozilla Public" in text  # the list's own license header is kept


def test_both_sections_of_the_list_are_read():
    exact, wildcard, exception = public_suffix._rules()
    assert {"com", "co.uk", "ca"} <= exact  # ICANN
    assert {"github.io", "herokuapp.com", "blogspot.com"} <= exact  # PRIVATE
    assert "ck" in wildcard  # *.ck
    assert "www.ck" in exception  # !www.ck
    assert len(exact) > 8000


@pytest.mark.parametrize(
    ("host", "suffix", "registrable"),
    [
        ("amazon.ca", "ca", "amazon.ca"),
        ("www.amazon.ca", "ca", "amazon.ca"),
        ("bbc.co.uk", "co.uk", "bbc.co.uk"),
        ("a.b.bbc.co.uk", "co.uk", "bbc.co.uk"),
        ("co.uk", "co.uk", None),
        ("com", "com", None),
        ("you.github.io", "github.io", "you.github.io"),
        ("github.io", "github.io", None),
        ("x.blogspot.com", "blogspot.com", "x.blogspot.com"),
        # a wildcard rule: every name under ck is a suffix; an exception rule undoes it
        ("foo.ck", "foo.ck", None),
        ("bar.foo.ck", "foo.ck", "bar.foo.ck"),
        ("www.ck", "ck", "www.ck"),
        ("city.kawasaki.jp", "kawasaki.jp", "city.kawasaki.jp"),
        ("x.kawasaki.jp", "x.kawasaki.jp", None),
        # no rule at all: the last label is the suffix
        ("example.unlistedtld", "unlistedtld", "example.unlistedtld"),
        ("localhost", "localhost", None),
        # the Unicode rules of the list are read as punycode, the form a URL has
        ("xn--bcher-kva.de", "de", "xn--bcher-kva.de"),
        ("shop.xn--55qx5d.cn", "xn--55qx5d.cn", "shop.xn--55qx5d.cn"),
    ],
)
def test_the_suffix_and_the_registrable_domain_follow_the_lists_algorithm(
    host, suffix, registrable
):
    assert public_suffix.suffix(host) == suffix
    assert public_suffix.registrable(host) == registrable


def test_the_label_is_the_name_left_of_the_suffix():
    assert public_suffix.label("accounts.google.com") == "google"
    assert public_suffix.label("login.bbc.co.uk") == "bbc"
    assert public_suffix.label("co.uk") is None
