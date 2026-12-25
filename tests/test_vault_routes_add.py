"""``POST /_stealth/vault/add``: a NEW password login, written by the backend that
holds the unlocked vault (T-22231).

The route is ADD-ONLY and returns no secret and no entry content. Every way it could
be asked for more (an overwrite, an edit, a provider, a frozen flag, a key, a locked
or tainted backend, a flood) is pinned to be refused here, against the real route
behind the backend's real bearer-token middleware.
"""

from __future__ import annotations

import json
import logging
import time

import pytest
from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    secret_registry,
    vault_crypto,
    vault_mode,
    vault_routes,
    vault_store,
)
from vault_helpers import PASSPHRASE, make_vault, password_entry, reset

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PASSWORD = "Sh0p-Pa55w0rd-marker"
USERNAME = "shopper@example.com"


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    reset()
    yield
    reset()


@pytest.fixture
def client():
    server = FastMCP("vault-add-test")
    vault_routes.install(server)
    app = server.http_app(
        path="/mcp/",
        middleware=[Middleware(backend_token.BearerTokenMiddleware, token=TOKEN)],
    )
    return TestClient(app)


def unlocked(entries=None):
    """A vault with a login in it, unlocked in this process; the held key."""
    key = make_vault({"work": password_entry()} if entries is None else entries)
    vault_store.unlock(key, None)
    return key


def good(**overrides):
    entry = {
        "kind": "password",
        "site": "shop.example",
        "username": USERNAME,
        "password": PASSWORD,
        "show_username": False,
    }
    entry.update(overrides)
    return entry


_GOOD = object()


def add(client, label="shop", entry=_GOOD, headers=AUTH, body=None):
    payload = {"label": label, "entry": good() if entry is _GOOD else entry}
    return client.post(
        vault_routes.ADD_PATH, json=payload if body is None else body, headers=headers
    )


def entries_on_disk():
    document = vault_crypto.read_file(vault_store.VAULT_PATH)
    key = vault_crypto.derive_key(PASSPHRASE, document)
    return vault_crypto.open_sealed(key, document)["entries"]


# ------------------------------------------------------------ what it does


def test_the_route_needs_the_backend_token(client):
    unlocked()
    before = vault_store.VAULT_PATH.read_bytes()
    assert add(client, headers={}).status_code == 401
    assert (
        add(client, headers={"Authorization": "Bearer " + "x" * 43}).status_code == 401
    )
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_an_added_login_opens_with_the_passphrase_and_the_others_are_kept(client):
    unlocked()
    reply = add(client)
    assert reply.status_code == 200
    assert reply.json() == {
        "added": True,
        "entries": 2,
        "hosts": ["shop.example", "www.shop.example"],
        "login_url_host": None,
    }
    on_disk = entries_on_disk()  # derived from the PASSPHRASE, not the held key
    assert set(on_disk) == {"work", "shop"}
    assert on_disk["work"]["password"] == password_entry()["password"]
    # a login that names only its site is stored with the two hosts it always meant
    assert on_disk["shop"] == {
        **good(),
        "hosts": ["shop.example", "www.shop.example"],
        "frozen": None,
    }
    assert [row["label"] for row in vault_store.public_entries()] == ["shop", "work"]


def test_a_second_login_is_added_to_the_first(client):
    unlocked()
    assert add(client, "one").status_code == 200
    assert add(client, "two", good(site="two.example")).json()["entries"] == 3
    assert set(entries_on_disk()) == {"work", "one", "two"}


def test_a_login_with_a_sign_in_page_and_hosts_is_added_as_the_cli_builds_it(client):
    unlocked()
    entry = good(
        login_url="https://accounts.shop.example/signin",
        hosts=["accounts.shop.example"],
        show_username=True,
    )
    assert add(client, entry=entry).status_code == 200
    assert entries_on_disk()["shop"] == {**entry, "frozen": None}


def test_a_site_only_login_with_the_hosts_of_its_site_is_added_as_the_cli_builds_it(
    client,
):
    unlocked()
    entry = good(hosts=["shop.example", "www.shop.example", "accounts.shop.example"])
    assert add(client, entry=entry).status_code == 200
    assert entries_on_disk()["shop"] == {**entry, "frozen": None}


