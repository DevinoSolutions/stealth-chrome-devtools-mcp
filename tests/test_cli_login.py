"""``stealthy login``: a person's side of the login vault (T-19366).

Driven through ``cli.main`` so the parser, the dispatch and the verb are one path.
Prompts are scripted (``getpass.getpass``, ``input``, ``sys.stdin``); the backend,
where a test needs one, is a real Starlette app carrying the real vault routes and
the real bearer-token middleware, so an unlock is the same request the CLI sends.
"""

from __future__ import annotations

import base64
import io
import json
import sys

import pytest
from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from stealth_chrome_devtools_mcp import cli, cli_login, secret_prompt
from stealth_chrome_devtools_mcp.embedded import (
    backend_token,
    device_key,
    singleton,
    vault_crypto,
    vault_routes,
    vault_store,
)
from vault_helpers import (
    PASSPHRASE,
    FakeBackend,
    fake_account_store,
    fake_fleet,
    make_vault,
    password_entry,
    provider_entry,
    reset,
)

TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}
#: Captured at import, before ``conftest`` stands every test on no store.
REAL_STORE_NAME = device_key.store_name
PASSWORD = "Tr0ub4dor&3-marker"
URL = "https://accounts.example.com/signin"


class FakeStdin(io.StringIO):
    def __init__(self, text: str = "", *, tty: bool = True) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture(autouse=True)
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(vault_crypto, "SCRYPT_N", 2**10)
    monkeypatch.setattr(vault_store, "VAULT_PATH", tmp_path / "vault.json")
    monkeypatch.setattr(vault_store, "AUDIT_PATH", tmp_path / "audit.jsonl")
    reset()
    # No backend unless a test installs one: never touch a real one.
    monkeypatch.setattr(cli_login, "_request", _no_backend)
    yield
    reset()


def _no_backend(*_args, **_kwargs):
    raise cli_login._NoBackendError("no backend is serving this shell (state: none)")


class Terminal:
    """Scripted answers for the hidden prompts and ``input``."""

    def __init__(self, monkeypatch, capsys) -> None:
        self.monkeypatch = monkeypatch
        self.capsys = capsys
        self.prompts: list[str] = []
        self.asked: list[str] = []
        self.order: list[str] = []

    def run(self, *argv, hidden=(), typed=(), stdin: FakeStdin | None = None):
        self.prompts, self.asked, self.order = [], [], []
        answers = iter(hidden)
        lines = iter(typed)

        def getpass_(prompt="Password: "):
            self.prompts.append(prompt)
            self.order.append("hidden")
            return next(answers)

        def input_(prompt=""):
            self.asked.append(prompt)
            self.order.append("visible")
            answer = next(lines)
            if answer is EOFError:
                raise EOFError
            return answer

        self.monkeypatch.setattr(secret_prompt, "read_secret", getpass_)
        self.monkeypatch.setattr("builtins.input", input_)
        self.monkeypatch.setattr("sys.stdin", stdin or FakeStdin())
        code = cli.main(["login", *argv])
        out = self.capsys.readouterr()
        self.out, self.err = out.out, out.err
        return code


@pytest.fixture
def term(monkeypatch, capsys):
    return Terminal(monkeypatch, capsys)


def decrypted():
    document = vault_crypto.read_file(vault_store.VAULT_PATH)
    key = vault_crypto.derive_key(PASSPHRASE, document)
    return vault_crypto.open_sealed(key, document)["entries"]


def init(term):
    assert term.run("init", hidden=[PASSPHRASE, PASSPHRASE]) == 0


def add_work(term, **extra):
    args = [
        "add",
        "work",
        "--site",
        "example.com",
        "--login-url",
        URL,
        "--user",
        "a@b.co",
    ]
    return term.run(*args, hidden=[PASSPHRASE, PASSWORD, PASSWORD], **extra)


def test_vault_is_the_same_verb_as_login(term, capsys):
    assert cli._DISPATCH["vault"] is cli._DISPATCH["login"]
    init(term)
    assert term.run("status") == 0
    as_login = term.out
    assert "second factor:" in as_login
    assert cli.main(["vault", "status"]) == 0
    assert capsys.readouterr().out == as_login
    with pytest.raises(SystemExit):
        cli.main(["vault", "add", "--password", "x"])  # still no such option


