"""``stealthy vault add`` without the passphrase while a backend holds the vault
unlocked (T-22231).

The backend is the real one: the real vault routes behind the real bearer-token
middleware, in this process (so ``vault_store`` is the backend's own memory). The CLI's
census and its request to one backend are pointed at it, and each test says which
requests the CLI made.
"""

from __future__ import annotations

import time

import pytest
from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from stealth_chrome_devtools_mcp import cli_login, cli_login_fleet, cli_login_pin
from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    vault_crypto,
    vault_mode,
    vault_routes,
    vault_store,
)
from test_cli_login import FakeStdin, Terminal, decrypted
from vault_helpers import (
    PASSPHRASE,
    make_vault,
    password_entry,
    provider_entry,
    reset,
)

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PASSWORD = "Sh0p-Pa55w0rd-marker"
USER = "shopper@example.com"
NOTE = "vault is unlocked, no passphrase needed"
#: The lines `add` prints for "how do you sign in" (the question and its 4 choices).
HOW_LINES = 5
NO_BROWSER = "no browser opens in this test"
LOOKING = "looking at how shop.example signs in (a browser opens; nothing is typed)"
REAL_WALK = cli_login_pin.walk  # the ``Fleet`` fixture replaces it on the module


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    reset()

    def no_backend(*_a, **_k):
        raise cli_login._NoBackendError("no backend")

    monkeypatch.setattr(cli_login, "_request", no_backend)
    yield
    reset()


@pytest.fixture
def term(monkeypatch, capsys):
    return Terminal(monkeypatch, capsys)


class Fleet:
    """The backends the CLI's census finds, all answered by one real app."""

    def __init__(self, monkeypatch, versions) -> None:
        server = FastMCP("cli-unlocked-test")
        vault_routes.install(server)
        app = server.http_app(
            path="/mcp/",
            middleware=[Middleware(backend_token.BearerTokenMiddleware, token=TOKEN)],
        )
        self.client = TestClient(app)
        self.sent: list[tuple[int, str, str]] = []
        self.entries = [
            {"port": port, "version": version, "pid": port}
            for port, version in versions.items()
        ]
        self.status: dict[int, dict] = {}  # port -> a scripted status answer
        self.add_reply: tuple[int, dict] | None = None  # scripted answer to an add
        self.before_add = None  # called just before an add is sent
        self.lost_reply = None  # "wrote": the add lands, the answer is lost
        self.walked: object = NO_BROWSER  # what the walk to the sign-in form finds
        self.walks: list[str] = []  # the sites it was asked to walk to
        monkeypatch.setattr(cli_login_pin, "walk", self.walk)
        monkeypatch.setattr(
            cli_login, "_census", lambda: ([dict(e) for e in self.entries], [])
        )
        monkeypatch.setattr(cli_login, "_ask_one", self.ask_one)

    def ask_one(self, entry, path, method="GET", body=None):
        self.sent.append((entry["port"], method, path))
        if path == vault_routes.STATUS_PATH and entry["port"] in self.status:
            return cli_login._Answer(
                entry["port"], entry, _Reply(200, self.status[entry["port"]])
            )
        if path == vault_routes.ADD_PATH:
            if self.before_add:
                self.before_add()
            if self.add_reply:
                return cli_login._Answer(entry["port"], entry, _Reply(*self.add_reply))
            if self.lost_reply:  # a timeout: the backend may or may not have written
                if self.lost_reply == "wrote":
                    self.client.request(method, path, json=body, headers=AUTH)
                return (
                    f"the backend on port {entry['port']} did not answer (ReadTimeout)"
                )
        reply = self.client.request(method, path, json=body, headers=AUTH)
        return cli_login._Answer(entry["port"], entry, reply)

    def walk(self, _backend, site):
        self.walks.append(site)
        return self.walked

    def adds(self) -> list[int]:
        """The ports an add was sent to."""
        return [
            p
            for p, m, path in self.sent
            if m == "POST" and path == vault_routes.ADD_PATH
        ]


class _Reply:
    def __init__(self, status_code, payload) -> None:
        self.status_code, self._payload = status_code, payload

    def json(self):
        return self._payload


