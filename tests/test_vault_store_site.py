"""A password entry that names only its site, and the vaults that came before (T-22231).

Synthetic credentials; a vault file under a temporary directory.
"""

from __future__ import annotations

import json

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    login_flow,
    secret_registry,
    vault_crypto,
    vault_site,
    vault_store,
)
from vault_helpers import PASSPHRASE, password_entry, provider_entry, reset

SECRET = "Tr0ub4dor&3-marker"


def site_entry(**overrides):
    entry = password_entry(site="amazon.ca", password=SECRET)
    del entry["login_url"], entry["hosts"]
    entry.update(overrides)
    return entry


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    reset()
    yield
    reset()


def write(entries, *, bound=False):
    header = vault_crypto.new_header(bound=bound)
    key = vault_crypto.derive_key(PASSPHRASE, header)
    vault_crypto.write_file(
        vault_store.VAULT_PATH, vault_crypto.seal(key, header, {"entries": entries})
    )
    return key


# ------------------------------------------------------------------ validation


def test_a_password_entry_may_leave_out_its_login_url_and_hosts():
    vault_store.validate({"amazon": site_entry()})


@pytest.mark.parametrize(
    "site", ["amazon", "co.uk", "github.io", "1.2.3.4", "Amazon.CA", "amazon.ca/x", ""]
)
def test_a_site_only_entry_needs_a_site_that_can_bound_a_password(site):
    with pytest.raises(ValueError, match="amazon"):
        vault_store.validate({"amazon": site_entry(site=site)})


def test_a_site_only_entry_may_record_the_hosts_it_signs_in_on():
    """T-23723: ``hosts`` on an entry with no ``login_url`` is what a person recorded."""
    vault_store.validate({"amazon": site_entry(hosts=["amazon.ca", "www.amazon.ca"])})
    vault_store.validate({"amazon": site_entry(hosts=["accounts.amazon.ca"])})


@pytest.mark.parametrize(
    "hosts",
    [
        [],
        "www.amazon.ca",
        ["WWW.amazon.ca"],
        ["https://www.amazon.ca"],
        ["a.ca/x"],
        [5],
    ],
)
def test_a_site_only_entry_refuses_hosts_that_are_not_bare_hostnames(hosts):
    with pytest.raises(ValueError, match="hosts must be"):
        vault_store.validate({"amazon": site_entry(hosts=hosts)})


def test_an_entry_with_a_login_url_is_judged_as_it_always_was():
    # a site that would be refused for a site-only entry is fine beside a login URL
    vault_store.validate({"w": password_entry(site="github.io")})
    vault_store.validate({"w": password_entry(site="s")})
    with pytest.raises(ValueError, match="login_url"):
        vault_store.validate({"w": password_entry(login_url="http://a.example/")})
    with pytest.raises(ValueError, match="hosts must include"):
        vault_store.validate({"w": password_entry(hosts=["other.example.com"])})
    with pytest.raises(ValueError, match="hosts must be"):
        vault_store.validate({"w": password_entry(hosts=[])})


def test_a_login_url_that_is_not_a_url_is_not_a_site_only_entry():
    for bad in ("", "amazon.ca", 5):
        with pytest.raises(ValueError, match="login_url"):
            vault_store.validate({"w": password_entry(login_url=bad)})


# ------------------------------------------------------------------ old vaults


def test_a_vault_of_entries_written_before_still_opens_and_behaves_the_same():
    """Entries as 2.1.70 wrote them, in a version 1 file: they open, list, hand out
    their password only as a Secret, and keep the exact host list they were given."""
    old = password_entry()
    key = write({"work": old, "shop": provider_entry()})
    assert vault_store.unlock(key, None) == 2
    entry = vault_store.entry("work")
    assert isinstance(entry["password"], secret_registry.Secret)
    assert entry["login_url"] == old["login_url"]
    assert vault_site.hosts_of(entry) == ["accounts.example.com"]
    assert type(vault_site.hosts_of(entry)) is list  # not a gate with a rule in it
    rows = {row["label"]: row for row in vault_store.public_entries()}
    assert rows["work"] == {
        "label": "work",
        "kind": "password",
        "site": "example.com",
        "hosts": ["accounts.example.com"],
        "login_url_host": "accounts.example.com",
        "subdomains": ["accounts.example.com"],
        "note": (
            "accounts.example.com is a subdomain of example.com: if example.com "
            "gives its users their own subdomains, check that it is the one meant"
        ),
        "frozen": None,
    }
    assert rows["shop"]["via"] == "work"
    vault_store.validate({"work": old})


def test_a_bound_vault_with_both_kinds_of_entry_opens():
    key = write({"work": password_entry(), "amazon": site_entry()}, bound=True)
    assert vault_store.unlock(key, None) == 2
    assert vault_store.entry("work")["login_url"]
    assert "login_url" not in vault_store.entry("amazon")


def test_list_logins_shows_the_site_of_a_site_only_entry_and_never_a_secret():
    key = write({"amazon": site_entry(show_username=False)})
    vault_store.unlock(key, None)
    assert vault_store.public_entries() == [
        {
            "label": "amazon",
            "kind": "password",
            "site": "amazon.ca",
            "hosts": ["amazon.ca", "www.amazon.ca"],
            "login_url_host": None,
            "frozen": None,
        }
    ]
    assert SECRET not in repr(vault_store.public_entries())