def test_the_verb_is_one_dispatch_entry_and_one_parser():
    assert cli._DISPATCH["login"] is cli_login.cmd_login
    assert cli_login.DISPATCH["login"] is cli_login.cmd_login
    offered = cli.build_parser()._subparsers._group_actions[0].choices
    assert "login" in offered


def test_init_add_list_round_trip_prints_no_password_and_no_username(term):
    init(term)
    assert vault_store.VAULT_PATH.exists()
    assert add_work(term) == 0
    assert term.run("list", hidden=[PASSPHRASE]) == 0
    assert "work" in term.out
    assert "example.com" in term.out
    assert "accounts.example.com" in term.out
    assert PASSWORD not in term.out + term.err
    assert "a@b.co" not in term.out + term.err
    assert "ok" in term.out


def test_list_with_usernames_prints_the_username_and_still_no_password(term):
    init(term)
    add_work(term)
    assert term.run("list", "--usernames", hidden=[PASSPHRASE]) == 0
    assert "a@b.co" in term.out
    assert PASSWORD not in term.out + term.err


def test_the_vault_file_holds_neither_the_password_nor_the_label(term):
    init(term)
    add_work(term)
    raw = vault_store.VAULT_PATH.read_bytes()
    assert PASSWORD.encode() not in raw
    assert b"example.com" not in raw
    assert decrypted()["work"]["password"] == PASSWORD


def test_the_login_url_host_is_the_default_allowed_host(term):
    init(term)
    add_work(term)
    assert decrypted()["work"]["hosts"] == ["accounts.example.com"]


def test_an_explicit_host_list_replaces_the_default(term):
    init(term)
    args = ["add", "w", "--site", "example.com", "--login-url", URL, "--user", "u"]
    args += ["--host", "Accounts.Example.com", "--host", "sso.example.com"]
    assert term.run(*args, hidden=[PASSPHRASE, PASSWORD, PASSWORD]) == 0
    assert decrypted()["w"]["hosts"] == ["accounts.example.com", "sso.example.com"]


def test_add_has_no_password_value_option(term, capsys):
    init(term)
    for tail in (["--password", "x"], ["--password"], ["--password=x"]):
        with pytest.raises(SystemExit) as stop:
            term.run("add", "w", "--site", "s", "--login-url", URL, *tail)
        assert stop.value.code == 2
    assert "work" not in decrypted()


def test_a_password_cannot_come_from_the_environment(term, monkeypatch):
    monkeypatch.setenv("VAULT_PASSWORD", PASSWORD)
    init(term)
    # The only password sources are the hidden prompt and --password-stdin.
    assert term.run(
        "add", "w", "--site", "s", "--login-url", URL, "--user", "u",
        hidden=[PASSPHRASE, "typed-one", "typed-one"],
    ) == 0  # fmt: skip
    assert decrypted()["w"]["password"] == "typed-one"


@pytest.mark.parametrize("verb", ["init", "unlock"])
def test_init_and_unlock_refuse_a_stdin_that_is_not_a_terminal(term, verb):
    code = term.run(verb, hidden=[PASSPHRASE, PASSPHRASE], stdin=FakeStdin(tty=False))
    assert code == 2
    assert term.prompts == []  # it never even asked
    assert "terminal" in term.err
    assert not vault_store.VAULT_PATH.exists()


def test_init_refuses_to_overwrite_a_vault(term):
    init(term)
    before = vault_store.VAULT_PATH.read_bytes()
    assert term.run("init", hidden=["other", "other"]) == 1
    assert "already exists" in term.err
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_init_with_two_different_passphrases_creates_nothing(term):
    assert term.run("init", hidden=["one", "two"]) == 1
    assert not vault_store.VAULT_PATH.exists()


def test_a_wrong_passphrase_changes_nothing(term):
    init(term)
    add_work(term)
    before = vault_store.VAULT_PATH.read_bytes()
    assert term.run("remove", "work", hidden=["not the passphrase"]) == 1
    assert "wrong passphrase" in term.err
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_a_missing_vault_says_how_to_make_one(term):
    assert term.run("list", hidden=[PASSPHRASE]) == 1
    assert "stealthy login init" in term.err