def test_the_reply_and_the_logs_hold_no_secret(client, caplog):
    unlocked()
    with caplog.at_level(logging.DEBUG):
        replies = [
            add(client),  # added
            add(client),  # taken
            add(client, "x", good(frozen="2020")),  # refused
            add(client, "y", good(site="co.uk")),  # invalid
        ]
    seen = "".join(r.text for r in replies) + caplog.text
    for secret in (PASSWORD, USERNAME):
        assert secret not in seen
    assert "shop" not in "".join(
        r.text for r in replies[1:]
    )  # no echo of what was sent


def test_the_new_password_is_registered_for_masking_at_once(client):
    unlocked()
    assert add(client).status_code == 200
    assert PASSWORD not in secret_registry.redact(f"x {PASSWORD} y")


def test_the_add_is_audited_as_made_through_the_unlocked_backend(client):
    unlocked()
    assert add(client).status_code == 200
    (line,) = vault_store.AUDIT_PATH.read_text(encoding="utf-8").splitlines()
    record = json.loads(line)
    assert record["label"] == "shop"
    assert record["outcome"] == "added"
    assert "unlocked backend" in record["caller"]
    assert PASSWORD not in line and USERNAME not in line


def test_a_refused_add_is_not_audited(client):
    unlocked()
    assert add(client, "work").status_code == 409
    assert not vault_store.AUDIT_PATH.exists()


# ------------------------------------------------------------ what it will not do


def test_a_label_already_in_the_vault_is_refused_and_nothing_changes(client):
    unlocked()
    before = vault_store.VAULT_PATH.read_bytes()
    reply = add(client, "work", good(site="elsewhere.example"))
    assert reply.status_code == 409
    assert reply.json()["reason"] == "exists"
    assert vault_store.VAULT_PATH.read_bytes() == before
    assert entries_on_disk()["work"] == password_entry()


@pytest.mark.parametrize(
    "change",
    [
        {"password": "a-new-password"},  # a new password for a login that is there
        {"site": "evil.example"},  # move where it is typed
        {"login_url": "https://evil.example/", "hosts": ["evil.example"]},
        {"username": "someone-else"},
        {"show_username": True},
    ],
)
def test_it_cannot_edit_an_existing_login(client, change):
    unlocked()
    before = vault_store.VAULT_PATH.read_bytes()
    reply = add(client, "work", password_entry(**change))
    assert reply.status_code in (400, 409)
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_it_cannot_remove_or_unfreeze_a_login(client):
    frozen = password_entry(frozen="2026-01-01T00:00:00+00:00")
    unlocked({"work": frozen})
    before = vault_store.VAULT_PATH.read_bytes()
    for body in (
        {"label": "work", "entry": None},
        {"label": "work", "entry": good(frozen=None)},
        {"label": "work", "remove": True},
        {"label": "work", "entry": password_entry(frozen=None)},
    ):
        assert add(client, body=body).status_code in (400, 409)
    assert vault_store.VAULT_PATH.read_bytes() == before
    assert entries_on_disk()["work"]["frozen"] == frozen["frozen"]


@pytest.mark.parametrize(
    "entry",
    [
        good(kind="provider"),
        {"kind": "provider", "site": "shop.example", "via": "work"},
        good(frozen=None),  # even a null: the CLI never sends one, so it is a probe
        good(allow_consent=True),
        good(via="work"),
        good(extra="x"),
        good(site=""),
        good(username=""),
        good(password=""),
        good(password=5),
        good(show_username="yes"),
        good(login_url="http://shop.example/", hosts=["shop.example"]),
        good(login_url="https://shop.example/", hosts=["other.example"]),
        good(site="co.uk"),
        good(hosts=["evil.example"]),  # a recorded host of another site
        good(hosts=["shop.example", "shop.example.evil.com"]),
        good(hosts=["Shop.example"]),  # not a bare lowercase host
        good(hosts=[]),
        [],
        "entry",
        None,
    ],
)
def test_only_a_plain_password_login_with_the_known_fields_is_accepted(client, entry):
    unlocked()
    before = vault_store.VAULT_PATH.read_bytes()
    reply = add(client, "shop", entry)
    assert reply.status_code == 400
    assert vault_store.VAULT_PATH.read_bytes() == before
    assert PASSWORD not in reply.text


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"label": "shop"},
        {"entry": good()},
        {"label": 5, "entry": good()},
        {"label": "Bad Label", "entry": good()},
        {"label": "-x", "entry": good()},
        {"label": "shop", "entry": good(), "key": "AAAA"},
        {"label": "shop", "entry": good(), "frozen": None},
        [],
    ],
)
def test_a_malformed_request_is_400_and_changes_nothing(client, body):
    unlocked()
    before = vault_store.VAULT_PATH.read_bytes()
    assert add(client, body=body).status_code == 400
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_a_body_that_is_not_json_or_is_too_large_is_400(client):
    unlocked()
    reply = client.post(vault_routes.ADD_PATH, content=b"not json", headers=AUTH)
    assert reply.status_code == 400
    assert add(client, entry=good(password="p" * 5000)).status_code == 400
    assert set(entries_on_disk()) == {"work"}