def test_a_site_only_entry_can_be_frozen_like_any_other():
    key = write({"amazon": site_entry()})
    vault_store.unlock(key, None)
    vault_store.freeze("amazon")
    assert vault_store.entry("amazon")["frozen"]


def test_the_gate_of_the_stored_entries_is_asked_through_the_one_matcher():
    key = write({"amazon": site_entry(), "work": password_entry()})
    vault_store.unlock(key, None)
    amazon = vault_site.hosts_of(vault_store.entry("amazon"))
    work = vault_site.hosts_of(vault_store.entry("work"))
    allowed = login_flow.origin_allowed
    assert allowed("https://www.amazon.ca/ap/signin", amazon)
    assert not allowed("https://www.amazon.ca/ap/signin", work)
    assert allowed("https://accounts.example.com/signin", work)
    assert not allowed("https://www.example.com/", work)


def test_an_audit_line_names_the_host_only_when_a_walk_found_the_form():
    vault_store.audit("amazon", "i1", "agent", "logged_in", host="www.amazon.ca")
    vault_store.audit("work", "i1", "agent", "logged_in")
    lines = [json.loads(x) for x in vault_store.AUDIT_PATH.read_text().splitlines()]
    assert lines[0]["host"] == "www.amazon.ca"
    assert "host" not in lines[1]  # a login URL's entry leaves the line as it was
    assert set(lines[1]) == {"time", "label", "instance", "caller", "outcome"}


# ------------------------------------------------------- T-23723: the migration


def header_of_file():
    return vault_crypto.read_file(vault_store.VAULT_PATH)


def stored():
    document = header_of_file()
    key = vault_crypto.derive_key(PASSPHRASE, document)
    return vault_crypto.open_sealed(key, document)["entries"]


def test_an_entry_with_no_hosts_is_read_as_the_site_and_www():
    """The owner's `amazon` entry, as 2.1.71 wrote it: it opens, and its gate is the
    one it always was, with nothing else in it."""
    key = write({"amazon": site_entry()})
    vault_store.unlock(key, None)
    entry = vault_store.entry("amazon")
    assert "hosts" not in entry
    assert vault_site.hosts_of(entry) == ["amazon.ca", "www.amazon.ca"]
    assert login_flow.origin_allowed(
        "https://www.amazon.ca/ap/signin", vault_site.hosts_of(entry)
    )
    assert not login_flow.origin_allowed(
        "https://evil.amazon.ca/", vault_site.hosts_of(entry)
    )


def test_upgrade_entries_writes_down_the_two_hosts_and_changes_nothing_else():
    entries = {
        "amazon": site_entry(),
        "recorded": site_entry(hosts=["accounts.amazon.ca"]),
        "newegg": password_entry(
            site="newegg.com",
            login_url="https://secure.newegg.com/x",
            hosts=["secure.newegg.com"],
        ),
        "via": provider_entry(),
    }
    before = json.dumps(entries, sort_keys=True)
    assert vault_store.upgrade_entries(entries) == 1
    assert entries["amazon"]["hosts"] == ["amazon.ca", "www.amazon.ca"]
    assert entries["recorded"]["hosts"] == ["accounts.amazon.ca"]  # a person's, kept
    assert entries["newegg"]["hosts"] == ["secure.newegg.com"]  # exact-host, untouched
    assert "hosts" not in entries["via"]
    assert json.dumps(entries, sort_keys=True) != before
    assert vault_store.upgrade_entries(entries) == 0  # idempotent


def test_a_site_that_cannot_bound_a_password_is_not_upgraded_into_a_gate():
    entries = {"bad": site_entry(site="co.uk")}
    assert vault_store.upgrade_entries(entries) == 0
    assert "hosts" not in entries["bad"]


def test_the_first_write_by_the_backend_upgrades_every_site_only_entry():
    key = write({"amazon": site_entry(), "work": password_entry()})
    vault_store.unlock(key, None)
    before = header_of_file()
    vault_store.add_entry("shop", site_entry(site="shop.example"))
    after = header_of_file()
    assert stored()["amazon"]["hosts"] == ["amazon.ca", "www.amazon.ca"]
    assert stored()["work"] == password_entry()  # an exact-host entry is as it was
    # there is no new format: the container version and KDF are what they were
    assert after["v"] == before["v"] == vault_crypto.VERSION


def test_a_newegg_style_entry_with_pinned_hosts_is_unchanged_by_the_migration():
    newegg = password_entry(
        site="newegg.com",
        login_url="https://secure.newegg.com/login/signin",
        hosts=["secure.newegg.com"],
    )
    key = write({"newegg": newegg, "amazon": site_entry()})
    vault_store.unlock(key, None)
    vault_store.add_entry("shop", site_entry(site="shop.example"))
    assert stored()["newegg"] == newegg
    assert vault_site.hosts_of(vault_store.entry("newegg")) == ["secure.newegg.com"]


@pytest.mark.parametrize("site", ["www.github.io", "www.co.uk"])
def test_a_www_in_front_of_a_public_suffix_is_refused_as_the_suffix_is(site):
    """T-23723 review: ``www.github.io`` is judged as ``github.io``; its gate would
    have admitted every ``*.github.io`` host."""
    with pytest.raises(ValueError, match="public suffix"):
        vault_store.validate({"w": site_entry(site=site)})
    with pytest.raises(ValueError, match="public suffix"):
        vault_store.validate({"w": site_entry(site=site, hosts=["a.github.io"])})
