"""What the agent-run vault commands do with the BYTES and ARGUMENTS they are given.

Four review findings on ``--passphrase-stdin`` (2026-12-29), each pinned here:

1. a password prompt is never taken for the passphrase prompt because its label has the
   word "passphrase" in it (the secret asked for is a parameter, not read off the text);
2. a line on stdin is UTF-8, whatever the console code page and with or without
   ``PYTHONUTF8``: a BOM is dropped, ``cafe`` with an accent is the same passphrase a
   terminal would type, and bytes that are no UTF-8 are refused without showing one;
3. no output of any ``stealthy`` command can raise on an encoding, and ``login try``
   writes its trace and closes its window whatever printing does;
4. a value given where no value goes (``--passphrase-stdin=X``, ``--passphrase X``) is
   never repeated in the error, and with a terminal on stdin the stdin flags prompt
   hidden instead of echoing what is typed.

Real ``stealthy`` processes under an isolated home (``vault_world.World``) with FAKE
credentials; the real vault is never opened.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import subprocess
import sys

import pytest

from stealth_chrome_devtools_mcp import (
    cli,
    cli_login,
    cli_login_passphrase,
    cli_login_try,
    secret_prompt,
)
from stealth_chrome_devtools_mcp.embedded import vault_crypto
from vault_helpers import PASSPHRASE, password_entry
from vault_world import World

BOUND_S = 60
FLAG = "--passphrase-stdin"
PASSWORD = "Zq7-agent-Pa55w0rd-fake-marker"
OLD_PASSWORD = "Old-site-Pa55-fake-marker"
ACCENTED = "caf\u00e9-P\u00e4ssw\u00f6rd-\u65e5\u672c-fake"
ACCENTED_PASSWORD = "p\u00e4ssw\u00f6rd-\u00e9t\u00e9-Zq7-fake"
USER = "agent@example.test"
_PRELUDE = (
    "import sys; "
    "from stealth_chrome_devtools_mcp import secret_prompt, cli; "
    "from stealth_chrome_devtools_mcp.embedded import device_key; "
    "device_key.store_name = lambda: None; "
    "secret_prompt.STDIN_TIMEOUT_S = 3; "
    "sys.argv = ['stealthy', 'login', *sys.argv[1:]]; sys.exit(cli.main())"
)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(tmp_path_factory.mktemp("agent_input"))
    made.make_vault({"work": password_entry(), "passphrase-app": password_entry()})
    made.start_backend()
    try:
        yield made
    finally:
        made.stop_backend()


@pytest.fixture
def locked(world):
    world.lock()
    world.make_vault({"work": password_entry(), "passphrase-app": password_entry()})
    return world


@pytest.fixture
def no_vault(world):
    world.lock()
    world.vault.unlink(missing_ok=True)
    return world


def run(world, argv, stdin: bytes | None, *, utf8_mode: bool, tmp_path):
    """``(code, stdout bytes, stderr bytes)`` of ``stealthy login ARGV``; *stdin* is
    raw bytes (``None``: the null device) so no encoding of the test's own is applied;
    *utf8_mode* sets or removes ``PYTHONUTF8`` so the child's code page is the console's."""
    env = dict(world.env)
    env.pop("PYTHONIOENCODING", None)
    if utf8_mode:
        env["PYTHONUTF8"] = "1"
    else:
        env.pop("PYTHONUTF8", None)
    done = subprocess.run(  # noqa: S603  PERMANENT(a test: our own interpreter and arguments)
        [sys.executable, "-c", _PRELUDE, *argv],
        input=stdin,
        stdin=subprocess.DEVNULL if stdin is None else None,
        capture_output=True,
        env=env,
        timeout=BOUND_S,
        check=False,
    )
    assert b"Traceback (most recent call last)" not in done.stderr, done.stderr
    return done.returncode, done.stdout, done.stderr


def vault_bytes(world):
    return world.vault.read_bytes() if world.vault.exists() else b""


# ------------------------------------------- 1. the kind of secret is never read off a label


def test_a_password_prompt_is_not_the_passphrase_prompt_when_its_label_says_passphrase(
    locked, tmp_path
):
    """``edit passphrase-app --password`` asks for a PASSWORD, with no terminal and no
    ``--password-stdin``: it is refused naming ``--password-stdin``; the vault passphrase
    on stdin is not stored as that login's password."""
    before = vault_bytes(locked)
    code, out, err = run(
        locked,
        ["edit", "passphrase-app", "--password", FLAG],
        (PASSPHRASE + "\n").encode(),
        utf8_mode=True,
        tmp_path=tmp_path,
    )
    assert code != 0, (out, err)
    assert b"--password-stdin" in err
    assert vault_bytes(locked) == before
    stored = locked.entries()["passphrase-app"]["password"]
    assert stored != PASSPHRASE