def test_a_locked_vault_takes_nothing_and_is_never_opened_by_the_route(client):
    make_vault({"work": password_entry()})  # on disk, not unlocked
    before = vault_store.VAULT_PATH.read_bytes()
    reply = add(client)
    assert reply.status_code == 409
    assert reply.json()["reason"] == "locked"
    assert vault_store.VAULT_PATH.read_bytes() == before
    assert not vault_store.AUDIT_PATH.exists()


def test_the_route_takes_no_key_and_does_not_unlock(client):
    key = make_vault({"work": password_entry()})
    import base64

    body = {"label": "shop", "entry": good(), "key": base64.b64encode(key).decode()}
    assert add(client, body=body).status_code == 400
    assert vault_store.status()["unlocked"] is False


def test_an_expired_unlock_takes_nothing(client):
    key = make_vault({"work": password_entry()})
    vault_store.unlock(key, 60)
    vault_store._deadline = time.monotonic() - 1  # the time is up
    before = vault_store.VAULT_PATH.read_bytes()
    reply = add(client)
    assert reply.status_code == 409
    assert reply.json()["reason"] == "locked"
    assert vault_store.VAULT_PATH.read_bytes() == before
    assert vault_store.status()["unlocked"] is False


def test_a_backend_that_ran_caller_python_takes_nothing(client, monkeypatch):
    unlocked()
    monkeypatch.setattr(vault_mode, "ran", lambda: "create_dynamic_hook")
    before = vault_store.VAULT_PATH.read_bytes()
    reply = add(client)
    assert reply.status_code == 409
    assert reply.json()["reason"] == "tainted"
    assert "create_dynamic_hook" in reply.json()["error"]
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_a_vault_that_no_longer_opens_with_the_held_key_is_locked_not_overwritten(
    client,
):
    unlocked()
    make_vault({"work": password_entry()}, passphrase="another passphrase")
    before = vault_store.VAULT_PATH.read_bytes()
    reply = add(client)
    assert reply.status_code == 409
    assert reply.json()["reason"] == "locked"
    assert vault_store.VAULT_PATH.read_bytes() == before
    assert vault_store.status()["unlocked"] is False


def test_the_vault_cannot_be_filled_through_it(client, monkeypatch):
    monkeypatch.setattr(vault_store, "MAX_ENTRIES", 3)
    unlocked()
    assert add(client, "one").status_code == 200
    assert add(client, "two").status_code == 200  # three: full
    reply = add(client, "three")
    assert reply.status_code == 409
    assert reply.json()["reason"] == "full"
    assert set(entries_on_disk()) == {"work", "one", "two"}


