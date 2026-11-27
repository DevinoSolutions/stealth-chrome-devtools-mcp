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


def test_hosts_without_a_login_url_are_refused():
    with pytest.raises(ValueError, match="hosts apply only"):
        vault_store.validate({"amazon": site_entry(hosts=["www.amazon.ca"])})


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
    assert not isinstance(vault_site.hosts_of(entry), vault_site.SiteHosts)
    rows = {row["label"]: row for row in vault_store.public_entries()}
    assert rows["work"] == {
        "label": "work",
        "kind": "password",
        "site": "example.com",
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
        {"label": "amazon", "kind": "password", "site": "amazon.ca", "frozen": None}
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