def test_two_different_password_entries_store_nothing(term):
    init(term)
    code = term.run(
        "add", "w", "--site", "s", "--login-url", URL, "--user", "u",
        hidden=[PASSPHRASE, "one", "two"],
    )  # fmt: skip
    assert code == 1
    assert "w" not in decrypted()


def test_password_stdin_reads_the_first_line_and_needs_a_user(term):
    init(term)
    ok = term.run(
        "add", "w", "--site", "s", "--login-url", URL, "--user", "u", "--password-stdin",
        hidden=[PASSPHRASE], stdin=FakeStdin(PASSWORD + "\nsecond line\n", tty=False),
    )  # fmt: skip
    assert ok == 0
    assert decrypted()["w"]["password"] == PASSWORD
    bad = term.run(
        "add", "x", "--site", "s", "--login-url", URL, "--password-stdin",
        hidden=[PASSPHRASE], stdin=FakeStdin("pw\n", tty=False),
    )  # fmt: skip
    assert bad == 2
    assert "x" not in decrypted()


def test_the_username_is_asked_for_when_not_given(term):
    init(term)
    code = term.run(
        "add", "w", "--site", "s", "--login-url", URL,
        hidden=[PASSPHRASE, PASSWORD, PASSWORD], typed=["typed@user.co"],
    )  # fmt: skip
    assert code == 0
    assert decrypted()["w"]["username"] == "typed@user.co"


def test_a_bad_entry_is_refused_before_anything_is_written(term):
    init(term)
    before = vault_store.VAULT_PATH.read_bytes()
    code = term.run(
        "add", "w", "--site", "s", "--login-url", "http://accounts.example.com/", "--user", "u",
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
    )  # fmt: skip
    assert code == 1
    assert "nothing was changed" in term.err
    assert PASSWORD not in term.err
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_add_refuses_an_existing_label(term):
    init(term)
    add_work(term)
    assert add_work(term) == 1
    assert "already exists" in term.err


def test_a_provider_entry_asks_for_no_secret(term):
    init(term)
    add_work(term)
    code = term.run(
        "add", "shop", "--site", "shop.example", "--via", "work", "--allow-consent",
        hidden=[PASSPHRASE],
    )  # fmt: skip
    assert code == 0
    assert term.prompts == ["vault passphrase: "]
    assert decrypted()["shop"] == {
        "kind": "provider",
        "site": "shop.example",
        "via": "work",
        "allow_consent": True,
    }


def test_a_provider_entry_refuses_flags_that_only_fit_a_password_before_asking(term):
    init(term)
    code = term.run(
        "add",
        "shop",
        "--site",
        "s",
        "--via",
        "work",
        "--user",
        "u",
        hidden=[PASSPHRASE],
    )
    assert code == 2
    assert term.prompts == []


def test_a_provider_must_name_a_password_entry(term):
    init(term)
    code = term.run("add", "shop", "--site", "s", "--via", "ghost", hidden=[PASSPHRASE])
    assert code == 1
    assert "no login named ghost; the vault has no password logins" in term.err


def test_list_shows_providers_and_frozen_entries(term):
    stamp = "2026-11-18T10:00:00+00:00"
    make_vault(
        {
            "work": password_entry(frozen=stamp),
            "shop": provider_entry(via="work"),
        }
    )
    assert term.run("list", hidden=[PASSPHRASE]) == 0
    assert f"FROZEN {stamp}" in term.out
    assert "via work" in term.out
    assert "Tr0ub4dor" not in term.out + term.err


def test_edit_clears_frozen_and_changes_only_what_it_was_given(term):
    make_vault({"work": password_entry(frozen="2026-11-18T10:00:00+00:00")})
    assert (
        term.run("edit", "work", "--site", "renamed.example", hidden=[PASSPHRASE]) == 0
    )
    entry = decrypted()["work"]
    assert entry["frozen"] is None
    assert entry["site"] == "renamed.example"
    assert entry["password"] == password_entry()["password"]


