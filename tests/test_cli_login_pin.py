"""``stealthy login pin LABEL`` and the walk's route (T-23723).

``pin`` is driven through ``cli.main`` with the scripted terminal of ``test_cli_login``;
the backend's walk is a stand-in here (a real one, in a real browser, is
``test_login_form``), and the route is the real one behind the real bearer middleware.
Synthetic credentials only; the vault is a file under a temporary directory.
"""

from __future__ import annotations

import pytest
from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from stealth_chrome_devtools_mcp import (
    cli_login,
    cli_login_fleet,
    cli_login_pin,
)
from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    login_pin,
    vault_crypto,
    vault_routes,
    vault_store,
)
from stealth_chrome_devtools_mcp.embedded import tool_runtime as rt
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from test_cli_login import Terminal, _no_backend, decrypted, init
from vault_helpers import PASSPHRASE, reset

USER = "someone@example.test"
PASSWORD = "Tr0ub4dor&3-marker"
DEFAULTS = ["amazon.ca", "www.amazon.ca"]
REAL_WALK = cli_login_pin.walk  # the ``Backend`` fixture replaces it on the module


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    reset()
    monkeypatch.setattr(cli_login, "_request", _no_backend)
    monkeypatch.setattr(cli_login_fleet, "refresh", lambda _key: None)
    yield
    reset()


@pytest.fixture
def term(monkeypatch, capsys):
    return Terminal(monkeypatch, capsys)


class Backend:
    """What ``pin`` finds: an unlocked backend (or none) and what its walk answers."""

    def __init__(self, monkeypatch) -> None:
        self.walks: list[str] = []
        self.walked: object = cli_login_pin.Walked(
            [*DEFAULTS, "accounts.amazon.ca"], "accounts.amazon.ca", []
        )
        self.there: dict[str, object] | None = {"port": 1}
        monkeypatch.setattr(cli_login_fleet, "unlocked_backend", lambda: self.there)
        monkeypatch.setattr(cli_login_pin, "walk", self.walk)

    def walk(self, _backend, site):
        self.walks.append(site)
        return self.walked


@pytest.fixture
def backend(monkeypatch):
    return Backend(monkeypatch)


def add_amazon(term, backend, *extra):
    """The login as the passphrase route writes it: no backend, so no walk."""
    init(term)
    there, backend.there = backend.there, None
    code = term.run(
        "add", "amazon.ca", "--user", USER, *extra,
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )  # fmt: skip
    backend.there = there
    assert code == 0, term.err


def pin(term, *argv):
    return term.run("pin", *argv, hidden=[PASSPHRASE])


# ------------------------------------------------------------------ the verb


def test_pin_records_the_hosts_the_walk_found_and_says_where_the_login_may_go(
    term, backend
):
    add_amazon(term, backend)
    assert pin(term, "amazon") == 0, term.err
    assert backend.walks == ["amazon.ca"]
    assert decrypted()["amazon"]["hosts"] == [*DEFAULTS, "accounts.amazon.ca"]
    assert (
        "sign-in hosts of amazon.ca: amazon.ca, www.amazon.ca, accounts.amazon.ca"
        in (term.out)
    )
    assert "pinned amazon" in term.out
    assert (
        "it may be typed on https://amazon.ca/, https://www.amazon.ca/, "
        "https://accounts.amazon.ca/ only"
    ) in term.out
    assert PASSWORD not in term.out + term.err and USER not in term.out + term.err


def test_pin_only_adds_it_never_drops_a_host_a_person_named(term, backend):
    add_amazon(term, backend)
    assert (
        term.run("edit", "amazon", "--host", "sso.amazon.ca", hidden=[PASSPHRASE]) == 0
    )
    backend.walked = cli_login_pin.Walked(DEFAULTS, "www.amazon.ca", [])
    assert pin(term, "amazon") == 0, term.err
    assert decrypted()["amazon"]["hosts"] == [*DEFAULTS, "sso.amazon.ca"]


def test_pin_asks_for_the_label_when_it_is_not_given(term, backend):
    add_amazon(term, backend)
    assert term.run("pin", hidden=[PASSPHRASE], typed=["amazon"]) == 0, term.err
    assert backend.walks == ["amazon.ca"]


def test_pin_with_no_unlocked_backend_changes_nothing_and_says_what_to_run(
    term, backend
):
    add_amazon(term, backend)
    backend.there = None
    before = vault_store.VAULT_PATH.read_bytes()
    assert pin(term, "amazon") == 1
    assert "no backend of this release holds the vault unlocked" in term.err
    assert "`stealthy login unlock`" in term.err
    assert backend.walks == []
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_pin_when_the_walk_finds_no_form_changes_nothing_and_names_the_way_by_hand(
    term, backend
):
    add_amazon(term, backend)
    backend.walked = "no sign-in form was found (the page had no sign-in link)"
    before = vault_store.VAULT_PATH.read_bytes()
    assert pin(term, "amazon") == 1
    assert "could not be looked at: no sign-in form was found" in term.out
    assert "nothing was changed" in term.err
    assert (
        "it may be typed on https://amazon.ca/, https://www.amazon.ca/ only" in term.err
    )
    assert (
        "`stealthy login edit amazon --host amazon.ca --host www.amazon.ca --host HOST`"
    ) in term.err
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_pin_refuses_a_login_that_has_a_sign_in_page_of_its_own(term, backend):
    add_amazon(term, backend, "--login-url", "https://accounts.amazon.ca/ap/signin")
    assert pin(term, "amazon") == 1
    assert "has a sign-in page of its own" in term.err
    assert backend.walks == []


