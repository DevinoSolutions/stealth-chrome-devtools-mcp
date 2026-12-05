"""T-24672 -- one unreadable browser process must not silently stop a sweep forever.

``clone_storage._profile_may_be_held`` asks ``browser_cmdline.unreadable_browsers``
as well as "does a browser hold this directory" (T-5968): the table is
machine-wide, so ONE browser-named process whose command line raises
``psutil.AccessDenied`` made EVERY directory read as maybe-held, and the cap
sweep, the stale-clone reaper and ``clone_trash.trash``'s re-check each skipped
their victim without a word. A process that is only unreadable for a moment (a
helper mid-start or mid-exit) therefore stopped the sweep for as long as it
lasted, and nothing said why.

What the change does, and what it must not do:

* a refusal is re-read ONCE after a short bounded pause; a process that is gone,
  or readable and on another profile, no longer blocks;
* a process STILL unreadable blocks exactly as before (not weakened);
* one INFO line per pid per sweep names the pid, the process and the directory;
* the sweep is bounded: at most ONE pause per sweep, however many directories;
* a held clone, the seeds, the fleet session and every named session are never
  taken, in any case, and their bytes are untouched.

Hermetic: a faked process table built with ``fakes.PsutilProc`` (psutil's own
exception constructors), temp session roots, no Chrome, no real process read.
Marked ``real_process_table`` so the suite-wide "the host has no unreadable
browser" stub (``conftest._the_host_has_no_unreadable_browser``) stays out.
"""

import hashlib
import os
import time
from pathlib import Path

import psutil
import pytest

from fakes import PsutilProc, psutil_process_iter
from stealth_chrome_devtools_mcp.embedded import (
    browser_cmdline,
    clone_stale,
    clone_storage,
    clone_trash,
    profile_lock,
    profile_seed,
)
from stealth_chrome_devtools_mcp.embedded.debug_logger import debug_logger
from stealth_chrome_devtools_mcp.embedded.process_cleanup import ProcessCleanup

pytestmark = pytest.mark.real_process_table

PID = 7001
NAME = "Google Chrome Helper"
PAUSE = browser_cmdline._REREAD_PAUSE_SECONDS
LOGIN = b"a signed-in cookie jar"
SECRET_ARG = "--proxy-server=user:hunter2@proxy.example:8080"


def _denied(pid=PID):
    return psutil.AccessDenied(pid, NAME)


def _gone(pid=PID):
    return psutil.NoSuchProcess(pid, NAME)


def _chrome(*script, pid=PID):
    return PsutilProc(NAME, pid=pid, cmdline_script=list(script))


def _mark(directory: Path, root: Path, *, disposable: bool, kind="default-seed"):
    (directory / "Default").mkdir(parents=True, exist_ok=True)
    (directory / "Default" / "Cookies").write_bytes(LOGIN)
    profile_seed.write_marker(
        directory,
        source=root,
        source_kind=kind,
        seeded_from="x",
        disposable=disposable,
    )