def test_an_edit_is_refused_when_the_backend_froze_a_login_meanwhile(term, monkeypatch):
    """The person types the passphrase and the edit; meanwhile a login is rejected
    and the backend freezes ``work``. Writing the edit would erase that freeze (a
    retry into a lockout): it is refused and nothing is written."""
    key = make_vault({"work": password_entry(), "other": password_entry()})
    real_open = cli_login._open

    def open_then_a_freeze_lands():
        opened = real_open()
        vault_store.unlock(key, None)
        vault_store.freeze("work")
        vault_store.lock()
        return opened

    monkeypatch.setattr(cli_login, "_open", open_then_a_freeze_lands)
    before = vault_store.VAULT_PATH.read_bytes()
    code = term.run("edit", "other", "--site", "renamed.example", hidden=[PASSPHRASE])
    assert code != 0
    assert "changed while you were editing" in term.err
    assert vault_store.VAULT_PATH.read_bytes() != before  # the freeze is there
    entries = decrypted()
    assert entries["work"]["frozen"]
    assert entries["other"]["site"] != "renamed.example"


def test_edit_with_no_changes_unfreezes(term):
    make_vault({"work": password_entry(frozen="2026-11-18T10:00:00+00:00")})
    assert term.run("edit", "work", hidden=[PASSPHRASE]) == 0
    assert decrypted()["work"]["frozen"] is None


def test_edit_password_flag_asks_for_a_new_password(term):
    make_vault({"work": password_entry()})
    code = term.run(
        "edit", "work", "--password", hidden=[PASSPHRASE, "new-pw", "new-pw"]
    )
    assert code == 0
    assert decrypted()["work"]["password"] == "new-pw"


def test_edit_hosts_replace_the_list_and_show_username_toggles(term):
    make_vault({"work": password_entry()})
    args = [
        "edit",
        "work",
        "--host",
        "accounts.example.com",
        "--host",
        "sso.example.com",
    ]
    assert term.run(*args, "--show-username", hidden=[PASSPHRASE]) == 0
    entry = decrypted()["work"]
    assert entry["hosts"] == ["accounts.example.com", "sso.example.com"]
    assert entry["show_username"] is True
    assert term.run("edit", "work", "--no-show-username", hidden=[PASSPHRASE]) == 0
    assert decrypted()["work"]["show_username"] is False


def test_edit_refuses_a_flag_that_does_not_fit_the_kind(term):
    make_vault({"work": password_entry(), "shop": provider_entry()})
    assert term.run("edit", "shop", "--user", "u", hidden=[PASSPHRASE]) == 2
    assert term.run("edit", "work", "--via", "x", hidden=[PASSPHRASE]) == 2


def test_edit_an_unknown_label(term):
    make_vault({"work": password_entry()})
    assert term.run("edit", "ghost", hidden=[PASSPHRASE]) == 1
    assert "no login" in term.err


def test_remove_removes(term):
    make_vault({"work": password_entry(), "other": password_entry()})
    assert term.run("remove", "other", hidden=[PASSPHRASE]) == 0
    assert list(decrypted()) == ["work"]


def test_remove_refuses_a_login_a_provider_depends_on(term):
    make_vault({"work": password_entry(), "shop": provider_entry(via="work")})
    before = vault_store.VAULT_PATH.read_bytes()
    assert term.run("remove", "work", hidden=[PASSPHRASE]) == 1
    assert "via must name a password entry" in term.err
    assert vault_store.VAULT_PATH.read_bytes() == before


def test_remove_an_unknown_label(term):
    make_vault({"work": password_entry()})
    assert term.run("remove", "ghost", hidden=[PASSPHRASE]) == 1