def own() -> str:
    return cli_login_fleet.own_release()


@pytest.fixture
def fleet(monkeypatch):
    return Fleet(monkeypatch, {1: own()})


def unlocked_vault(entries=None, ttl=None):
    key = make_vault({"work": password_entry()} if entries is None else entries)
    vault_store.unlock(key, ttl)
    return key


def add(term, *argv, hidden=(PASSWORD, PASSWORD), **kwargs):
    return term.run(
        "add", "shop.example", "--user", USER, *argv, hidden=list(hidden), **kwargs
    )


def requests_before_the_passphrase(monkeypatch, fleet) -> list[int]:
    """How many requests the CLI had made when it came to open the vault with the
    passphrase (the re-key after the write comes later and reaches every build)."""
    seen: list[int] = []
    real = cli_login._open

    def spy():
        seen.append(len(fleet.sent))
        return real()

    monkeypatch.setattr(cli_login, "_open", spy)
    return seen


def asked_passphrase(term) -> bool:
    return any("passphrase" in p for p in term.prompts)


# ------------------------------------------------------------ the path taken


def test_an_unlocked_backend_of_this_build_takes_the_add_without_the_passphrase(
    term, fleet
):
    unlocked_vault()
    assert add(term) == 0, term.err
    assert not asked_passphrase(term)
    assert term.out.startswith(f"{NOTE}\n{LOOKING}\n")
    assert "added shop (shop.example)\n" in term.out
    assert fleet.adds() == [1]
    stored = decrypted()  # opened with the PASSPHRASE: the file is an ordinary vault
    assert stored["shop"]["password"] == PASSWORD
    assert stored["shop"]["username"] == USER
    assert stored["work"] == password_entry()


def test_the_note_comes_before_the_questions_so_the_person_knows_none_is_a_passphrase(
    term, fleet
):
    unlocked_vault()
    assert (
        term.run("add", "shop.example", hidden=[PASSWORD, PASSWORD], typed=["", USER])
        == 0
    )
    # how it signs in, then username, password, confirm
    assert term.order == ["visible", "visible", "hidden", "hidden"]
    assert term.out.splitlines()[HOW_LINES] == NOTE  # right after that question


def test_the_cli_never_prints_the_password_or_the_username(term, fleet):
    unlocked_vault()
    assert add(term) == 0
    assert PASSWORD not in term.out + term.err
    assert USER not in term.out + term.err


def test_the_add_is_audited_as_through_the_unlocked_backend(term, fleet):
    unlocked_vault()
    assert add(term) == 0
    audit = vault_store.AUDIT_PATH.read_text(encoding="utf-8")
    assert '"label":"shop"' in audit and "unlocked backend" in audit
    assert PASSWORD not in audit and USER not in audit


def test_a_sign_in_page_is_stored_as_the_passphrase_path_stores_it(term, fleet):
    unlocked_vault()
    url = "https://accounts.shop.example/signin"
    assert (
        add(
            term,
            "--login-url",
            url,
            "--host",
            "accounts.shop.example",
            "--host",
            "sso.shop.example",
        )
        == 0
    )
    stored = decrypted()["shop"]
    assert stored["login_url"] == url
    assert stored["hosts"] == ["accounts.shop.example", "sso.shop.example"]
    assert fleet.adds() == [1]


def test_ask_passphrase_forces_the_old_path(term, fleet):
    unlocked_vault()
    code = add(term, "--ask-passphrase", hidden=[PASSPHRASE, PASSWORD, PASSWORD])
    assert code == 0, term.err
    assert term.prompts[0] == "vault passphrase: "
    assert fleet.adds() == []
    assert NOTE not in term.out
    assert decrypted()["shop"]["password"] == PASSWORD


def test_a_login_through_another_login_always_asks_the_passphrase(term, fleet):
    unlocked_vault()
    code = term.run("add", "market.example", "--via", "work", hidden=[PASSPHRASE])
    assert code == 0, term.err
    assert term.prompts == ["vault passphrase: "]
    assert fleet.adds() == []
    assert decrypted()["market"]["via"] == "work"