def test_add_for_a_label_with_passphrase_in_it_refuses_a_password_it_was_not_given(
    locked, tmp_path
):
    before = vault_bytes(locked)
    code, out, err = run(
        locked,
        ["add", "passphrase.example", "--user", USER, FLAG],
        (PASSPHRASE + "\n").encode(),
        utf8_mode=True,
        tmp_path=tmp_path,
    )
    assert code != 0, (out, err)
    assert b"--password-stdin" in err
    assert vault_bytes(locked) == before
    assert "passphrase" not in locked.entries()


@pytest.fixture
def stdin_flag_on():
    cli_login_passphrase.begin(argparse.Namespace(passphrase_stdin=True))
    try:
        yield
    finally:
        cli_login_passphrase.end()


def test_hidden_never_consumes_the_passphrase_line_whatever_its_prompt_says(
    stdin_flag_on, monkeypatch
):
    monkeypatch.setattr(secret_prompt, "has_terminal", lambda: False)
    monkeypatch.setattr(
        secret_prompt, "read_stdin_line", lambda *a, **k: pytest.fail("read stdin")
    )
    for prompt in ("password for passphrase-app: ", "the passphrase manager: "):
        with pytest.raises(cli_login._RefusedError):
            cli_login._hidden(prompt)


# ------------------------------------------- 2. stdin is UTF-8, whatever the code page


@pytest.mark.parametrize("utf8_mode", [False, True], ids=["code-page", "PYTHONUTF8"])
@pytest.mark.parametrize("line_end", [b"\n", b"\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"], ids=["no-bom", "bom"])
def test_init_from_stdin_makes_the_vault_the_same_string_opens(
    no_vault, tmp_path, utf8_mode, line_end, bom
):
    code, out, err = run(
        no_vault,
        ["init", FLAG],
        bom + ACCENTED.encode("utf-8") + line_end,
        utf8_mode=utf8_mode,
        tmp_path=tmp_path,
    )
    assert code == 0, (out, err)
    document = vault_crypto.read_file(no_vault.vault)
    key = vault_crypto.derive_key(ACCENTED, document)  # what a terminal would type
    assert vault_crypto.open_sealed(key, document)["entries"] == {}


@pytest.mark.parametrize("utf8_mode", [False, True], ids=["code-page", "PYTHONUTF8"])
def test_both_lines_on_stdin_are_utf8_passphrase_first(no_vault, tmp_path, utf8_mode):
    made, out, err = run(
        no_vault,
        ["init", FLAG],
        b"\xef\xbb\xbf" + ACCENTED.encode() + b"\r\n",
        utf8_mode=utf8_mode,
        tmp_path=tmp_path,
    )
    assert made == 0, (out, err)
    code, out, err = run(
        no_vault,
        ["add", "shop.example", "--user", USER, "--password-stdin", FLAG],
        ACCENTED.encode() + b"\r\n" + ACCENTED_PASSWORD.encode() + b"\r\n",
        utf8_mode=utf8_mode,
        tmp_path=tmp_path,
    )
    assert code == 0, (out, err)
    document = vault_crypto.read_file(no_vault.vault)
    opened = vault_crypto.open_sealed(
        vault_crypto.derive_key(ACCENTED, document), document
    )
    assert opened["entries"]["shop"]["password"] == ACCENTED_PASSWORD


