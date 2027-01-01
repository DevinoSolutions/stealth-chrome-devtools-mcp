"""Every stdin read of ``stealthy login`` is bounded, and none of it needs a terminal.

Reported from a laptop: ``login add ... --password-stdin`` never returned over SSH to the
Windows desktop and left ``python.exe`` behind. Windows OpenSSH gives a command a pipe for
stdin that nobody closes, so a read that waits for a line END or for end of input waits for
ever. The contract pinned here, in a real process against a real backend:

* the password is the FIRST line of stdin; it is read as soon as it is there, whether or not
  the pipe is ever closed;
* a pipe that stays open and silent ends the command with a clear error and a non-zero
  exit, within the bound, and nothing is stored or changed;
* a command without a terminal never falls into the hidden prompt (the console's own
  password read, which does not read the pipe at all);
* the same holds for ``list`` and ``edit`` on a vault the backend holds unlocked: they need
  no passphrase, no terminal, and a stdin that is closed, on the null device, or an open pipe.

Every run has a hard timeout, so a hang is a FAILED node and never a stuck suite.
"""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from vault_helpers import password_entry
from vault_world import World

BOUND_S = 60
#: the bound a run is given in place of the product's 30 s, so a silent pipe costs seconds
SHORT_S = 3
USER = "shopper@example.test"
SECRET = "Gr33n-Tea&Honey-marker"

_WRAPPER = (
    "import sys; from stealth_chrome_devtools_mcp import secret_prompt, cli; "
    f"secret_prompt.STDIN_TIMEOUT_S = {SHORT_S}; "
    "sys.argv = ['stealthy', 'login', *sys.argv[1:]]; sys.exit(cli.main())"
)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(tmp_path_factory.mktemp("stdin_bounded"))
    made.make_vault({"work": password_entry()})
    made.start_backend()
    try:
        yield made
    finally:
        made.stop_backend()


@pytest.fixture
def unlocked(world):
    world.lock()
    world.make_vault({"work": password_entry()})
    world.unlock()
    return world


class _Run:
    """A ``login`` process whose output goes to files, so ``communicate`` (which closes
    stdin first) is never what ends its wait: an OPEN pipe stays open until it is over."""

    def __init__(self, world, argv, stdin, tmp_path):
        self.argv = argv
        self.out_path = tmp_path / "out.txt"
        self.err_path = tmp_path / "err.txt"
        self._out = self.out_path.open("w", encoding="utf-8")
        self._err = self.err_path.open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            [sys.executable, "-c", _WRAPPER, *argv],
            stdin=stdin,
            stdout=self._out,
            stderr=self._err,
            text=True,
            env=world.env,
        )

    def finish(self):
        """``(code, stdout, stderr, seconds)``; a command that does not end is a failure
        (and is stopped here: it is the one process this test started)."""
        started = time.monotonic()
        try:
            self.process.wait(timeout=BOUND_S)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=30)
            self._close()
            pytest.fail(f"`login {' '.join(self.argv)}` did not end in {BOUND_S}s")
        took = time.monotonic() - started
        self._close()
        return (
            self.process.returncode,
            self.out_path.read_text(encoding="utf-8"),
            self.err_path.read_text(encoding="utf-8"),
            took,
        )

    def _close(self):
        for handle in (self._out, self._err):
            handle.close()
        stdin = self.process.stdin
        if stdin is not None and not stdin.closed:
            try:
                stdin.close()
            except OSError:
                pass


def _run_on_open_pipe(world, argv, tmp_path, written=""):
    """Run ``login ARGV`` with a stdin pipe that gets *written* and is then left OPEN
    (as Windows OpenSSH leaves it) until the command is over."""
    run = _Run(world, argv, subprocess.PIPE, tmp_path)
    if written:
        run.process.stdin.write(written)
        run.process.stdin.flush()
    return run.finish()


def _run_on_closed_pipe(world, argv, tmp_path, written):
    run = _Run(world, argv, subprocess.PIPE, tmp_path)
    run.process.stdin.write(written)
    run.process.stdin.close()
    return run.finish()


def _run_on_devnull(world, argv, tmp_path):
    return _Run(world, argv, subprocess.DEVNULL, tmp_path).finish()


ADD = ("add", "shop.example", "--user", USER, "--password-stdin")
EDIT = ("edit", "work", "--password-stdin")