def _digest(directory: Path) -> dict[str, str]:
    """Every file under *directory* by relative path -> sha256, so "untouched" is
    byte identity and not the survival of one file."""
    return {
        str(path.relative_to(directory)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and path.name != profile_seed.MARKER_NAME
    }


class World:
    """A clone root with one idle disposable clone and every directory a sweep
    must never take, plus a process table the test scripts."""

    def __init__(self, root: Path, monkeypatch):
        self.root = root
        self.monkeypatch = monkeypatch
        self.pauses: list[float] = []
        self.lines: list[str] = []
        self.idle = self.clone("idle-clone")
        self.held = self.clone("held-clone")
        # Disposable markers on the reserved names are the WORST case: only the
        # name spares them.
        self.untouchable = [
            self.held,
            self.named("master", disposable=True),
            self.named("master-snapshot", disposable=True),
            self.named("fleet", disposable=False, kind="explicit-session"),
            self.named("work", disposable=False, kind="explicit-session"),
        ]
        self.before = {d.name: _digest(d) for d in self.untouchable}
        monkeypatch.setattr(
            clone_storage,
            "_profile_hold",
            lambda directory: (
                profile_lock.Hold(4242, "a live browser has it")
                if Path(directory).name == "held-clone"
                else None
            ),
        )
        monkeypatch.setattr(browser_cmdline, "sleep", self.pauses.append)
        for method in ("log_info", "log_warning"):
            monkeypatch.setattr(debug_logger, method, self._capture)
        self.table()

    def _capture(self, component, _method, message, *_a, **_k):
        if component == "browser_cmdline":
            self.lines.append(message)

    def clone(self, name):
        directory = self.root / name
        _mark(directory, self.root, disposable=True)
        return directory

    def named(self, name, *, disposable, kind="default-seed"):
        directory = self.root / name
        _mark(directory, self.root, disposable=disposable, kind=kind)
        return directory

    def table(self, *procs):
        self.monkeypatch.setattr(
            psutil, "process_iter", psutil_process_iter(list(procs))
        )

    def untouched(self) -> bool:
        return all(
            d.is_dir() and _digest(d) == self.before[d.name] for d in self.untouchable
        )

    def trashed(self, name) -> bool:
        return (clone_trash.trash_dir(self.root) / name).exists()

    def lines_about(self, pid):
        return [line for line in self.lines if f"pid {pid}" in line]


@pytest.fixture
def world(tmp_session_root, monkeypatch):
    clone_storage._clear_protected_clone_dirs()
    yield World(tmp_session_root["sessions"], monkeypatch)
    clone_storage._clear_protected_clone_dirs()


def _sweep(world) -> int:
    return clone_storage._enforce_clone_storage_cap_in(world.root, 1)


class TestATransientRefusalNoLongerBlocksTheSweep:
    @pytest.mark.parametrize(
        ("script", "why"),
        [
            pytest.param((_denied(), _gone()), "gone", id="gone-on-the-reread"),
            pytest.param(
                (
                    _denied(),
                    [NAME, "--user-data-dir=/somewhere/else", SECRET_ARG],
                ),
                "another profile",
                id="readable-on-another-profile",
            ),
        ],
    )
    def test_the_idle_clone_is_reclaimed_and_one_line_says_why(
        self, world, script, why
    ):
        world.table(_chrome(*script))

        removed = _sweep(world)

        assert removed == 1
        assert not world.idle.exists() and world.trashed("idle-clone")
        assert world.untouched()
        [line] = world.lines_about(PID)
        assert NAME in line and "idle-clone" in line and why in line
        assert "hunter2" not in line and "--user-data-dir" not in line
        assert world.pauses == [PAUSE]

    def test_the_reader_that_became_readable_on_the_directory_still_blocks(self, world):
        world.table(_chrome(_denied(), [NAME, f"--user-data-dir={world.idle}"]))

        assert _sweep(world) == 0

        assert world.idle.is_dir() and not world.trashed("idle-clone")
        assert world.untouched()
        [line] = world.lines_about(PID)
        assert "idle-clone" in line and "open" in line


class TestAProcessThatIsStillUnreadableBlocksExactlyAsBefore:
    @pytest.mark.parametrize(
        "script",
        [
            pytest.param((_denied(),), id="refused-again"),
            # Refused on every FIRST read, odd on every second one: the script
            # alternates because its last entry repeats (a process that answered
            # an empty argv for good would not be refused at the first read).
            pytest.param((_denied(), []) * 8, id="empty-argv-on-the-reread"),
            pytest.param(
                (_denied(), OSError("EIO")) * 8, id="other-error-on-the-reread"
            ),
        ],
    )
    def test_nothing_is_taken_and_one_line_names_the_pid(self, world, script):
        second = world.clone("idle-clone-2")
        world.table(_chrome(*script))

        assert _sweep(world) == 0

        assert world.idle.is_dir() and second.is_dir()
        assert not world.trashed("idle-clone") and not world.trashed("idle-clone-2")
        assert world.untouched()
        [line] = world.lines_about(PID)  # once per pid per sweep, not per directory
        assert NAME in line and "idle-clone" in line
        assert "cannot be read" in line
        assert world.pauses == [PAUSE]

    def test_each_pid_gets_its_own_single_line(self, world):
        world.table(_chrome(_denied(), pid=PID), _chrome(_denied(7002), pid=7002))

        _sweep(world)

        assert len(world.lines_about(PID)) == 1
        assert len(world.lines_about(7002)) == 1
        assert world.pauses == [PAUSE]  # one pause covers every refusal

    def test_a_second_sweep_says_it_again(self, world):
        world.table(_chrome(_denied()))

        _sweep(world)
        _sweep(world)

        assert len(world.lines_about(PID)) == 2


class TestTheSweepIsBounded:
    def test_one_pause_however_many_directories_and_checks(self, world):
        for index in range(5):
            world.clone(f"more-{index}")
        world.table(_chrome(_denied()))

        assert _sweep(world) == 0

        assert world.pauses == [PAUSE]
        assert len(world.lines_about(PID)) == 1

    def test_no_refusal_means_no_pause_and_no_line(self, world):
        world.table(PsutilProc("not-a-browser", pid=9, cmdline_script=[_denied()]))

        assert _sweep(world) == 1

        assert world.pauses == [] and world.lines == []

    def test_outside_a_sweep_each_question_pays_its_own_one_pause(self, world):
        world.table(_chrome(_denied()))

        assert clone_storage._profile_may_be_held(world.idle) is True
        assert clone_storage._profile_may_be_held(world.idle) is True

        assert world.pauses == [PAUSE, PAUSE]

    def test_a_caller_with_no_directory_gets_the_answer_it_always_got(self, world):
        world.table(_chrome(_denied(), _gone()))

        found = browser_cmdline.unreadable_browsers(
            ProcessCleanup._is_browser_process_name
        )

        assert found == (PID,)
        assert world.pauses == [] and world.lines == []


class TestEveryOtherDoorGetsTheSameAnswer:
    def test_the_trash_recheck_moves_a_transient_one_aside(self, world):
        world.table(_chrome(_denied(), _gone()))

        moved = clone_trash.trash(
            world.idle, world.root, clone_storage._profile_may_be_held
        )

        assert moved == clone_trash.trash_dir(world.root) / "idle-clone"
        assert len(world.lines_about(PID)) == 1

    def test_the_trash_recheck_leaves_it_where_it_was_while_unreadable(self, world):
        world.table(_chrome(_denied()))

        moved = clone_trash.trash(
            world.idle, world.root, clone_storage._profile_may_be_held
        )

        assert moved is None and world.idle.is_dir()
        assert len(world.lines_about(PID)) == 1

    def test_the_stale_reaper(self, world):
        stale = world.idle
        marker = stale / profile_seed.MARKER_NAME
        created = str(profile_seed.read_marker(stale)["created_at"])
        old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 9 * 3600))
        marker.write_text(
            marker.read_text(encoding="utf-8").replace(created, old), encoding="utf-8"
        )
        then = time.time() - 9 * 3600
        for path in (*stale.rglob("*"), stale):
            os.utime(path, (then, then))
        world.table(_chrome(_denied(), _gone()))

        moved = clone_stale.reap(
            world.root,
            clone_storage._clone_dir_is_protected,
            clone_storage._profile_may_be_held,
            clone_storage._spared(),
        )

        assert moved == 1 and world.trashed("idle-clone")
        assert world.untouched()
        assert len(world.lines_about(PID)) == 1

    @pytest.mark.parametrize(
        ("script", "answer"),
        [
            pytest.param((_denied(), _gone()), False, id="transient"),
            pytest.param((_denied(),), True, id="still-unreadable"),
        ],
    )
    def test_the_close_path_asks_about_its_own_directory(self, world, script, answer):
        world.table(_chrome(*script))
        cleanup = ProcessCleanup.__new__(ProcessCleanup)

        assert cleanup._browsers_unreadable(world.idle) is answer
        assert len(world.lines_about(PID)) == 1