def test_a_cancelled_prompt_changes_nothing_and_exits_130(term, monkeypatch):
    make_vault({"work": password_entry()})
    before = vault_store.VAULT_PATH.read_bytes()

    def interrupted(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(secret_prompt, "read_secret", interrupted)
    monkeypatch.setattr("sys.stdin", FakeStdin())
    assert cli.main(["login", "remove", "work"]) == 130
    assert vault_store.VAULT_PATH.read_bytes() == before


# ------------------------------------------------------------ the running backend


@pytest.fixture
def backend(monkeypatch):
    """A real backend app: the vault routes behind the bearer-token middleware."""
    server = FastMCP("cli-login-test")
    vault_routes.install(server)
    app = server.http_app(
        path="/mcp/",
        middleware=[Middleware(backend_token.BearerTokenMiddleware, token=TOKEN)],
    )
    client = TestClient(app)
    sent: list[tuple[str, str]] = []

    def request(method, path, body=None):
        sent.append((method, path))
        reply = client.request(method, path, json=body, headers=AUTH)
        return reply.status_code, reply.json()

    entry = {"port": 1, "version": singleton._server_version(), "pid": 1}

    def census():
        return [dict(entry)], []

    def ask_one(asked, path, method="GET", body=None):
        sent.append((method, path))
        reply = client.request(method, path, json=body, headers=AUTH)
        return cli_login._Answer(1, asked, reply)

    monkeypatch.setattr(cli_login, "_request", request)
    monkeypatch.setattr(cli_login, "_census", census)
    monkeypatch.setattr(cli_login, "_ask_one", ask_one)
    return sent


def test_unlock_hands_the_key_to_the_backend_and_prints_no_secret(term, backend):
    make_vault({"work": password_entry()})
    assert term.run("unlock", hidden=[PASSPHRASE]) == 0
    assert vault_store.status()["unlocked"] is True
    assert vault_store.status()["expires_in"] is None
    assert "unlocked 1 backend (1 login) until it exits" in term.out
    assert PASSPHRASE not in term.out + term.err
    assert PASSWORD not in term.out + term.err
    # the caller-Python gate asks first, then the key goes out: one POST
    assert [m for m, p in backend if p != vault_routes.CALLER_PYTHON_PATH] == ["POST"]


def test_unlock_for_sets_the_expiry(term, backend):
    make_vault({"work": password_entry()})
    assert term.run("unlock", "--for", "8h", hidden=[PASSPHRASE]) == 0
    assert 28000 < vault_store.status()["expires_in"] <= 28800


def test_unlock_with_a_wrong_passphrase_never_reaches_the_backend(term, backend):
    make_vault({"work": password_entry()})
    assert term.run("unlock", hidden=["wrong"]) == 1
    assert [m for m, _ in backend if m == "POST"] == []  # no key was sent
    assert vault_store.status()["unlocked"] is False


@pytest.mark.parametrize("text", ["0", "-5h", "soon", "8x", ""])
def test_a_bad_duration_is_a_usage_error(term, text):
    with pytest.raises(SystemExit) as stop:
        term.run("unlock", "--for", text, hidden=[PASSPHRASE])
    assert stop.value.code == 2


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("30", 30), ("30s", 30), ("5m", 300), ("8h", 28800), ("1d", 86400)],
)
def test_durations(text, seconds):
    assert cli_login.duration(text) == seconds


def test_unlock_without_a_backend_exits_3(term):
    make_vault({"work": password_entry()})
    assert term.run("unlock", hidden=[PASSPHRASE]) == 3
    assert "no backend" in term.err


def test_lock_drops_the_key_and_status_says_so(term, backend):
    key = make_vault({"work": password_entry()})
    vault_store.unlock(key, None)
    assert term.run("status") == 0
    assert "unlocked until it exits" in term.out
    assert term.run("lock") == 0
    assert vault_store.status()["unlocked"] is False
    assert term.run("status") == 0
    assert ": locked" in term.out


def test_status_and_lock_without_a_backend_are_news_not_errors(term):
    make_vault({"work": password_entry()})
    assert term.run("status") == 0
    assert "exists" in term.out
    assert "none registered" in term.out
    assert term.run("lock") == 0


def test_an_edit_reloads_an_unlocked_backend_and_keeps_its_remaining_time(
    term, backend
):
    """The passphrase path (`--ask-passphrase`: with an unlocked backend an edit needs
    none, and the backend writes it and holds the new key itself)."""
    key = make_vault({"work": password_entry()})
    vault_store.unlock(key, 600)
    assert (
        term.run(
            "edit",
            "work",
            "--password",
            "--ask-passphrase",
            hidden=[PASSPHRASE, "fresh-pw", "fresh-pw"],
        )
        == 0
    )
    assert ("POST", vault_routes.UNLOCK_PATH) in backend
    left = vault_store.status()["expires_in"]
    assert left is not None
    assert left <= 600  # a limited unlock never becomes unlimited
    from stealth_chrome_devtools_mcp.embedded import secret_registry

    assert secret_registry.redact("x fresh-pw y") == "x [vault-secret] y"


def test_a_write_does_not_unlock_a_locked_backend(term, backend):
    make_vault({"work": password_entry()})
    assert term.run("remove", "work", hidden=[PASSPHRASE]) == 0
    assert vault_store.status()["unlocked"] is False
    assert [m for m, _ in backend] == ["GET"]


