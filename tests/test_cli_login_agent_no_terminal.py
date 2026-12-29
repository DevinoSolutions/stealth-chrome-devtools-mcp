"""Every ``stealthy login`` command an agent needs runs with NO terminal.

The owner's decision (2026-12-29): the vault passphrase may be given by an agent, on
stdin, with ``--passphrase-stdin`` (the earlier rule, 2026-12-24, let an agent give a
login's PASSWORD with ``--password-stdin``). A passphrase that is not given that way, and
cannot be typed at a terminal, is a refusal that names the flag; nothing waits for input
that cannot come. What does not change: no password, passphrase, key or decrypted vault
content is ever printed, put on a command line, or written to a log, trace or audit
record. That is searched for here in every file of the run's home, not assumed.

Every run is a real ``stealthy`` process under an isolated home (``vault_world.World``):
a temp vault, FAKE credentials, a real backend on a free port, stdin a pipe or the null
device, a hard timeout so a hang is a FAILED node and never a stuck suite. The real vault
is never opened.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from stealth_chrome_devtools_mcp import cli, secret_prompt
from stealth_chrome_devtools_mcp.embedded import vault_crypto
from vault_helpers import PASSPHRASE, password_entry
from vault_world import World

BOUND_S = 60  # a run that is still going after this is a hang
FAST_S = 25  # a refusal is about a second of start-up; the rest is a loaded machine
USER = "agent@example.test"
NEW_PASSPHRASE = "Zebra-Battery-Staple-77-fake-marker"
WRONG_PASSPHRASE = "not-the-passphrase-fake-marker"
PASSWORD = "Zq7-agent-Pa55w0rd-fake-marker"
NEW_PASSWORD = "Rt9-agent-other-Pa55-fake-marker"
SECRETS = (PASSPHRASE, NEW_PASSPHRASE, WRONG_PASSPHRASE, PASSWORD, NEW_PASSWORD)
FLAG = "--passphrase-stdin"

#: What a child starts with: no OS key store (so ``init`` makes no keychain item on a
#: developer's machine), and a stdin bound short enough that a silent pipe costs seconds.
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
    made = World(tmp_path_factory.mktemp("agent_no_terminal"))
    made.make_vault({"work": password_entry()})
    made.start_backend()
    try:
        yield made
    finally:
        made.stop_backend()


@pytest.fixture
def locked(world):
    world.lock()
    world.make_vault({"work": password_entry()})
    return world


@pytest.fixture
def unlocked(world):
    world.lock()
    world.make_vault({"work": password_entry()})
    world.unlock()
    return world


@pytest.fixture
def no_vault(world):
    world.lock()
    world.vault.unlink(missing_ok=True)
    return world


def run(world, argv, stdin, *, open_pipe=False, tmp_path):
    """``(code, stdout, stderr, seconds)`` of ``stealthy login ARGV`` under *world*.

    *stdin* is text written to a pipe (which is then closed, or, with *open_pipe*, left
    open until the command ends: Windows OpenSSH's stdin), or ``None`` for the null
    device. A command that does not end is a failure, and is stopped here: it is the
    one process this test started."""
    out_path, err_path = tmp_path / "out.txt", tmp_path / "err.txt"
    started = time.monotonic()
    with (
        out_path.open("w", encoding="utf-8") as out,
        err_path.open("w", encoding="utf-8") as err,
    ):
        process = subprocess.Popen(
            [sys.executable, "-c", _PRELUDE, *argv],
            stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
            stdout=out,
            stderr=err,
            text=True,
            env=world.env,
        )
        try:
            if stdin is not None:
                process.stdin.write(stdin)
                process.stdin.flush()
                if not open_pipe:
                    process.stdin.close()
            process.wait(timeout=BOUND_S)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=30)
            pytest.fail(f"`login {' '.join(argv)}` did not end in {BOUND_S}s")
        finally:
            if process.stdin is not None and not process.stdin.closed:
                try:
                    process.stdin.close()
                except OSError:
                    pass
    took = time.monotonic() - started
    stdout = out_path.read_text(encoding="utf-8")
    stderr = err_path.read_text(encoding="utf-8")
    assert "Traceback (most recent call last)" not in stderr, stderr
    return process.returncode, stdout, stderr, took


def nothing_secret(*texts):
    for text in texts:
        for secret in SECRETS:
            assert secret not in text


def vault_bytes(world):
    return world.vault.read_bytes() if world.vault.exists() else b""


# ----------------------------------------------------------- the flag, on each command


def test_init_takes_the_new_passphrase_from_one_line_of_stdin(no_vault, tmp_path):
    code, out, err, _took = run(
        no_vault, ["init", FLAG], NEW_PASSPHRASE + "\n", tmp_path=tmp_path
    )
    assert code == 0, (out, err)
    document = vault_crypto.read_file(no_vault.vault)
    key = vault_crypto.derive_key(NEW_PASSPHRASE, document)
    assert vault_crypto.open_sealed(key, document)["entries"] == {}
    nothing_secret(out, err)


def test_init_on_an_open_pipe_reads_its_line_at_once(no_vault, tmp_path):
    code, out, err, _took = run(
        no_vault,
        ["init", FLAG],
        NEW_PASSPHRASE + "\n",
        open_pipe=True,
        tmp_path=tmp_path,
    )
    assert code == 0, (out, err)
    assert no_vault.vault.exists()


def test_unlock_with_the_passphrase_on_stdin_unlocks_the_backend(locked, tmp_path):
    before = locked.cli("list")
    assert before[0] != 0  # locked: a list needs the passphrase
    code, out, err, _took = run(
        locked, ["unlock", FLAG], PASSPHRASE + "\n", tmp_path=tmp_path
    )
    assert code == 0, (out, err)
    assert "unlocked" in out
    nothing_secret(out, err)
    listed = locked.cli("list")  # answered by the backend: no passphrase, no terminal
    assert listed[0] == 0, listed
    assert "work" in listed[1]


def test_unlock_with_a_wrong_passphrase_fails_cleanly_and_stays_locked(
    locked, tmp_path
):
    code, out, err, took = run(
        locked, ["unlock", FLAG], WRONG_PASSPHRASE + "\n", tmp_path=tmp_path
    )
    assert code != 0, (out, err)
    assert "wrong passphrase" in err
    assert took < FAST_S
    nothing_secret(out, err)
    assert locked.cli("list")[0] != 0  # still locked


def test_the_passphrase_line_comes_first_and_the_password_line_second(locked, tmp_path):
    code, out, err, _took = run(
        locked,
        ["add", "shop.example", "--user", USER, "--password-stdin", FLAG],
        f"{PASSPHRASE}\n{PASSWORD}\n",
        tmp_path=tmp_path,
    )
    assert code == 0, (out, err)
    stored = locked.entries()["shop"]
    assert stored["password"] == PASSWORD
    assert stored["username"] == USER
    nothing_secret(out, err)


def test_the_passphrase_and_password_lines_may_arrive_in_one_chunk_of_an_open_pipe(
    locked, tmp_path
):
    code, out, err, _took = run(
        locked,
        ["add", "shop.example", "--user", USER, "--password-stdin", FLAG],
        f"{PASSPHRASE}\r\n{PASSWORD}\r\n",
        open_pipe=True,
        tmp_path=tmp_path,
    )
    assert code == 0, (out, err)
    assert locked.entries()["shop"]["password"] == PASSWORD


def test_the_two_lines_the_wrong_way_round_store_nothing(locked, tmp_path):
    before = vault_bytes(locked)
    code, out, err, _took = run(
        locked,
        ["add", "shop.example", "--user", USER, "--password-stdin", FLAG],
        f"{PASSWORD}\n{PASSPHRASE}\n",
        tmp_path=tmp_path,
    )
    assert code != 0, (out, err)
    assert "wrong passphrase" in err
    assert vault_bytes(locked) == before
    nothing_secret(out, err)


def test_edit_a_password_with_both_lines(locked, tmp_path):
    code, out, err, _took = run(
        locked,
        ["edit", "work", "--password-stdin", FLAG],
        f"{PASSPHRASE}\n{NEW_PASSWORD}\n",
        tmp_path=tmp_path,
    )
    assert code == 0, (out, err)
    assert locked.entries()["work"]["password"] == NEW_PASSWORD
    nothing_secret(out, err)


def test_with_the_flag_an_unlocked_vault_takes_the_passphrase_path(unlocked, tmp_path):
    """The flag is the passphrase's: it makes a change only a passphrase makes
    (``--show-username``), which the passphrase-less route through the backend refuses."""
    code, out, err, _took = run(
        unlocked,
        ["edit", "work", "--show-username", FLAG],
        PASSPHRASE + "\n",
        tmp_path=tmp_path,
    )
    assert code == 0, (out, err)
    assert unlocked.entries()["work"]["show_username"] is True


def test_list_with_usernames_reads_the_encrypted_file_with_the_passphrase(
    locked, tmp_path
):
    code, out, err, _took = run(
        locked, ["list", "--usernames", FLAG], PASSPHRASE + "\n", tmp_path=tmp_path
    )
    assert code == 0, (out, err)
    assert password_entry()["username"] in out
    assert password_entry()["password"] not in out + err


def test_list_of_a_locked_vault_with_the_passphrase(locked, tmp_path):
    code, out, err, _took = run(
        locked, ["list", FLAG], PASSPHRASE + "\n", tmp_path=tmp_path
    )
    assert code == 0, (out, err)
    assert "work" in out


def test_remove_with_the_passphrase(locked, tmp_path):
    code, out, err, _took = run(
        locked, ["remove", "work", FLAG], PASSPHRASE + "\n", tmp_path=tmp_path
    )
    assert code == 0, (out, err)
    assert "work" not in locked.entries()


def test_add_a_provider_login_with_the_passphrase(locked, tmp_path):
    code, out, err, _took = run(
        locked,
        ["add", "shop2", "--site", "shop.example", "--via", "work", FLAG],
        PASSPHRASE + "\n",
        tmp_path=tmp_path,
    )
    assert code == 0, (out, err)
    assert locked.entries()["shop2"]["via"] == "work"


def test_export_writes_only_the_encrypted_copy(locked, tmp_path):
    target = tmp_path / "copy.json"
    code, out, err, _took = run(
        locked, ["export", str(target), FLAG], PASSPHRASE + "\n", tmp_path=tmp_path
    )
    assert code == 0, (out, err)
    raw = target.read_bytes()
    for fragment in (
        password_entry()["password"],
        password_entry()["username"],
        "work",
    ):
        assert fragment.encode() not in raw
    document = vault_crypto.read_file(target)
    key = vault_crypto.derive_key(PASSPHRASE, document)
    assert (
        vault_crypto.open_sealed(key, document)["entries"]["work"]["password"]
        == (password_entry()["password"])
    )
    nothing_secret(out, err)


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="bind needs this account's key store; only DPAPI keeps it inside the file "
    "(a keychain or keyring item would be left on a developer's machine)",
)
def test_bind_with_the_passphrase(locked):
    """No prelude here: the child must see the real key store (DPAPI)."""
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "stealth_chrome_devtools_mcp.cli",
            "login",
            "bind",
            FLAG,
        ],
        input=PASSPHRASE + "\n",
        capture_output=True,
        text=True,
        timeout=BOUND_S,
        env=locked.env,
        check=False,
    )
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "terminal" not in done.stderr
    nothing_secret(done.stdout, done.stderr)


def test_pin_gets_as_far_as_the_backend_with_the_passphrase(locked, tmp_path):
    """The walk is a browser's; what is pinned here is that no terminal is asked for:
    the passphrase opened the vault and the refusal is about the locked backend."""
    locked.make_vault({"work": password_entry(login_url=None, hosts=[])})
    code, out, err, took = run(
        locked, ["pin", "work", FLAG], PASSPHRASE + "\n", tmp_path=tmp_path
    )
    assert code != 0, (out, err)
    assert "terminal" not in err, err
    assert "wrong passphrase" not in err, err
    assert "unlock" in err, err
    assert took < FAST_S


def test_try_asks_for_no_terminal(locked, tmp_path):
    code, out, err, took = run(
        locked, ["try", "work", "--watch"], None, tmp_path=tmp_path
    )
    assert code != 0, (out, err)
    assert "terminal" not in err, err
    assert "unlock" in err, err
    assert took < FAST_S


def test_destroy_with_yes_deletes_the_vault_without_a_terminal(locked, tmp_path):
    code, out, err, _took = run(locked, ["destroy", "--yes"], None, tmp_path=tmp_path)
    assert code == 0, (out, err)
    assert not locked.vault.exists()


# ------------------------------------------------- without the flag: a refusal that says


#: argv, and whether the vault is held unlocked by the backend while it runs.
REFUSED = {
    "init": (["init"], "no_vault"),
    "unlock": (["unlock"], "locked"),
    "remove": (["remove", "work"], "locked"),
    "bind": (["bind"], "locked"),
    "export": (["export", "copy.json"], "locked"),
    "pin": (["pin", "work"], "locked"),
    "add-locked": (
        ["add", "shop.example", "--user", USER, "--password-stdin"],
        "locked",
    ),
    "add-via": (["add", "shop2", "--site", "shop.example", "--via", "work"], "locked"),
    "add-ask": (
        ["add", "shop.example", "--user", USER, "--password-stdin", "--ask-passphrase"],
        "unlocked",
    ),
    "edit-locked": (["edit", "work", "--password-stdin"], "locked"),
    "edit-site": (["edit", "work", "--site", "other.example"], "unlocked"),
    "list-locked": (["list"], "locked"),
    "list-usernames": (["list", "--usernames"], "unlocked"),
}


@pytest.mark.parametrize("stdin", ["pipe", "devnull"])
@pytest.mark.parametrize("name", sorted(REFUSED))
def test_without_the_flag_and_without_a_terminal_the_command_refuses_naming_it(
    request, tmp_path, name, stdin
):
    argv, state = REFUSED[name]
    world = request.getfixturevalue(state)
    before = vault_bytes(world)
    text = None if stdin == "devnull" else f"{PASSPHRASE}\n{PASSWORD}\n"
    code, out, err, took = run(world, argv, text, tmp_path=tmp_path)
    assert code != 0, (out, err)
    assert took < FAST_S
    assert FLAG in err, err
    assert "terminal" in err, err
    assert vault_bytes(world) == before  # nothing was written
    nothing_secret(out, err)
    assert not (tmp_path / "copy.json").exists()


@pytest.mark.parametrize("stdin", ["pipe", "devnull"])
def test_destroy_without_yes_refuses_naming_it_and_keeps_the_vault(
    locked, tmp_path, stdin
):
    text = None if stdin == "devnull" else "DESTROY\n"
    code, out, err, took = run(locked, ["destroy"], text, tmp_path=tmp_path)
    assert code != 0, (out, err)
    assert "--yes" in err, err
    assert took < FAST_S
    assert locked.vault.exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["unlock", FLAG],
        ["init", FLAG],
        ["add", "shop.example", "--user", USER, "--password-stdin", FLAG],
    ],
    ids=lambda argv: " ".join(argv),
)
def test_the_flag_with_nothing_on_stdin_names_the_missing_passphrase(
    request, tmp_path, argv
):
    world = request.getfixturevalue("no_vault" if argv[0] == "init" else "locked")
    code, out, err, took = run(world, argv, None, tmp_path=tmp_path)
    assert code != 0, (out, err)
    assert "no passphrase" in err, err
    assert took < FAST_S
    assert "shop" not in (world.entries() if world.vault.exists() else {})


def test_the_flag_on_a_silent_open_pipe_times_out_with_a_clear_error(locked, tmp_path):
    code, out, err, took = run(
        locked, ["unlock", FLAG], "", open_pipe=True, tmp_path=tmp_path
    )
    assert code != 0, (out, err)
    assert "stdin" in err and "passphrase" in err, err
    assert took < BOUND_S


# ---------------------------------------------------------------- what is never shown


def test_no_secret_reaches_any_file_or_any_output_of_a_whole_session(world, tmp_path):
    """Unlock, add, edit, list, remove, export, lock with every secret on stdin; then
    every file under the run's home (the backend's log, the audit log, the registry,
    the vault itself) and every output is searched for each fake secret."""
    world.lock()
    world.make_vault({"work": password_entry()})
    outputs: list[str] = []
    script = [
        (["unlock", FLAG], PASSPHRASE + "\n"),
        (["add", "shop.example", "--user", USER, "--password-stdin"], PASSWORD + "\n"),
        (["edit", "shop", "--password-stdin"], NEW_PASSWORD + "\n"),
        (["list"], ""),
        (["lock"], ""),
        (["list", "--usernames", FLAG], PASSPHRASE + "\n"),
        (["remove", "shop", FLAG], PASSPHRASE + "\n"),
        (["export", str(tmp_path / "copy.json"), FLAG], PASSPHRASE + "\n"),
        (["unlock", FLAG], WRONG_PASSPHRASE + "\n"),
        (["audit"], ""),
        (["status", "--verbose"], ""),
    ]
    for argv, text in script:
        _code, out, err, _took = run(world, argv, text, tmp_path=tmp_path)
        outputs += [out, err]
    nothing_secret(*outputs)
    found = []
    for path in sorted(Path(world.root).rglob("*")):
        if not path.is_file():
            continue
        data = path.read_bytes()
        found += [
            f"{path.name}: {secret}" for secret in SECRETS if secret.encode() in data
        ]
    assert found == []


# ------------------------------------------------------- the reader and the parser


class _Descriptor:
    """A stand-in for ``sys.stdin`` with a real descriptor behind it."""

    encoding = "utf-8"

    def __init__(self, descriptor: int) -> None:
        self._descriptor = descriptor

    def fileno(self) -> int:
        return self._descriptor


def test_the_one_stdin_reader_keeps_what_it_read_past_the_first_line(monkeypatch):
    """A passphrase line and a password line come in one read; the second must still be
    there for the second call (one reader, not a second one)."""
    read_end, write_end = os.pipe()
    monkeypatch.setattr(sys, "stdin", _Descriptor(read_end))
    try:
        os.write(write_end, b"first\r\nsecond\nthird")
        os.close(write_end)
        assert secret_prompt.read_stdin_line(5) == "first"
        assert secret_prompt.read_stdin_line(5) == "second"
        assert secret_prompt.read_stdin_line(5) == "third"
        assert secret_prompt.read_stdin_line(5) == ""  # end of input
    finally:
        os.close(read_end)
        secret_prompt.drop_buffered_stdin()


PASSPHRASE_VERBS = (
    "init",
    "add",
    "list",
    "edit",
    "remove",
    "unlock",
    "bind",
    "export",
    "pin",
)


@pytest.mark.parametrize("verb", PASSPHRASE_VERBS)
def test_every_verb_that_may_need_the_passphrase_has_the_flag(verb, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["login", verb, "--help"])
    assert stop.value.code == 0
    helped = capsys.readouterr().out
    assert FLAG in helped
    assert "first line" in " ".join(helped.split())


@pytest.mark.parametrize("verb", ["add", "edit"])
def test_help_says_which_line_is_first_when_both_secrets_are_on_stdin(verb, capsys):
    with pytest.raises(SystemExit):
        cli.main(["login", verb, "--help"])
    helped = " ".join(capsys.readouterr().out.split())
    assert "passphrase" in helped and "second" in helped


def test_init_help_says_the_new_passphrase_is_one_line_not_asked_twice(capsys):
    with pytest.raises(SystemExit):
        cli.main(["login", "init", "--help"])
    helped = " ".join(capsys.readouterr().out.split())
    assert "new passphrase" in helped and "not asked twice" in helped


def test_destroy_has_a_yes_flag(capsys):
    with pytest.raises(SystemExit):
        cli.main(["login", "destroy", "--help"])
    assert "--yes" in capsys.readouterr().out


@pytest.mark.parametrize("verb", ["unlock", "init", "add", "edit"])
def test_the_passphrase_is_never_an_argument(verb):
    """No ``--passphrase VALUE``, no abbreviation that could become one."""
    for tail in (["--passphrase", "x"], ["--passphrase=x"], ["--passphrase-std"]):
        with pytest.raises(SystemExit) as stop:
            cli.main(["login", verb, *tail])
        assert stop.value.code == 2


def test_no_verb_reads_the_passphrase_from_the_environment(world, tmp_path):
    env = {**world.env, "VAULT_PASSPHRASE": PASSPHRASE, "PASSPHRASE": PASSPHRASE}
    world.lock()
    world.make_vault({"work": password_entry()})
    done = subprocess.run(
        [sys.executable, "-m", "stealth_chrome_devtools_mcp.cli", "login", "unlock"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=BOUND_S,
        env=env,
        check=False,
    )
    assert done.returncode != 0
    assert FLAG in done.stderr