class TestTheCleanupSweepsPayOnePauseToo:
    """``ProcessCleanup``'s two loops over directories (the startup sweep of stale
    temp profiles and the retry of deferred deletes) open the same scope."""

    @staticmethod
    def _cleanup():
        cleanup = ProcessCleanup.__new__(ProcessCleanup)
        cleanup.browser_processes = {}
        cleanup._get_active_browser_profile_dirs = lambda: set()
        cleanup.untrack_browser_process = lambda _instance_id: True
        cleanup.orphan_profile_max_age_seconds = 1
        return cleanup

    @pytest.mark.parametrize(
        ("script", "taken"),
        [
            pytest.param((_denied(), _gone()), 3, id="transient"),
            pytest.param((_denied(),), 0, id="still-unreadable"),
        ],
    )
    def test_the_deferred_retry(self, world, script, taken):
        cleanup = self._cleanup()
        names = [f"deferred-{index}" for index in range(3)]
        for name in names:
            world.clone(name)
            cleanup.browser_processes[name] = {
                "pid": None,
                "user_data_dir": str(world.root / name),
            }
        world.table(_chrome(*script))

        assert cleanup.cleanup_deferred_profiles() == taken

        assert [(world.root / name).exists() for name in names] == [taken == 0] * 3
        assert world.untouched()
        assert world.pauses == [PAUSE]
        assert len(world.lines_about(PID)) == 1

    @pytest.mark.parametrize(
        ("script", "taken"),
        [
            pytest.param((_denied(), _gone()), 3, id="transient"),
            pytest.param((_denied(),), 0, id="still-unreadable"),
        ],
    )
    def test_the_startup_sweep_of_temp_profiles(
        self, world, tmp_path, monkeypatch, script, taken
    ):
        temp = tmp_path / "temp"
        temp.mkdir()
        monkeypatch.setattr("tempfile.gettempdir", lambda: str(temp))
        cleanup = self._cleanup()
        stale = [temp / f"{cleanup.PROFILE_SWEEP_PREFIX}{index}" for index in range(3)]
        for directory in stale:
            _mark(directory, world.root, disposable=True)
            os.utime(directory, (1, 1))
        world.table(_chrome(*script))

        assert cleanup._sweep_orphaned_temp_profiles() == taken

        assert [directory.exists() for directory in stale] == [taken == 0] * 3
        assert world.untouched()
        assert world.pauses == [PAUSE]
        assert len(world.lines_about(PID)) == 1