def test_a_write_with_no_backend_just_succeeds(term):
    make_vault({"work": password_entry()})
    assert term.run("remove", "work", hidden=[PASSPHRASE]) == 0
    assert term.err == ""


def test_the_key_is_sent_as_base64_of_32_bytes(term, monkeypatch):
    make_vault({"work": password_entry()})
    one = FakeBackend(singleton._server_version())
    fake_fleet(monkeypatch, {1: one})
    assert term.run("unlock", hidden=[PASSPHRASE]) == 0
    (body,) = one.keys
    assert len(base64.b64decode(body["key"])) == 32
    assert body["ttl_seconds"] is None


# ------------------------------------------------------------------------- audit


def test_audit_prints_the_last_lines(term):
    lines = [
        {
            "time": f"t{n}",
            "label": "work",
            "instance": "i",
            "caller": "c",
            "outcome": "logged_in",
        }
        for n in range(5)
    ]
    vault_store.AUDIT_PATH.write_text(
        "\n".join(json.dumps(line) for line in lines) + "\nnot json\n", encoding="utf-8"
    )
    assert term.run("audit", "-n", "2") == 0
    assert term.out.splitlines() == ["t4  work  i  c  logged_in", "not json"]


def test_audit_with_no_log_yet(term):
    assert term.run("audit") == 0
    assert "no login has been attempted" in term.out


# ------------------------------------------------- asking for what was left out


def test_add_asks_for_everything_it_was_not_given(term):
    init(term)
    code = term.run(
        "add",
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
        # an empty answer re-asks; Enter at "how do you sign in" is a password login
        typed=["", "example.com", "", "a@b.co"],
    )
    assert code == 0, term.err
    entry = decrypted()["example"]  # the label is made from the site
    assert (entry["site"], entry.get("login_url"), entry["username"]) == (
        "example.com",
        None,  # discovery is the default: no question about a sign-in page
        "a@b.co",
    )
    assert entry["password"] == PASSWORD
    assert term.prompts == [
        "vault passphrase: ",
        "password for example: ",
        "password for example (again): ",
    ]
    # No visible question asks for a secret. The passphrase comes after the
    # questions that need no secret and BEFORE the username, so a wrong one costs
    # nothing typed; the password (a hidden prompt) comes last.
    assert term.asked == [
        "site or sign-in page (amazon.ca or https://...): ",
        "site or sign-in page (amazon.ca or https://...): ",
        "choice (1-5; Enter is 1): ",
        "username: ",
    ]
    assert not any("pass" in question for question in term.asked)
    assert term.order == ["visible"] * 3 + ["hidden", "visible", "hidden", "hidden"]


def test_a_typed_label_or_page_that_cannot_be_stored_is_asked_for_again(term):
    init(term)
    code = term.run(
        "add",
        hidden=[PASSPHRASE, PASSWORD, PASSWORD],
        typed=["Work", "http://example.com/", URL, "u"],
    )
    assert code == 0, term.err
    assert next(iter(decrypted().values()))["login_url"] == URL  # the page, as a word
    assert "a label is" in term.out and "https://" in term.out
    assert term.order.index("hidden") == 3  # asked again before the passphrase


def test_a_terminal_that_ends_at_once_is_a_missing_answer(term):
    """Windows reports NUL as a terminal; its first read is the end of input."""
    init(term)
    assert term.run("add", typed=[EOFError]) == 2
    assert "missing SITE" in term.err


def test_what_the_flags_alone_decide_is_refused_before_any_question(term):
    init(term)
    code = term.run("add", "--login-url", URL, "--allow-consent")
    assert code == 2
    assert "--allow-consent applies to a --via or --provider login" in term.err
    assert term.order == []


def test_via_is_the_one_way_to_a_provider_login_and_asks_nothing_else(term):
    init(term)
    add_work(term)
    code = term.run(
        "add", "shop", "--site", "shop.example", "--via", "work", hidden=[PASSPHRASE]
    )
    assert code == 0, term.err
    assert decrypted()["shop"]["via"] == "work"
    assert term.asked == [] and term.prompts == ["vault passphrase: "]