def test_a_refusal_that_needs_no_secret_comes_before_any_request(term, fleet):
    unlocked_vault()
    code = term.run("add", "shop.example", "--host", "x.example", hidden=[])
    assert code == 2
    assert fleet.sent == []


# ------------------------------------------------------------ when it is not used


def test_a_locked_backend_means_the_passphrase_prompt(term, fleet):
    make_vault({"work": password_entry()})  # on disk; no backend holds the key
    assert add(term, hidden=[PASSPHRASE, PASSWORD, PASSWORD]) == 0, term.err
    assert term.prompts[0] == "vault passphrase: "
    assert fleet.adds() == []
    assert NOTE not in term.out
    assert decrypted()["shop"]["password"] == PASSWORD


def test_an_expired_unlock_means_the_passphrase_prompt(term, fleet):
    unlocked_vault(ttl=60)
    vault_store._deadline = time.monotonic() - 1
    assert add(term, hidden=[PASSPHRASE, PASSWORD, PASSWORD]) == 0, term.err
    assert term.prompts[0] == "vault passphrase: "
    assert fleet.adds() == []


def test_a_backend_of_another_build_is_not_asked_at_all(term, monkeypatch):
    other = Fleet(monkeypatch, {1: "0.0.1", 2: "99.0.0"})
    before = requests_before_the_passphrase(monkeypatch, other)
    unlocked_vault()  # this process IS unlocked, but the CLI must not use that backend
    assert add(term, hidden=[PASSPHRASE, PASSWORD, PASSWORD]) == 0, term.err
    assert term.prompts[0] == "vault passphrase: "
    assert other.adds() == []
    assert before == [0]  # not so much as a status request first


def test_only_a_backend_that_is_unlocked_is_used_among_several(term, monkeypatch):
    several = Fleet(monkeypatch, {1: own(), 2: own(), 3: "0.0.1"})
    several.status[1] = {"exists": True, "unlocked": False, "expires_in": None}
    unlocked_vault()
    assert add(term) == 0, term.err
    assert several.adds() == [2]
    assert not any(port == 3 for port, _m, _p in several.sent)


def test_a_backend_that_disagrees_about_the_vault_existing_is_not_used(term, fleet):
    unlocked_vault()
    fleet.status[1] = {"exists": False, "unlocked": True, "expires_in": None}
    assert add(term, hidden=[PASSPHRASE, PASSWORD, PASSWORD]) == 0, term.err
    assert fleet.adds() == []


def test_without_a_terminal_the_route_is_used_and_no_passphrase_is_asked(term, fleet):
    """The passphrase is a person's, typed once at `unlock`; what an agent with no
    terminal needs is the password on stdin, and nothing is asked of it."""
    unlocked_vault()
    code = term.run(
        "add", "shop.example", "--user", USER, "--password-stdin",
        stdin=FakeStdin(PASSWORD + "\n", tty=False),
    )  # fmt: skip
    assert code == 0, term.err
    assert term.prompts == [] and term.asked == []
    assert fleet.adds() == [1]
    assert decrypted()["shop"]["password"] == PASSWORD
    assert PASSWORD not in term.out + term.err


def test_no_backend_at_all_is_the_old_path(term, monkeypatch):
    Fleet(monkeypatch, {})
    make_vault({"work": password_entry()})
    assert add(term, hidden=[PASSPHRASE, PASSWORD, PASSWORD]) == 0, term.err
    assert NOTE not in term.out


# ------------------------------------------------------------ what the backend answers


def test_a_label_that_is_taken_is_refused_and_the_file_is_not_touched(term, fleet):
    unlocked_vault({"shop": password_entry(site="shop.example")})
    before = vault_store.VAULT_PATH.read_bytes()
    code = add(term, "--label", "shop")
    assert code == 1
    assert "error: 'shop' already exists" in term.err
    assert "edit" in term.err
    assert vault_store.VAULT_PATH.read_bytes() == before
    assert fleet.adds() == [1]