def test_add_reads_the_first_line_of_a_pipe_that_is_never_closed(unlocked, tmp_path):
    code, out, err, _took = _run_on_open_pipe(unlocked, ADD, tmp_path, f"{SECRET}\n")
    assert code == 0, (out, err)
    assert unlocked.entries()["shop"]["password"] == SECRET
    assert SECRET not in out + err


def test_add_with_a_silent_open_pipe_times_out_with_a_clear_error(unlocked, tmp_path):
    code, out, err, took = _run_on_open_pipe(unlocked, ADD, tmp_path)
    assert code != 0, (out, err)
    assert "stdin" in err and "password" in err, err
    assert took < BOUND_S
    assert "shop" not in unlocked.entries()


def test_add_with_a_line_that_never_ends_times_out(unlocked, tmp_path):
    code, out, err, _took = _run_on_open_pipe(unlocked, ADD, tmp_path, SECRET)
    assert code != 0, (out, err)
    assert "stdin" in err, err
    assert SECRET not in out + err
    assert "shop" not in unlocked.entries()


def test_add_takes_a_last_line_with_no_newline_when_the_pipe_is_closed(
    unlocked, tmp_path
):
    code, out, err, _took = _run_on_closed_pipe(unlocked, ADD, tmp_path, SECRET)
    assert code == 0, (out, err)
    assert unlocked.entries()["shop"]["password"] == SECRET


def test_add_with_a_crlf_line_stores_the_password_without_its_line_end(
    unlocked, tmp_path
):
    code, out, err, _took = _run_on_open_pipe(
        unlocked, ADD, tmp_path, f"{SECRET}\r\nignored\r\n"
    )
    assert code == 0, (out, err)
    assert unlocked.entries()["shop"]["password"] == SECRET


def test_add_on_the_null_device_names_the_missing_password(unlocked, tmp_path):
    code, out, err, _took = _run_on_devnull(unlocked, ADD, tmp_path)
    assert code != 0, (out, err)
    assert "no password" in err, err
    assert "shop" not in unlocked.entries()


def test_edit_reads_a_password_from_an_open_pipe_without_the_passphrase(
    unlocked, tmp_path
):
    code, out, err, _took = _run_on_open_pipe(unlocked, EDIT, tmp_path, f"{SECRET}\n")
    assert code == 0, (out, err)
    assert unlocked.entries()["work"]["password"] == SECRET
    assert "passphrase" not in err


def test_edit_with_a_silent_open_pipe_times_out_and_changes_nothing(unlocked, tmp_path):
    before = unlocked.entries()["work"]["password"]
    code, out, err, _took = _run_on_open_pipe(unlocked, EDIT, tmp_path)
    assert code != 0, (out, err)
    assert "stdin" in err, err
    assert unlocked.entries()["work"]["password"] == before


def test_edit_on_the_null_device_refuses_and_does_not_hang(unlocked, tmp_path):
    code, out, err, _took = _run_on_devnull(unlocked, EDIT, tmp_path)
    assert code != 0, (out, err)
    assert "no password" in err, err


@pytest.mark.parametrize("stdin", ["open", "devnull"])
def test_list_on_an_unlocked_vault_needs_neither_a_terminal_nor_a_closed_stdin(
    unlocked, tmp_path, stdin
):
    run = _run_on_open_pipe if stdin == "open" else _run_on_devnull
    code, out, err, _took = run(unlocked, ("list",), tmp_path)
    assert code == 0, (out, err)
    assert "work" in out
    assert "passphrase" not in err


@pytest.mark.parametrize("stdin", ["open", "devnull"])
def test_without_the_password_flag_no_terminal_means_a_refusal_not_a_prompt(
    unlocked, tmp_path, stdin
):
    run = _run_on_open_pipe if stdin == "open" else _run_on_devnull
    code, out, err, _took = run(
        unlocked, ("add", "shop.example", "--user", USER), tmp_path
    )
    assert code != 0, (out, err)
    assert "--password-stdin" in err, err
    assert "shop" not in unlocked.entries()


def test_a_silent_stdin_is_given_a_bound_of_a_few_tens_of_seconds():
    from stealth_chrome_devtools_mcp import secret_prompt

    assert 1 <= secret_prompt.STDIN_TIMEOUT_S <= 120