@pytest.mark.parametrize("utf8_mode", [False, True], ids=["code-page", "PYTHONUTF8"])
def test_bytes_that_are_not_utf8_are_refused_and_not_shown(
    no_vault, tmp_path, utf8_mode
):
    before = vault_bytes(no_vault)
    code, out, err = run(
        no_vault,
        ["init", FLAG],
        b"caf\xe9-latin1-line\n",
        utf8_mode=utf8_mode,
        tmp_path=tmp_path,
    )
    assert code != 0, (out, err)
    assert b"UTF-8" in err
    for shown in (b"caf", b"latin1", b"\\xe9", b"\xe9"):
        assert shown not in err + out
    assert vault_bytes(no_vault) == before


def test_a_password_line_that_is_not_utf8_is_refused_the_same_way(locked, tmp_path):
    before = vault_bytes(locked)
    code, out, err = run(
        locked,
        ["edit", "work", "--password-stdin", FLAG],
        PASSPHRASE.encode() + b"\n" + b"p\xe4ss-latin1-word\n",
        utf8_mode=False,
        tmp_path=tmp_path,
    )
    assert code != 0, (out, err)
    assert b"UTF-8" in err
    assert b"latin1" not in err + out
    assert vault_bytes(locked) == before


def test_the_stdin_line_reader_decodes_utf8_whatever_the_console_encoding(monkeypatch):
    """In process: a stdin whose own encoding is cp1252 still reads UTF-8 and a BOM."""
    import os

    reader, writer = os.pipe()
    os.write(writer, b"\xef\xbb\xbf" + "caf\u00e9".encode() + b"\r\nsecond\n")
    os.close(writer)

    class Console:
        encoding = "cp1252"

        def fileno(self):
            return reader

    monkeypatch.setattr(secret_prompt.sys, "stdin", Console())
    try:
        assert secret_prompt.read_stdin_line(2) == "caf\u00e9"
        assert secret_prompt.read_stdin_line(2) == "second"
    finally:
        secret_prompt.drop_buffered_stdin()
        os.close(reader)


# ------------------------------------------- 3. output never raises; try always finishes


class _Strict(io.TextIOWrapper):
    """A stdout that, like a cp1252 console, raises on a character it cannot encode."""


def test_no_command_can_fail_on_the_encoding_of_what_it_prints(monkeypatch):
    raw = io.BytesIO()
    strict = _Strict(raw, encoding="cp1252", errors="strict", write_through=True)
    monkeypatch.setattr(sys, "stdout", strict)
    monkeypatch.setattr(sys, "stderr", _Strict(io.BytesIO(), encoding="cp1252"))

    def speaks(_args):
        print("password error: \u30d1\u30b9\u30ef\u30fc\u30c9")
        print("to stderr: \u30d1", file=sys.stderr)
        return 0

    monkeypatch.setitem(cli._DISPATCH, "login", speaks)
    assert cli.main(["login", "status"]) == 0
    strict.flush()
    assert raw.getvalue()  # printed, with the characters it could not encode escaped
    assert b"\\u30d1" in raw.getvalue()


class _Backend:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    async def call(self, name, arguments):
        self.calls.append(name)
        if name == "spawn_browser":
            return {"instance_id": "i-1"}
        if name == "login":
            return {
                "outcome": self.outcome,
                "detail": "x",
                "trace": [
                    {
                        "n": 1,
                        "did": "pressing Enter",
                        "page": "https://site.test/login",
                        "ms": 5,
                        "saw": {"error": "\u30d1\u30b9\u30ef\u30fc\u30c9"},
                    }
                ],
            }
        return {}