def test_a_label_made_from_the_site_that_is_taken_is_asked_for_again_once(term, fleet):
    unlocked_vault({"shop": password_entry(site="shop.example")})
    code = term.run(
        "add", "shop.example", "--user", USER,
        hidden=[PASSWORD, PASSWORD], typed=["shop-two"],
    )  # fmt: skip
    assert code == 0, term.err
    assert "a login named 'shop' already exists" in term.out
    assert "added shop-two (shop.example)\n" in term.out
    assert fleet.adds() == [1, 1]
    assert fleet.walks == ["shop.example"]  # asked once: the retry does not walk again
    assert len(term.prompts) == 2  # the password was typed once, not again
    assert decrypted()["shop-two"]["password"] == PASSWORD
    assert decrypted()["shop"]["password"] == password_entry()["password"]


def test_a_second_collision_is_the_plain_refusal(term, fleet):
    unlocked_vault({"shop": password_entry(), "taken": password_entry()})
    code = term.run(
        "add", "shop.example", "--user", USER,
        hidden=[PASSWORD, PASSWORD], typed=["taken"],
    )  # fmt: skip
    assert code == 1
    assert "'taken' already exists" in term.err
    assert set(decrypted()) == {"shop", "taken"}


def test_a_label_derived_from_the_site_that_is_taken_without_a_terminal_is_refused(
    term, fleet
):
    unlocked_vault({"shop": password_entry()})
    code = term.run(
        "add", "shop.example", "--user", USER, "--password-stdin",
        hidden=[PASSPHRASE], stdin=FakeStdin(PASSWORD + "\n", tty=False),
    )  # fmt: skip
    assert code == 1  # the old path, which refuses it: a route is never used here
    assert "already exists" in term.err


def test_a_backend_holding_another_vault_file_is_not_the_way_in(term, fleet):
    """L10: a CLI and a backend with different home directories use different vault
    files, and a login added through the backend would land in the wrong one."""
    unlocked_vault()
    fleet.status[1] = {
        "exists": True,
        "unlocked": True,
        "expires_in": None,
        "vault": "feedfacefeedface",
    }
    code = add(term, hidden=[PASSPHRASE, PASSWORD, PASSWORD])  # the old order
    assert code == 0, term.err
    assert fleet.adds() == []  # nothing was sent to it
    assert asked_passphrase(term)
    assert decrypted()["shop"]["password"] == PASSWORD


def test_an_add_whose_answer_was_lost_after_the_write_is_reported_as_added(term, fleet):
    """L10: a 5 s timeout after the backend wrote was DECLINED, and the passphrase
    path then ran into the login it had just been given."""
    unlocked_vault()
    fleet.lost_reply = "wrote"
    code = add(term)
    assert code == 0, term.err
    assert not asked_passphrase(term)
    assert "asking for the passphrase" not in term.out
    assert decrypted()["shop"]["password"] == PASSWORD
    assert fleet.adds() == [1]


def test_an_add_that_never_landed_is_still_the_passphrase_prompt(term, fleet):
    unlocked_vault()
    fleet.lost_reply = "lost"
    code = add(term, hidden=[PASSWORD, PASSWORD, PASSPHRASE])
    assert code == 0, term.err
    assert "did not answer" in term.out and "asking for the passphrase" in term.out
    assert decrypted()["shop"]["password"] == PASSWORD


def test_an_unlock_that_ends_between_the_status_and_the_add_falls_back_to_the_prompt(
    term, fleet
):
    unlocked_vault()
    fleet.before_add = vault_store.lock  # the time ran out just now
    code = add(term, hidden=[PASSWORD, PASSWORD, PASSPHRASE])
    assert code == 0, term.err
    assert "unlock ended" in term.out
    assert term.prompts[-1] == "vault passphrase: "  # asked after what was typed
    assert decrypted()["shop"]["password"] == PASSWORD
    assert fleet.adds() == [1]


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        (
            (
                409,
                {
                    "error": "this backend has run create_dynamic_hook",
                    "reason": "tainted",
                },
            ),
            "tainted",
        ),
        ((404, {}), "HTTP 404"),
        ((500, {}), "HTTP 500"),
        ((409, {"error": "x", "reason": "changed"}), "changed"),
    ],
)
def test_any_other_answer_is_the_passphrase_prompt_not_a_failure(
    term, fleet, reply, why
):
    unlocked_vault()
    fleet.add_reply = reply
    code = add(term, hidden=[PASSWORD, PASSWORD, PASSPHRASE])
    assert code == 0, term.err
    assert "asking for the passphrase" in term.out
    assert decrypted()["shop"]["password"] == PASSWORD
    assert PASSWORD not in term.out + term.err