def test_a_write_that_loses_a_race_is_tried_again_on_the_new_file(client, monkeypatch):
    unlocked()
    real = vault_crypto.write_file
    calls = []

    def lose_once(path, document, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise vault_crypto.VaultChanged("a freeze landed")
        return real(path, document, **kwargs)

    monkeypatch.setattr(vault_crypto, "write_file", lose_once)
    assert add(client).status_code == 200
    assert len(calls) == 2
    assert set(entries_on_disk()) == {"work", "shop"}


def test_a_file_that_keeps_changing_is_refused_not_overwritten(client, monkeypatch):
    unlocked()
    before = vault_store.VAULT_PATH.read_bytes()

    def always_lose(*_a, **_k):
        raise vault_crypto.VaultChanged("again")

    monkeypatch.setattr(vault_crypto, "write_file", always_lose)
    reply = add(client)
    assert reply.status_code == 409
    assert reply.json()["reason"] == "changed"
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_a_backend_that_writes_through_the_one_path_keeps_freeze_working(client):
    """``freeze`` and ``add_entry`` share one rewrite loop: after an add a freeze still
    lands on the file the add wrote."""
    unlocked()
    assert add(client).status_code == 200
    vault_store.freeze("shop")
    assert entries_on_disk()["shop"]["frozen"]
    assert entries_on_disk()["work"]["frozen"] is None


# ------------------------------------------------ what a refused add leaves behind


def test_a_refused_add_registers_nothing_for_redaction_and_a_kept_one_does(client):
    """L5: the password used to be registered BEFORE any check, so a refused request
    (any caller with the token) could make this backend mask text of its choosing."""
    unlocked()
    probe = "Zq-unregistered-pw-4711-marker"
    assert add(client, "work", good(password=probe)).status_code == 409  # label taken
    assert secret_registry.redact(f"x {probe} x") == f"x {probe} x"
    assert add(client, "shop", good(password=probe)).status_code == 200
    assert probe not in secret_registry.redact(f"x {probe} x")


@pytest.mark.parametrize(
    ("site", "login_url", "accepted"),
    [
        ("shop.example", "https://accounts.shop.example/signin", True),  # a parent
        ("accounts.shop.example", "https://accounts.shop.example/signin", True),
        ("www.shop.example", "https://shop.example/signin", True),  # www is the same
        ("amazon.ca", "https://accounts.shop.example/signin", False),  # another site
        ("other.example", "https://shop.example/signin", False),
        ("shop.example", "https://evilshop.example/signin", False),  # not a parent
        ("example", "https://shop.example/signin", False),  # a public suffix
    ],
)
def test_the_site_must_match_the_sign_in_pages_host_or_a_parent_of_it(
    client, site, login_url, accepted
):
    """L6: a display ``site`` that names another place made `login list` and the
    audit say one thing while the password went to another."""
    unlocked()
    hostname = login_url.split("/")[2]
    entry = good(site=site, login_url=login_url, hosts=[hostname])
    assert (add(client, entry=entry).status_code == 200) is accepted
    assert ("shop" in entries_on_disk()) is accepted


def test_the_added_audit_line_records_the_site_and_the_hosts(client):
    unlocked()
    entry = good(
        login_url="https://accounts.shop.example/signin",
        hosts=["accounts.shop.example", "shop.example"],
    )
    assert add(client, entry=entry).status_code == 200
    line = json.loads(vault_store.AUDIT_PATH.read_text().splitlines()[-1])
    assert line["outcome"] == "added"
    assert line["detail"] == (
        "site shop.example; hosts accounts.shop.example, shop.example"
    )
    assert PASSWORD not in json.dumps(line)
    assert add(client, "bare", good(site="bare.example")).status_code == 200
    line = json.loads(vault_store.AUDIT_PATH.read_text().splitlines()[-1])
    assert line["detail"] == "site bare.example; hosts bare.example, www.bare.example"


def test_a_home_url_on_the_logins_site_is_kept_and_a_foreign_one_is_refused(client):
    unlocked()
    ours = "https://portal.shop.example/account"
    assert add(client, "shop", good(home_url=ours)).status_code == 200
    assert entries_on_disk()["shop"]["home_url"] == ours
    before = vault_store.VAULT_PATH.read_bytes()
    reply = add(client, "other", good(home_url="https://evil.example/"))
    assert reply.status_code == 400  # the route names no field: it echoes nothing
    assert vault_store.VAULT_PATH.read_bytes() == before


@pytest.mark.parametrize(
    "entry",
    [
        good(site="www.github.io", hosts=["attacker.github.io"]),
        good(site="www.github.io"),
        good(site="www.co.uk"),
    ],
)
def test_a_site_that_is_a_public_suffix_behind_www_is_refused_by_the_add_route(
    client, entry
):
    unlocked()
    before = vault_store.VAULT_PATH.read_bytes()
    assert add(client, "shop", entry).status_code == 400
    assert vault_store.VAULT_PATH.read_bytes() == before