async def _no_poll():
    return []


def _raises_on_non_cp1252(text):
    text.encode("cp1252")  # UnicodeEncodeError, as a cp1252 console raises


@pytest.mark.parametrize("outcome", ["logged_in", "rejected"])
def test_try_writes_its_trace_whatever_printing_does(tmp_path, outcome):
    backend = _Backend(outcome)
    where = cli_login_try.Bundle(tmp_path, "x", False)
    with pytest.raises(UnicodeEncodeError):
        asyncio.run(
            cli_login_try.try_it(backend.call, _no_poll, _raises_on_non_cp1252, where)
        )
    assert (tmp_path / "trace.json").exists()


def test_try_closes_the_browser_of_a_good_sign_in_whatever_printing_does(tmp_path):
    backend = _Backend("logged_in")
    where = cli_login_try.Bundle(tmp_path, "x", False)
    with pytest.raises(UnicodeEncodeError):
        asyncio.run(
            cli_login_try.try_it(backend.call, _no_poll, _raises_on_non_cp1252, where)
        )
    assert "close_instance" in backend.calls


# ------------------------------------------- 4. a value is never repeated; a terminal prompts


SECRET_ARGUMENT = "Argv-Sec7et-fake-marker"


@pytest.mark.parametrize(
    "argv",
    [
        ["login", "unlock", f"--passphrase-stdin={SECRET_ARGUMENT}"],
        ["login", "unlock", "--passphrase", SECRET_ARGUMENT],
        ["login", "unlock", f"--passphrase={SECRET_ARGUMENT}"],
        ["login", "init", "--passphrase", SECRET_ARGUMENT],
        ["login", "add", "x.example", f"--password-stdin={SECRET_ARGUMENT}"],
        ["login", "add", "x.example", "--password", SECRET_ARGUMENT],
        ["login", "edit", "work", "--password", SECRET_ARGUMENT],
        ["login", "edit", "work", f"--password={SECRET_ARGUMENT}"],
    ],
)
def test_a_secret_given_as_an_argument_is_refused_without_repeating_it(argv, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    assert stopped.value.code == 2
    seen = capsys.readouterr()
    assert SECRET_ARGUMENT not in seen.err + seen.out
    assert "error" in seen.err


@pytest.fixture
def at_a_terminal(monkeypatch):
    """stdin IS a terminal; the hidden prompt answers, and reading stdin is a failure."""
    asked = []
    answers = iter([ACCENTED, ACCENTED, ACCENTED_PASSWORD, ACCENTED_PASSWORD])
    monkeypatch.setattr(secret_prompt, "has_terminal", lambda: True)
    monkeypatch.setattr(
        secret_prompt,
        "read_secret",
        lambda prompt: asked.append(prompt) or next(answers),
    )
    monkeypatch.setattr(
        secret_prompt,
        "read_stdin_line",
        lambda *a, **k: pytest.fail("read the terminal as a pipe: an echoed secret"),
    )
    return asked


def test_the_passphrase_flag_at_a_terminal_prompts_hidden(at_a_terminal, stdin_flag_on):
    assert cli_login._passphrase("vault passphrase: ") == ACCENTED
    assert at_a_terminal == ["vault passphrase: "]


def test_a_new_passphrase_with_the_flag_at_a_terminal_is_asked_twice_hidden(
    at_a_terminal, stdin_flag_on
):
    assert cli_login._new_secret("new passphrase", passphrase=True) == ACCENTED
    assert len(at_a_terminal) == 2


def test_password_stdin_at_a_terminal_prompts_hidden(at_a_terminal):
    cli_login_passphrase.end()
    args = argparse.Namespace(password_stdin=True, label="work")
    assert cli_login._password(args) == ACCENTED
    assert len(at_a_terminal) == 2


def test_the_module_says_what_list_usernames_prints():
    doc = cli_login_passphrase.__doc__ or ""
    assert "--usernames" in doc
    assert "never printed" in doc