def test_pin_refuses_a_login_that_does_not_exist(term, backend):
    init(term)
    assert pin(term, "nope") == 1
    assert "there is no login 'nope'" in term.err


def test_pin_needs_a_terminal(term, backend):
    add_amazon(term, backend)
    from test_cli_login import FakeStdin

    code = term.run("pin", "amazon", hidden=[PASSPHRASE], stdin=FakeStdin(tty=False))
    assert code == 2
    assert backend.walks == []


# --------------------------------------------------------------- what is shown


def test_show_warns_about_a_host_that_is_neither_the_site_nor_www_and_prints_notes():
    shown: list[str] = []
    walked = cli_login_pin.Walked(
        [*DEFAULTS, "login.amazon.ca"], "login.amazon.ca", ["the form posts elsewhere"]
    )
    cli_login_pin.show("amazon.ca", walked, shown.append)
    assert shown[0] == (
        "sign-in hosts of amazon.ca: amazon.ca, www.amazon.ca, login.amazon.ca "
        "(its form is on login.amazon.ca)"
    )
    assert "login.amazon.ca is not amazon.ca or www.amazon.ca" in shown[1]
    assert "a platform whose users own subdomains does not" in shown[1]
    assert "the form posts elsewhere" in shown[2]


def test_show_says_why_when_nothing_was_found():
    shown: list[str] = []
    cli_login_pin.show("amazon.ca", "no browser", shown.append)
    assert len(shown) == 1
    assert "the sign-in of amazon.ca could not be looked at: no browser" in shown[0]


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"found": True, "hosts": ["a.ca"], "form_host": "a.ca", "notes": ["n"]},
         cli_login_pin.Walked(["a.ca"], "a.ca", ["n"])),
        (200, {"found": False, "reason": "nothing"}, "nothing"),
        (200, {"found": False}, "no sign-in form was found"),
        (409, {"error": "the browser is not ours"}, "the browser is not ours"),
        (500, {}, "the backend answered HTTP 500"),
        (200, {"found": True, "hosts": "a.ca"}, cli_login_pin.Walked([], "", [])),
    ],
)  # fmt: skip
def test_the_answer_of_the_route_is_hosts_or_one_sentence(status, body, expected):
    assert cli_login_pin._answer(status, body) == expected


def test_the_advice_names_where_it_may_be_typed_and_both_commands():
    text = cli_login_pin.advice("amazon", "amazon.ca", DEFAULTS)
    assert text.startswith(
        "it may be typed on https://amazon.ca/, https://www.amazon.ca/ only"
    )
    assert "`stealthy login pin amazon`" in text
    # --host REPLACES what is recorded, so the command carries every current host
    assert (
        "`stealthy login edit amazon --host amazon.ca --host www.amazon.ca --host HOST`"
    ) in text


# ------------------------------------------------------------------ the route

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client():
    server = FastMCP("pin-route-test")
    vault_routes.install(server)
    app = server.http_app(
        path="/mcp/",
        middleware=[Middleware(backend_token.BearerTokenMiddleware, token=TOKEN)],
    )
    return TestClient(app)


@pytest.fixture
def discovered(monkeypatch):
    calls: list[tuple[object, str, str]] = []
    answer: dict[str, object] = {
        "found": True,
        "hosts": DEFAULTS,
        "form_host": "",
        "notes": [],
    }

    async def discover(manager, instance_id, site):
        calls.append((manager, instance_id, site))
        if isinstance(answer.get("raise"), Exception):
            raise answer["raise"]
        return {k: v for k, v in answer.items() if k != "raise"}

    monkeypatch.setattr(login_pin, "discover", discover)
    monkeypatch.setattr(rt, "browser_manager", "THE-MANAGER", raising=False)
    return calls, answer


def post(client, body, headers=AUTH):
    return client.post(vault_routes.DISCOVER_PATH, json=body, headers=headers)


def test_the_route_walks_the_browser_it_is_given_and_answers_what_was_found(
    client, discovered
):
    calls, _answer = discovered
    reply = post(client, {"instance_id": "inst-1", "site": "amazon.ca"})
    assert reply.status_code == 200
    assert reply.json() == {
        "found": True,
        "hosts": DEFAULTS,
        "form_host": "",
        "notes": [],
    }
    assert calls == [("THE-MANAGER", "inst-1", "amazon.ca")]