@pytest.mark.parametrize(
    ("argv", "named"),
    [
        (["add"], "SITE (amazon.ca or https://...), --user, --password-stdin"),
        (["add", "w", "--site", "s"], "--user, --password-stdin"),
        (["add", "w", "--site", "s", "--login-url", URL], "--user, --password-stdin"),
        (["edit"], "LABEL"),
        (["remove"], "LABEL"),
    ],
)
def test_without_a_terminal_a_missing_answer_is_named_not_asked_for(term, argv, named):
    init(term)
    assert term.run(*argv, stdin=FakeStdin(tty=False)) == 2
    assert f"error: missing {named}\n" in term.err
    assert "no terminal to ask at: pass each on the command line" in term.err
    assert term.prompts == []  # refused before the passphrase


def test_remove_asks_for_the_label(term):
    init(term)
    add_work(term)
    assert term.run("remove", hidden=[PASSPHRASE], typed=["work"]) == 0
    assert decrypted() == {}


def test_login_alone_prints_its_help(term):
    assert term.run() == 0
    assert "unlock" in term.out and "error" not in term.err


def test_init_ends_by_saying_what_to_do_next(term):
    init(term)
    assert "stealthy login add" in term.out and "stealthy login unlock" in term.out


# ------------------------------------------------- the second factor (T-22092)


def on_disk():
    return vault_crypto.read_file(vault_store.VAULT_PATH)


def test_init_without_a_key_store_says_the_passphrase_stands_alone(term):
    init(term)
    assert on_disk()["v"] == vault_crypto.VERSION
    assert "second factor: none (this machine has no account key store)" in term.out


def test_init_ties_the_vault_to_the_account_when_there_is_a_store(term, monkeypatch):
    items = fake_account_store(monkeypatch)
    init(term)
    assert on_disk()["v"] == vault_crypto.BOUND_VERSION
    assert len(items) == 1
    assert "second factor: this macOS login keychain" in term.out
    assert "stealthy login export FILE" in term.out
    assert add_work(term) == 0, term.err
    assert decrypted()["work"]["username"] == "a@b.co"
    assert on_disk()["v"] == vault_crypto.BOUND_VERSION  # a rewrite keeps it
    assert term.run("status") == 0
    assert "second factor: this macOS login keychain" in term.out


def test_bind_ties_an_old_vault_and_export_is_what_opens_elsewhere(
    term, monkeypatch, tmp_path
):
    init(term)
    assert add_work(term) == 0
    items = fake_account_store(monkeypatch)
    assert term.run("status") == 0
    assert "`stealthy login bind` ties it to this OS account" in term.out

    assert term.run("bind", hidden=[PASSPHRASE]) == 0, term.err
    assert on_disk()["v"] == vault_crypto.BOUND_VERSION
    assert "`stealthy login unlock` again" in term.out
    assert decrypted()["work"]["username"] == "a@b.co"
    assert PASSPHRASE not in term.out + term.err

    assert term.run("bind") == 0  # already tied: nothing asked, nothing changed
    assert term.prompts == []
    assert len(items) == 1

    copy = tmp_path / "carry" / "copy.json"
    assert term.run("export", str(copy), hidden=[PASSPHRASE]) == 0, term.err
    assert term.run("export", str(copy), hidden=[PASSPHRASE]) == 1
    assert "already exists" in term.err

    items.clear()  # another machine: the account's store has no such key
    carried = vault_crypto.read_file(copy)
    assert carried["v"] == vault_crypto.VERSION
    key = vault_crypto.derive_key(PASSPHRASE, carried)
    assert vault_crypto.open_sealed(key, carried)["entries"]["work"]["site"] == (
        "example.com"
    )
    assert term.run("list", hidden=[PASSPHRASE]) == 1
    assert "`stealthy login export`" in term.err
    assert "wrong passphrase" not in term.err


def test_bind_changes_nothing_when_it_cannot_finish(term, monkeypatch):
    init(term)
    before = on_disk()
    assert term.run("bind") == 1  # no store on this machine
    assert "no account key store" in term.err
    assert term.prompts == []

    items = fake_account_store(monkeypatch)
    assert term.run("bind", stdin=FakeStdin(tty=False)) == 2
    assert term.run("bind", hidden=["not the passphrase"]) == 1
    assert "wrong passphrase" in term.err
    assert on_disk() == before
    assert items == {}