def test_a_full_vault_says_how_to_add_anyway(term, fleet, monkeypatch):
    monkeypatch.setattr(vault_store, "MAX_ENTRIES", 1)
    unlocked_vault()
    code = add(term)
    assert code == 1
    assert "--ask-passphrase" in term.err
    assert set(decrypted()) == {"work"}


def test_a_backend_that_ran_caller_python_is_not_the_way_in(term, fleet, monkeypatch):
    unlocked_vault()
    monkeypatch.setattr(vault_mode, "ran", lambda: "create_dynamic_hook")
    code = add(term, hidden=[PASSWORD, PASSWORD, PASSPHRASE])
    assert code == 0, term.err  # the route refused; the passphrase path went on
    assert "asking for the passphrase" in term.out


def test_a_cancelled_prompt_changes_nothing(term, fleet, monkeypatch):
    unlocked_vault()
    before = vault_store.VAULT_PATH.read_bytes()

    def cancel(_prompt):
        raise KeyboardInterrupt

    monkeypatch.setattr("stealth_chrome_devtools_mcp.secret_prompt.read_secret", cancel)
    monkeypatch.setattr("sys.stdin", FakeStdin())
    from stealth_chrome_devtools_mcp import cli

    assert cli.main(["login", "add", "shop.example", "--user", USER]) == 130
    assert vault_store.VAULT_PATH.read_bytes() == before
    assert fleet.adds() == []