def test_the_route_needs_the_backends_bearer_token(client, discovered):
    calls, _answer = discovered
    assert (
        post(client, {"instance_id": "i", "site": "amazon.ca"}, headers={}).status_code
        == 401
    )
    assert calls == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"instance_id": "i"},
        {"site": "amazon.ca"},
        {"instance_id": "i", "site": "amazon.ca", "extra": 1},
        {"instance_id": 5, "site": "amazon.ca"},
        {"instance_id": "i", "site": ["amazon.ca"]},
        {"instance_id": "i", "site": "co.uk"},  # cannot bound a password
        {"instance_id": "i", "site": "www.github.io"},  # nor can www. in front of one
        {"instance_id": "i", "site": "www.co.uk"},
        {"instance_id": "i", "site": "amazon"},
        {"instance_id": "i", "site": ""},
        {"instance_id": "i", "site": "amazon.ca/x"},
        [],
        "amazon.ca",
    ],
)
def test_the_route_refuses_a_request_that_is_not_an_instance_and_a_site(
    client, discovered, body
):
    calls, _answer = discovered
    reply = post(client, body)
    assert reply.status_code == 400
    assert calls == []


def test_the_route_refuses_a_body_that_is_not_json_or_is_too_large(client, discovered):
    calls, _answer = discovered
    bad = client.post(vault_routes.DISCOVER_PATH, content=b"{", headers=AUTH)
    assert bad.status_code == 400
    big = post(client, {"instance_id": "i" * 5000, "site": "amazon.ca"})
    assert big.status_code == 400
    assert calls == []


def test_a_browser_that_may_not_be_used_is_a_409_with_its_reason(client, discovered):
    _calls, answer = discovered
    answer["raise"] = ToolError("the browser has a proxy override")
    reply = post(client, {"instance_id": "inst-1", "site": "amazon.ca"})
    assert reply.status_code == 409
    assert reply.json() == {"error": "the browser has a proxy override"}


def test_the_route_needs_no_key_and_reads_nothing_from_the_vault(client, discovered):
    assert vault_store.status()["unlocked"] is False
    reply = post(client, {"instance_id": "inst-1", "site": "amazon.ca"})
    assert reply.status_code == 200
    assert not vault_store.VAULT_PATH.exists()


# ------------------------------------------------------- T-23723 review


def test_the_cli_keeps_only_hosts_an_entry_can_store_whatever_the_backend_says(
    monkeypatch,
):
    """The backend judges the hosts it records, and the CLI asks again before it shows
    them or asks for a secret: a name an entry cannot hold (``_``), another site's host
    or a made-up shape is dropped, said once, and never shown as a host."""

    async def answer(_backend, _site):
        return cli_login_pin.Walked(
            [
                *DEFAULTS,
                "my_sso.amazon.ca",
                "evil.example",
                "a.b.amazon.ca",
                "A.amazon.ca",
            ],
            "a.b.amazon.ca",
            ["kept note"],
        )

    monkeypatch.setattr(cli_login_pin, "_walk", answer)
    walked = REAL_WALK({"port": 1}, "amazon.ca")
    assert walked.hosts == [*DEFAULTS, "a.b.amazon.ca"]
    assert walked.notes == [
        "kept note",
        "3 host name(s) cannot be recorded for amazon.ca; not recorded",
    ]
    assert "my_sso" not in "".join(walked.notes)  # a page's words are not echoed


def test_a_walk_with_nothing_to_drop_adds_no_note(monkeypatch):
    async def answer(_backend, _site):
        return cli_login_pin.Walked([*DEFAULTS, "accounts.amazon.ca"], "", [])

    monkeypatch.setattr(cli_login_pin, "_walk", answer)
    assert REAL_WALK({"port": 1}, "amazon.ca").notes == []


def test_pin_of_a_login_with_a_sign_in_page_names_the_edit_command_with_every_host(
    term, backend
):
    add_amazon(term, backend, "--login-url", "https://accounts.amazon.ca/signin")
    assert pin(term, "amazon") == 1
    assert (
        "`stealthy login edit amazon --host accounts.amazon.ca --host HOST` changes them"
        in term.err
    )
    assert backend.walks == []


def test_a_walk_that_found_no_form_says_the_browser_may_already_be_signed_in(capsys):
    """The walk's browser is a copy of the signed-in profile, so for a site the person
    is signed in to there may be no form; what is printed says so, with the reason."""
    reason = login_pin._unfound(
        "amazon.ca", "no sign-in form, link or button was found"
    )
    cli_login_pin.show("amazon.ca", reason["reason"])
    printed = capsys.readouterr().out
    assert printed.strip() == (
        "the sign-in of amazon.ca could not be looked at: no sign-in form was found "
        "(no sign-in form, link or button was found); this can be because the browser "
        "used to look is already signed in to amazon.ca, which then shows no sign-in "
        "form"
    )