def test_a_bind_that_loses_the_file_to_another_writer_keeps_no_key(term, monkeypatch):
    init(term)
    before = on_disk()
    items = fake_account_store(monkeypatch)

    def changed(*_args, **_kwargs):
        raise vault_crypto.VaultChanged("the vault file changed since it was read")

    monkeypatch.setattr(vault_crypto, "write_file", changed)
    assert term.run("bind", hidden=[PASSPHRASE]) == 1
    assert "changed while you were editing" in term.err
    assert on_disk() == before
    assert items == {}


def test_a_bind_interrupted_after_the_file_was_replaced_keeps_its_key(
    term, monkeypatch
):
    init(term)
    items = fake_account_store(monkeypatch)
    write_file = vault_crypto.write_file

    def then_interrupted(*args, **kwargs):
        write_file(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(vault_crypto, "write_file", then_interrupted)
    assert term.run("bind", hidden=[PASSPHRASE]) != 0
    monkeypatch.setattr(vault_crypto, "write_file", write_file)
    assert on_disk()["v"] == vault_crypto.BOUND_VERSION
    assert len(items) == 1  # the file on disk uses it
    assert decrypted() == {}


def test_an_init_that_is_cancelled_leaves_no_key_behind(term, monkeypatch):
    items = fake_account_store(monkeypatch)
    assert term.run("init", hidden=[PASSPHRASE, "a different one"]) != 0
    assert items == {}
    assert not vault_store.VAULT_PATH.exists()

    def refused(*_args, **_kwargs):
        raise vault_crypto.VaultChanged("the vault file changed since it was read")

    monkeypatch.setattr(vault_crypto, "write_file", refused)
    assert term.run("init", hidden=[PASSPHRASE, PASSPHRASE]) != 0
    assert items == {}


def test_status_says_when_a_tied_vaults_key_is_not_in_the_store(term, monkeypatch):
    items = fake_account_store(monkeypatch)
    init(term)
    items.clear()
    assert term.run("status") == 0
    assert "second factor: ! this vault is tied to another machine" in term.out
    assert "cannot be opened elsewhere" not in term.out


def test_a_destroy_that_cannot_delete_the_file_keeps_its_key(term, monkeypatch):
    items = fake_account_store(monkeypatch)
    init(term)

    def held(self, *_args, **_kwargs):
        raise PermissionError(13, "in use")

    with monkeypatch.context() as patch:
        patch.setattr(type(vault_store.VAULT_PATH), "unlink", held)
        assert term.run("destroy", typed=["DESTROY"]) == 1
    assert "vault mode stays on" in term.err
    assert len(items) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows")
def test_a_vault_tied_with_dpapi_is_made_used_and_destroyed(term, monkeypatch):
    """With the real store: the stand-ins hid that ``forget`` built a keychain
    command line for a DPAPI vault and ``destroy`` died before deleting it."""
    monkeypatch.setattr(device_key, "store_name", REAL_STORE_NAME)
    init(term)
    assert on_disk()["device"]["store"] == "dpapi"
    assert "second factor: this Windows account (DPAPI)" in term.out
    assert add_work(term) == 0, term.err
    assert decrypted()["work"]["username"] == "a@b.co"
    assert term.run("destroy", typed=["DESTROY"]) == 0, term.err
    assert not vault_store.VAULT_PATH.exists()


def test_export_never_replaces_a_file_that_appears_meanwhile(
    term, monkeypatch, tmp_path
):
    init(term)
    target = tmp_path / "copy.json"
    hidden = cli_login._hidden

    def typed_while_a_file_appears(prompt):
        target.write_text("someone else's")
        return hidden(prompt)

    monkeypatch.setattr(cli_login, "_hidden", typed_while_a_file_appears)
    assert term.run("export", str(target), hidden=[PASSPHRASE]) == 1
    assert "could not create" in term.err
    assert target.read_text() == "someone else's"


def test_destroy_takes_the_accounts_secret_with_the_vault(term, monkeypatch):
    items = fake_account_store(monkeypatch)
    init(term)
    assert len(items) == 1
    assert term.run("destroy", typed=["DESTROY"]) == 0, term.err
    assert items == {}
    assert not vault_store.VAULT_PATH.exists()