def test_the_dim_note_is_dim_on_a_terminal(term, fleet, monkeypatch):
    import sys

    from stealth_chrome_devtools_mcp import cli_style
    from stealth_chrome_devtools_mcp.settings import get_settings

    unlocked_vault()
    # cli_style.enabled() reads NO_COLOR and TERM through Settings; own both, so the
    # shell this runs in (PowerShell background shells set NO_COLOR) cannot decide.
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    get_settings.cache_clear()
    monkeypatch.setattr(cli_style, "_terminal_ready", lambda _stream: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    assert add(term) == 0
    assert f"\x1b[2m{NOTE}\x1b[0m\n" in term.out


def test_a_backend_that_names_no_vault_is_not_the_one_for_a_cli_that_has_none(fleet):
    """N8: ``None == None`` made a CLI with no readable vault file take an old backend
    that sends no ``vault`` for the one holding ITS vault, and hand it an add."""
    assert vault_store.vault_id() is None  # no file yet: this CLI has no id
    fleet.status[1] = {"unlocked": True, "exists": True}  # and no "vault" key
    assert cli_login_fleet.unlocked_backend() is None


def test_a_backend_that_names_this_vault_is_taken_and_one_that_names_another_is_not(
    fleet,
):
    unlocked_vault()
    mine = vault_store.vault_id()
    assert mine is not None
    fleet.status[1] = {"unlocked": True, "exists": True, "vault": mine}
    assert cli_login_fleet.unlocked_backend() == fleet.entries[0]
    fleet.status[1] = {"unlocked": True, "exists": True, "vault": "0" * 16}
    assert cli_login_fleet.unlocked_backend() is None
    fleet.status[1] = {"unlocked": True, "exists": True}  # an older backend
    assert cli_login_fleet.unlocked_backend() is None


# ------------------------------------------------- T-23723: the hosts a person is shown


def test_the_walk_is_made_before_any_secret_is_asked_for_and_its_hosts_are_stored(
    term, fleet
):
    unlocked_vault()
    fleet.walked = cli_login_pin.Walked(
        ["shop.example", "www.shop.example", "accounts.shop.example"],
        "accounts.shop.example",
        [],
    )
    code = term.run(
        "add", "shop.example", hidden=[PASSWORD, PASSWORD], typed=["", USER]
    )
    assert code == 0, term.err
    shown = term.out.splitlines()[HOW_LINES:]
    assert shown[:2] == [NOTE, LOOKING]
    assert shown[2] == (
        "sign-in hosts of shop.example: shop.example, www.shop.example, "
        "accounts.shop.example (its form is on accounts.shop.example)"
    )
    assert "accounts.shop.example is not shop.example or www.shop.example" in term.out
    assert "https://accounts.shop.example/ only" in term.out
    assert fleet.walks == ["shop.example"]
    assert decrypted()["shop"]["hosts"] == [
        "shop.example",
        "www.shop.example",
        "accounts.shop.example",
    ]


def test_a_walk_that_found_nothing_stores_the_site_and_www_and_names_the_commands(
    term, fleet
):
    unlocked_vault()
    fleet.walked = "no sign-in form was found (the page had no sign-in link)"
    assert add(term) == 0, term.err
    assert "could not be looked at: no sign-in form was found" in term.out
    assert decrypted()["shop"]["hosts"] == ["shop.example", "www.shop.example"]
    assert "`stealthy login pin shop`" in term.out
    assert (
        "`stealthy login edit shop --host shop.example --host www.shop.example "
        "--host HOST`"
    ) in term.out


def test_a_login_with_a_sign_in_page_is_not_walked(term, fleet):
    unlocked_vault()
    url = "https://accounts.shop.example/in"
    assert add(term, "--login-url", url) == 0, term.err
    assert fleet.walks == []
    assert decrypted()["shop"]["hosts"] == ["accounts.shop.example"]


def test_the_add_route_refuses_a_recorded_host_of_another_site(term, fleet):
    """The passphrase-less route is add-only AND may only record hosts of the site."""
    unlocked_vault()
    body = {
        "label": "shop",
        "entry": {
            "kind": "password", "site": "shop.example", "username": USER,
            "password": PASSWORD, "show_username": False,
            "hosts": ["shop.example", "evil.example"],
        },
    }  # fmt: skip
    reply = fleet.client.post(vault_routes.ADD_PATH, json=body, headers=AUTH)
    assert reply.status_code == 400
    assert "evil.example" not in reply.text
    assert set(decrypted()) == {"work"}


def test_a_host_the_entry_cannot_store_is_dropped_before_any_secret_is_asked_for(
    term, fleet, monkeypatch
):
    """T-23723 review: nothing that can make the write refuse the entry is first met
    after the password was typed. The walk is re-checked, then shown, then asked."""
    from stealth_chrome_devtools_mcp import cli_login_site

    unlocked_vault()
    events: list[str] = []
    real_ask, real_show = cli_login_site._ask_user, cli_login_pin.show
    monkeypatch.setattr(
        cli_login_site, "_ask_user", lambda a: (events.append("ask"), real_ask(a))[1]
    )
    monkeypatch.setattr(
        cli_login_pin, "show", lambda *a: (events.append("show"), real_show(*a))[1]
    )

    async def answer(_backend, _site):
        return cli_login_pin.Walked(
            ["shop.example", "www.shop.example", "my_sso.shop.example"], "", []
        )

    monkeypatch.setattr(cli_login_pin, "walk", REAL_WALK)  # the real re-check
    monkeypatch.setattr(cli_login_pin, "_walk", answer)
    code = term.run(
        "add", "shop.example", hidden=[PASSWORD, PASSWORD], typed=["", USER]
    )
    assert code == 0, term.err
    assert events == ["show", "ask"]
    assert "my_sso" not in term.out + term.err
    assert (
        "1 host name(s) cannot be recorded for shop.example; not recorded" in term.out
    )
    assert decrypted()["shop"]["hosts"] == ["shop.example", "www.shop.example"]


def test_add_prints_the_hosts_before_the_prompts_and_where_it_may_be_typed_after_the_write(
    term, fleet, monkeypatch
):
    """T-23723 round 3: the docs say this order, so the test does. The hosts line comes
    before the secret is asked for; ``it may be typed on ... only`` is part of what is
    printed after the entry is written, never before."""
    from stealth_chrome_devtools_mcp import cli_login_site

    unlocked_vault()
    seen: list[str] = []
    real_ask = cli_login_site._ask_user
    monkeypatch.setattr(
        cli_login_site,
        "_ask_user",
        lambda a: (seen.append(term.capsys.readouterr().out), real_ask(a))[1],
    )

    async def answer(_backend, _site):
        return cli_login_pin.Walked(["shop.example", "www.shop.example"], "", [])

    monkeypatch.setattr(cli_login_pin, "walk", REAL_WALK)
    monkeypatch.setattr(cli_login_pin, "_walk", answer)
    assert (
        term.run("add", "shop.example", hidden=[PASSWORD, PASSWORD], typed=["", USER])
        == 0
    )
    [before_prompt] = seen
    assert "sign-in hosts of shop.example" in before_prompt
    assert "it may be typed on" not in before_prompt
    assert "added" not in before_prompt
    out = before_prompt + term.out
    assert out.index("added shop") < out.index("it may be typed on")


# ------------------------------------------------- edit and list, with the key held


def edit(term, *argv, **kwargs):
    return term.run("edit", "work", *argv, **kwargs)


def test_an_unlocked_backend_takes_an_edit_without_the_passphrase(term, fleet):
    unlocked_vault()
    code = edit(term, "--password", hidden=["fresh-pw", "fresh-pw"])
    assert code == 0, term.err
    assert not asked_passphrase(term)
    assert decrypted()["work"]["password"] == "fresh-pw"
    assert [m for _p, m, path in fleet.sent if path == vault_routes.EDIT_PATH] == [
        "POST"
    ]
    assert "fresh-pw" not in term.out + term.err
    # and it says where the password may be typed, as the backend now holds it
    assert "typed on https://accounts.example.com/ only" in term.out
    assert "sign-in page is on https://accounts.example.com/" in term.out


def test_an_edit_that_names_the_site_or_a_username_shown_asks_for_the_passphrase(
    term, fleet
):
    unlocked_vault()
    assert edit(term, "--show-username", hidden=[PASSPHRASE]) == 0, term.err
    assert asked_passphrase(term)
    assert decrypted()["work"]["show_username"] is True
    assert not [1 for _p, _m, path in fleet.sent if path == vault_routes.EDIT_PATH]


def test_an_edit_that_would_move_the_stored_password_is_the_passphrases(term, fleet):
    unlocked_vault()
    code = edit(
        term, "--login-url", "https://evil.example/signin", "--host", "evil.example"
    )
    assert code == 2
    assert "--ask-passphrase" in term.err
    assert decrypted()["work"] == password_entry()


def test_a_backend_that_declines_an_edit_leaves_the_passphrase_path(term, fleet):
    unlocked_vault()
    fleet.status[1] = {"exists": True, "unlocked": True, "expires_in": None}
    vault_store.lock()  # the backend (this process) lost the key before the edit
    assert edit(term, "--user", USER, hidden=[PASSPHRASE]) == 0, term.err
    assert asked_passphrase(term)
    assert decrypted()["work"]["username"] == USER


def test_a_field_of_the_other_kind_is_refused_by_name_and_nothing_changes(term, fleet):
    unlocked_vault({"work": password_entry(), "gh": provider_entry(via="work")})
    code = term.run("edit", "gh", "--user", USER)
    assert code == 2
    assert "username do not apply to a provider login" in term.err
    assert decrypted()["gh"] == provider_entry(via="work")


def test_list_is_answered_by_an_unlocked_backend_with_what_the_tool_shows(term, fleet):
    unlocked_vault()
    assert term.run("list") == 0, term.err
    assert not asked_passphrase(term)
    assert "work" in term.out
    assert password_entry()["password"] not in term.out
    assert password_entry()["username"] not in term.out


def test_list_with_usernames_asks_for_the_passphrase(term, fleet):
    unlocked_vault()
    assert term.run("list", "--usernames", hidden=[PASSPHRASE]) == 0, term.err
    assert asked_passphrase(term)
    assert password_entry()["username"] in term.out
