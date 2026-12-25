"""``stealthy login ...`` with stdin on the null device never waits and never invents a terminal.

On Windows ``sys.stdin.isatty()`` is True for ``NUL`` (a character device), so a command
run with ``stdin=subprocess.DEVNULL`` (what an agent's subprocess tool commonly gives) believed a
person was there to type, and ``login init`` / ``unlock`` / ``add`` sat for ever on the console. The one
answer is ``secret_prompt.has_terminal`` (on Windows it also needs a real console). Every
run here has a hard timeout, so a hang is a clean FAILURE and never a stuck suite.
"""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from vault_helpers import password_entry
from vault_world import World

BOUND_S = 60  # the refusal itself is about a second; the rest is a loaded machine
USER = "shopper@example.test"
NO_TERMINAL = "no terminal"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    made = World(tmp_path_factory.mktemp("devnull"))
    made.make_vault({"work": password_entry()})
    made.start_backend()
    try:
        yield made
    finally:
        made.stop_backend()


def _run(world, *argv):
    """``(code, stdout, stderr, seconds)`` of ``stealthy login ...`` with stdin on the null device."""
    started = time.monotonic()
    try:
        done = subprocess.run(
            [sys.executable, "-m", "stealth_chrome_devtools_mcp.cli", "login", *argv],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=BOUND_S,
            env=world.env,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(
            f"`login {' '.join(argv)}` with stdin on the null device did not end in {BOUND_S}s"
        )
    return done.returncode, done.stdout, done.stderr, time.monotonic() - started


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


@pytest.mark.parametrize(
    "argv",
    [
        ("init",),
        ("unlock",),
        ("add", "shop.example", "--user", USER),
        ("add", "shop.example", "--user", USER, "--password-stdin"),
        ("edit", "work", "--password-stdin"),
        ("list",),
    ],
    ids=lambda argv: " ".join(argv),
)
def test_a_locked_vault_with_stdin_on_the_null_device_refuses_and_does_not_hang(
    locked, argv
):
    code, out, err, _took = _run(locked, *argv)
    assert code != 0, (out, err)
    assert "terminal" in err or "--password-stdin" in err, err
    assert "shop" not in locked.entries()


def test_unlock_and_init_say_no_terminal_not_a_pipe_only(world):
    for verb in ("init", "unlock"):
        code, _out, err, _t = _run(world, verb)
        assert code != 0
        assert "terminal" in err, err


def test_add_with_a_password_flag_and_an_empty_stdin_names_the_missing_password(
    unlocked,
):
    code, out, err, _t = _run(
        unlocked, "add", "shop.example", "--user", USER, "--password-stdin"
    )
    assert code != 0, (out, err)
    assert "no password" in err, err
    assert "shop" not in unlocked.entries()  # an empty password was NOT stored


def test_list_works_on_an_unlocked_vault_with_stdin_on_the_null_device(unlocked):
    code, out, err, _t = _run(unlocked, "list")
    assert code == 0, err
    assert "work" in out


def test_has_terminal_is_false_for_the_null_device():
    code = (
        "import sys; from stealth_chrome_devtools_mcp import secret_prompt; "
        "print(secret_prompt.has_terminal())"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=BOUND_S,
        check=False,
    )
    assert done.stdout.strip() == "False", done.stderr
