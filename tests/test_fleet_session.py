"""F-952 -- the shared ``fleet`` session.

The claims, each pinned because each is a place a shared browser's login could
be lost or a caller could be told something false:

1. **It is persistent**, as a named session already is: never deleted by
   close, never selected by the storage sweep, never reaped by the F-888
   pass. Pinned at the functions that could break it, not by a role word.
2. **It is restored FIRST** and a failed attach to it does NOT reap it,
   while the same failure on any other profile still does (F-888 unchanged).
3. **Asking for it while it runs HERE returns that instance** with
   ``already_running``, never a walked ``fleet-2`` and never a clone; and an
   unnamed spawn is still never handed it.
4. **A clone or a new session seeded from it** takes its LIVE cookies when this
   backend drives it, is refused by name when something else does, and reports
   ``seeded_from`` truthfully. ``STEALTH_MCP_SEED_SESSION`` makes it the default
   source and is off unless set.
   F-939 (only the source rotates Google cookies): the guard follows
   ``auto_clone`` (``profile_role == "clone"``), and since F-952 also
   ``guard_rotation``, which a NEW named session whose jar came from a LIVE
   hand-off carries (its creation launch, and later launches via the clone
   marker's ``seeded_via``). The fleet itself resolves to ``explicit`` and is
   free to rotate; ``TestARotationGuardForNamedSessionsSeededLive`` pins both.
   Open: a session later signed in to Google afresh stays guarded.
5. **A running browser can become the fleet session**: ``session="fleet",
   seed_from=<name>`` -- including a walked auto-clone name.
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from fakes import FakeBrowser, FakeBrowserManager, FakeTab, held_profile
from stealth_chrome_devtools_mcp.embedded import (
    browser_reattach,
    cdp_attach,
    clone_storage,
    desktop_launch,
    fleet_session,
    google_rotation_guard,
    profile_seed,
    profile_source,
    session_lease,
)
from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager
from stealth_chrome_devtools_mcp.embedded.models import BrowserInstance, BrowserOptions
from stealth_chrome_devtools_mcp.embedded.process_cleanup import ProcessCleanup
from stealth_chrome_devtools_mcp.embedded.tool_errors import ToolError
from stealth_chrome_devtools_mcp.embedded.tool_sections import browser_management
from stealth_chrome_devtools_mcp.settings import get_settings

LOGIN = b"fleet-login-cookie-jar"
COOKIE_JAR = "Default/Network/Cookies"
CHROME_PID = 7777
PORT = 51234


def _driving(*profiles: Path):
    def driven(profile: Path) -> bool:
        return any(profile_seed.same_dir(profile, known) for known in profiles)

    return driven


async def _selection(
    *, session=None, seed_from=None, driven=profile_source.NOTHING_DRIVEN
) -> dict:
    """What a spawn resolves to, composed as ``spawn_browser`` does."""
    landed = clone_storage.require_allowed_user_data_dir(None, session)
    seed = clone_storage.require_allowed_seed_from(seed_from, landed, driven=driven)
    selection = await clone_storage.resolve_profile_selection(
        landed, seed_from=seed, driven=driven
    )
    live = {k: v for k, v in selection.items() if k == clone_storage.LIVE_SEED_KEY}
    return {**clone_storage._public_profile_selection(selection), **live}


async def _fleet(dirs: dict) -> Path:
    """Create the fleet session and put a login in it."""
    await _selection(session=fleet_session.FLEET_SESSION)
    directory = dirs["sessions"] / fleet_session.FLEET_SESSION
    jar = directory / COOKIE_JAR
    jar.parent.mkdir(parents=True, exist_ok=True)
    jar.write_bytes(LOGIN)
    return directory


def _record(profile: Path, instance_id="i-fleet") -> browser_reattach.Adoptable:
    return browser_reattach.Adoptable(
        instance_id=instance_id, pid=CHROME_PID, user_data_dir=str(profile), port=PORT
    )


class TestItIsAPersistentNamedSession:
    async def test_it_is_created_as_a_named_persistent_profile(self, tmp_session_root):
        selection = await _selection(session="fleet")

        directory = Path(selection["user_data_dir"])
        assert directory == tmp_session_root["sessions"] / "fleet"
        assert profile_seed.is_named(directory)
        assert not profile_seed.is_auto(directory)
        assert selection["profile_role"] == "explicit"
        assert selection["seeded_from"] == profile_seed.DEFAULT_SESSION

    async def test_close_does_not_delete_it(self, tmp_session_root, tmp_path):
        fleet = await _fleet(tmp_session_root)
        pc = ProcessCleanup.__new__(ProcessCleanup)
        pc.pid_file = tmp_path / "browser_pids.json"
        pc.tracked_pids = set()
        pc.browser_processes = {}
        entry = {
            "pid": CHROME_PID,
            "user_data_dir": str(fleet),
            "uses_custom_data_dir": True,
            "auto_clone": False,
        }

        assert pc._cleanup_profile_for_metadata("i-fleet", entry) is False
        assert (fleet / COOKIE_JAR).read_bytes() == LOGIN

    async def test_the_storage_sweep_never_deletes_it(self, tmp_session_root):
        fleet = await _fleet(tmp_session_root)

        clone_storage._enforce_clone_storage_cap_in(
            tmp_session_root["sessions"], 1, "test"
        )

        assert (fleet / COOKIE_JAR).read_bytes() == LOGIN

    async def test_a_recorded_fleet_browser_is_adoptable(self, tmp_session_root):
        fleet = await _fleet(tmp_session_root)
        entry = {
            "pid": CHROME_PID,
            "create_time": 1.0,
            "user_data_dir": str(fleet),
            "uses_custom_data_dir": True,
            "auto_clone": False,
            "cdp_port": PORT,
            "timestamp": 0,
            "owner_pid": 9001,
            "owner_create_time": 1.0,
        }

        found = browser_reattach.adoptable(
            {"i-fleet": entry},
            owner_alive=lambda *_: False,
            browser_alive=lambda *_: True,
        ).adoptable

        assert set(found) == {"i-fleet"}


class TestRestoredFirstAndNeverReaped:
    @pytest.fixture
    def manager(self):
        return BrowserManager()

    @pytest.fixture
    def cleanup(self, tmp_path):
        double = MagicMock()
        double.pid_file = tmp_path / "browser_pids.json"
        double._owner_backend_alive.return_value = False
        return double

    async def test_the_fleet_entry_is_attached_before_the_others(
        self, tmp_session_root, manager, cleanup
    ):
        fleet = await _fleet(tmp_session_root)
        other = tmp_session_root["sessions"] / "other"
        attached: list[str] = []

        async def fake_adopt_one(_manager, _cleanup, candidate):
            attached.append(candidate.instance_id)
            return candidate.instance_id

        # `other` is recorded BEFORE the fleet entry, so recorded order and
        # restore order disagree.
        adoptable = {
            "i-other": _record(other, "i-other"),
            "i-fleet": _record(fleet, "i-fleet"),
        }
        with (
            patch.object(
                browser_reattach,
                "adoptable_for",
                return_value=browser_reattach.Classified(
                    adoptable=adoptable, unclassifiable=set()
                ),
            ),
            patch.object(browser_reattach, "_adopt_one", fake_adopt_one),
        ):
            adopted = await browser_reattach.run(manager, cleanup)

        assert attached == ["i-fleet", "i-other"]
        assert adopted == ["i-fleet", "i-other"]

    async def test_a_failed_attach_to_the_fleet_does_not_reap_it(
        self, tmp_session_root, manager, cleanup
    ):
        fleet = await _fleet(tmp_session_root)
        with (
            patch.object(cdp_attach, "config_for", return_value=SimpleNamespace()),
            patch.object(
                cdp_attach, "attach", side_effect=ConnectionRefusedError("no")
            ),
            patch.object(
                browser_reattach,
                "adoptable_for",
                return_value=browser_reattach.Classified(
                    adoptable={"i-fleet": _record(fleet)}, unclassifiable=set()
                ),
            ),
            patch.object(browser_reattach, "reap_recorded") as reap,
        ):
            adopted = await browser_reattach.run(manager, cleanup)

        assert adopted == []
        assert reap.call_count == 0, "the fleet browser was killed for one bad attach"
        cleanup._drop_recorded.assert_not_called()

    async def test_any_other_profile_still_takes_the_reap(
        self, tmp_session_root, manager, cleanup
    ):
        """The contrast that keeps the exemption from being a regression: F-888's
        remedy for a browser it cannot attach to is unchanged for everyone else."""
        other = tmp_session_root["sessions"] / "other"
        with (
            patch.object(cdp_attach, "config_for", return_value=SimpleNamespace()),
            patch.object(
                cdp_attach, "attach", side_effect=ConnectionRefusedError("no")
            ),
            patch.object(
                browser_reattach,
                "adoptable_for",
                return_value=browser_reattach.Classified(
                    adoptable={"i-other": _record(other, "i-other")},
                    unclassifiable=set(),
                ),
            ),
            patch.object(browser_reattach, "reap_recorded") as reap,
        ):
            await browser_reattach.run(manager, cleanup)

        assert reap.call_count == 1
        cleanup._drop_recorded.assert_called_once_with({"i-other"})

    async def test_the_fleet_comes_back_with_its_recorded_instance_id(
        self, tmp_session_root, manager, cleanup
    ):
        fleet = await _fleet(tmp_session_root)
        browser = FakeBrowser(alive=True, pid=CHROME_PID, main_tab=FakeTab())
        with (
            patch.object(cdp_attach, "config_for", return_value=SimpleNamespace()),
            patch.object(cdp_attach, "attach", return_value=browser),
            patch.object(
                browser_reattach,
                "adoptable_for",
                return_value=browser_reattach.Classified(
                    adoptable={"i-fleet": _record(fleet)}, unclassifiable=set()
                ),
            ),
        ):
            await browser_reattach.run(manager, cleanup)

        listed = await manager.list_instances()
        assert [i.instance_id for i in listed] == ["i-fleet"]


class TestAskingForItWhileItRunsHere:
    def _manager(self, profile: Path) -> BrowserManager:
        manager = BrowserManager()
        manager._instances["i-fleet"] = {
            "browser": FakeBrowser(alive=True),
            "instance": BrowserInstance(instance_id="i-fleet"),
            "options": SimpleNamespace(user_data_dir=str(profile)),
        }
        return manager

    async def _spawn(
        self,
        call_tool,
        patched_server,
        monkeypatch,
        manager,
        fleet,
        headless=True,
        stored_diagnostics=None,
        **kwargs,
    ):
        resolved: list = []

        def fake_held_by(user_data_dir, **_k):
            # Only the fleet's directory has a browser on it.
            if profile_seed.same_dir(Path(user_data_dir), fleet):
                return _record(fleet)
            return None

        async def fake_resolve(user_data_dir, **_):
            resolved.append(user_data_dir)
            return {
                "user_data_dir": "/a-fresh-copy",
                "profile_role": "clone",
                "clone_source": None,
            }

        async def fake_launch(_options):
            return SimpleNamespace(
                instance_id="i-new", state="active", headless=True, viewport={}
            )

        async def no_tab(_instance_id):
            return None

        async def diagnostics(_instance_id):
            return stored_diagnostics if stored_diagnostics is not None else {}

        async def fake_adopted(instance_id, _block_resources):
            return {"instance_id": instance_id, "reattached": True, "headless": True}

        monkeypatch.setattr(browser_reattach, "held_by", fake_held_by)
        monkeypatch.setattr(clone_storage, "resolve_profile_selection", fake_resolve)
        if stored_diagnostics is None:
            monkeypatch.setattr(
                browser_management, "_adopted_instance_record", fake_adopted
            )
        monkeypatch.setattr(manager, "spawn_browser", fake_launch)
        monkeypatch.setattr(manager, "get_tab", no_tab)
        monkeypatch.setattr(manager, "get_spawn_diagnostics", diagnostics)
        srv = patched_server(browser_manager=manager)
        answer = await call_tool(
            srv, "spawn_browser", headless=headless, sandbox=False, **kwargs
        )
        return answer, resolved

    async def test_it_returns_the_running_instance_with_a_marker(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        fleet = await _fleet(tmp_session_root)
        session_lease.reset()

        answer, resolved = await self._spawn(
            call_tool,
            patched_server,
            monkeypatch,
            self._manager(fleet),
            fleet,
            session="fleet",
        )

        assert answer["instance_id"] == "i-fleet"
        assert answer["already_running"] is True
        assert answer["session_lock"] == {
            "session": "fleet",
            "locked": False,
            "queue_length": 0,
            "waiting": [],
        }
        assert resolved == [], "the resolver walked or cloned instead of reusing"
        assert not (tmp_session_root["sessions"] / "fleet-2").exists()

    async def test_the_marker_carries_the_lock_holder(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        fleet = await _fleet(tmp_session_root)
        session_lease.reset()
        await session_lease.acquire("fleet", "agent-a", 60, 0)

        answer, _ = await self._spawn(
            call_tool,
            patched_server,
            monkeypatch,
            self._manager(fleet),
            fleet,
            session="fleet",
        )
        session_lease.reset()

        assert answer["session_lock"]["holder"] == "agent-a"

    async def test_an_unnamed_spawn_is_never_handed_it(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        fleet = await _fleet(tmp_session_root)

        answer, resolved = await self._spawn(
            call_tool,
            patched_server,
            monkeypatch,
            self._manager(fleet),
            fleet,
        )

        assert answer["instance_id"] == "i-new"
        assert "already_running" not in answer
        assert resolved == [None]

    async def test_a_headed_ask_that_got_a_headless_browser_is_told_so(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        """`headless=False` is the tool default, so a bare call must report it
        too: the running browser is invisible and the caller wanted a window.

        The premise is a backend that CAN show a window (the fleet was re-attached
        headless, the caller asks headed). It is stated, not inherited: on a
        DISPLAY-less Linux cell F-808's host guard refused the headed ask before the
        running fleet was ever looked at, so this pin was red there and green on
        Windows and macOS (PR #201, run 37881284432)."""
        monkeypatch.setattr(desktop_launch, "can_deliver_headed_window", lambda: True)
        fleet = await _fleet(tmp_session_root)
        session_lease.reset()

        answer, _ = await self._spawn(
            call_tool,
            patched_server,
            monkeypatch,
            self._manager(fleet),
            fleet,
            headless=False,
            session="fleet",
        )

        mismatch = answer["headless_mismatch"]
        assert mismatch["requested_headless"] is False
        assert mismatch["actual_headless"] is True
        assert "headed" in mismatch["warning"] and "headless" in mismatch["warning"]

    async def test_a_matching_headless_state_adds_nothing(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        fleet = await _fleet(tmp_session_root)
        session_lease.reset()

        answer, _ = await self._spawn(
            call_tool,
            patched_server,
            monkeypatch,
            self._manager(fleet),
            fleet,
            session="fleet",
        )

        assert "headless_mismatch" not in answer

    def test_a_session_that_was_not_running_has_no_marker(self):
        assert fleet_session.reuse_answer(False, "/anywhere/fleet") == {}

    async def test_the_reuse_answer_does_not_claim_it_created_the_session(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        """F-958. The diagnostics a running browser keeps are the ones its
        CREATING spawn wrote, ``warning`` included, and the reuse answer
        replays them: a second Claude session was told "Named session
        created" about a directory nothing had created."""
        fleet = await _fleet(tmp_session_root)
        session_lease.reset()
        stored = {
            "profile_selection": {
                "user_data_dir": str(fleet),
                "warning": "Named session created — it is NOT auto-cleaned "
                "and persists on disk. Only pass session when the user "
                "explicitly asks to keep a login.",
            }
        }
        before = json.loads(json.dumps(stored))

        answer, _ = await self._spawn(
            call_tool,
            patched_server,
            monkeypatch,
            self._manager(fleet),
            fleet,
            session="fleet",
            stored_diagnostics=stored,
        )
        session_lease.reset()

        warning = answer["spawn_diagnostics"]["profile_selection"]["warning"]
        assert answer["already_running"] is True
        assert not warning.startswith("Named session created")
        assert "already existed" in warning and "NOT auto-cleaned" in warning
        assert stored == before, "the reuse rewrote the running browser's own record"


class TestSeedingFromIt:
    async def test_a_new_session_takes_the_live_jar_when_we_drive_it(
        self, tmp_session_root
    ):
        fleet = await _fleet(tmp_session_root)
        held_profile(fleet)

        selection = await _selection(
            session="job-a", seed_from="fleet", driven=_driving(fleet)
        )

        assert selection[clone_storage.LIVE_SEED_KEY] == str(fleet)
        assert selection["handed_over_from"] == "fleet"
        assert selection["seeded_from"] == "fleet"
        assert (Path(selection["user_data_dir"]) / COOKIE_JAR).read_bytes() == LOGIN

    async def test_a_new_session_is_a_persistent_one_not_a_disposable_clone(
        self, tmp_session_root
    ):
        fleet = await _fleet(tmp_session_root)
        held_profile(fleet)

        selection = await _selection(
            session="job-a", seed_from="fleet", driven=_driving(fleet)
        )

        created = Path(selection["user_data_dir"])
        assert profile_seed.is_named(created)
        marker = json.loads(
            (created / ".stealth_chrome_devtools_mcp_clone.json").read_text("utf-8")
        )
        assert marker["seeded_from"] == "fleet"

    async def test_a_fleet_held_by_a_browser_we_do_not_drive_is_refused_by_name(
        self, tmp_session_root
    ):
        fleet = await _fleet(tmp_session_root)
        held_profile(fleet)

        with pytest.raises(ToolError, match="fleet"):
            await _selection(session="job-a", seed_from="fleet")

        assert not (tmp_session_root["sessions"] / "job-a").exists()


class TestAdoptingARunningBrowserAsTheFleet:
    async def test_a_running_named_session_becomes_the_fleet(self, tmp_session_root):
        work = tmp_session_root["sessions"] / "work"
        await _selection(session="work")
        (work / COOKIE_JAR).parent.mkdir(parents=True, exist_ok=True)
        (work / COOKIE_JAR).write_bytes(LOGIN)
        held_profile(work)

        selection = await _selection(
            session="fleet", seed_from="work", driven=_driving(work)
        )

        assert selection["seeded_from"] == "work"
        assert selection[clone_storage.LIVE_SEED_KEY] == str(work)
        assert (Path(selection["user_data_dir"]) / COOKIE_JAR).read_bytes() == LOGIN
        assert profile_seed.is_named(Path(selection["user_data_dir"]))

    async def test_a_walked_clone_name_is_an_accepted_source(self, tmp_session_root):
        """``upup-b9be57135713-84488-27`` is what an agent's running browser is
        called after a walk: a directory under the sessions root, so a NAME
        ``seed_from`` accepts. Pinned because the alternative -- refusing it --
        would leave the one browser a human has logged in to unadoptable."""
        master = tmp_session_root["master"]
        held_profile(master)
        walked = await _selection(driven=_driving(master))
        clone = Path(walked["user_data_dir"])
        assert clone.parent == tmp_session_root["sessions"]
        assert profile_seed.is_auto(clone)
        (clone / COOKIE_JAR).parent.mkdir(parents=True, exist_ok=True)
        (clone / COOKIE_JAR).write_bytes(LOGIN)
        held_profile(clone)

        selection = await _selection(
            session="fleet", seed_from=clone.name, driven=_driving(clone)
        )

        fleet = Path(selection["user_data_dir"])
        assert selection["seeded_from"] == clone.name
        assert (fleet / COOKIE_JAR).read_bytes() == LOGIN
        assert profile_seed.is_named(fleet)
        assert not profile_seed.is_auto(fleet)

    async def test_a_clone_driven_by_another_backend_is_refused_by_name(
        self, tmp_session_root
    ):
        master = tmp_session_root["master"]
        held_profile(master)
        walked = await _selection(driven=_driving(master))
        clone = Path(walked["user_data_dir"])
        held_profile(clone)

        with pytest.raises(ToolError, match=clone.name):
            await _selection(session="fleet", seed_from=clone.name)

        assert not (tmp_session_root["sessions"] / "fleet").exists()


class TestTheDefaultSeedSetting:
    @pytest.fixture
    def seeded_by_fleet(self, monkeypatch):
        monkeypatch.setenv("STEALTH_MCP_SEED_SESSION", "fleet")
        get_settings.cache_clear()
        yield
        get_settings.cache_clear()

    async def test_it_is_off_by_default(self, tmp_session_root):
        assert get_settings().seed_session == ""
        selection = await _selection(session="plain")
        assert selection["seeded_from"] == profile_seed.DEFAULT_SESSION

    async def test_a_new_named_session_is_copied_from_it(
        self, tmp_session_root, seeded_by_fleet
    ):
        fleet = tmp_session_root["sessions"] / "fleet"
        # Created while the setting is on: it is the configured session itself,
        # so it bootstraps from the snapshot instead of from itself.
        await _selection(session="fleet")
        (fleet / COOKIE_JAR).parent.mkdir(parents=True, exist_ok=True)
        (fleet / COOKIE_JAR).write_bytes(LOGIN)

        selection = await _selection(session="job-b")

        assert selection["seeded_from"] == "fleet"
        assert (Path(selection["user_data_dir"]) / COOKIE_JAR).read_bytes() == LOGIN

    async def test_the_configured_session_bootstraps_from_the_snapshot(
        self, tmp_session_root, seeded_by_fleet
    ):
        selection = await _selection(session="fleet")

        assert selection["seeded_from"] == profile_seed.DEFAULT_SESSION

    async def test_a_caller_seed_from_wins(self, tmp_session_root, seeded_by_fleet):
        await _selection(session="fleet")
        work = await _selection(session="work")
        assert work["seeded_from"] == "fleet"

        selection = await _selection(session="job-c", seed_from="work")

        assert selection["seeded_from"] == "work"

    async def test_a_missing_source_is_refused_naming_the_setting(
        self, tmp_session_root, seeded_by_fleet
    ):
        with pytest.raises(ToolError, match="STEALTH_MCP_SEED_SESSION"):
            await _selection(session="job-d")

        assert not (tmp_session_root["sessions"] / "job-d").exists()

    async def test_an_unnamed_spawn_on_a_free_shared_profile_is_unaffected(
        self, tmp_session_root, seeded_by_fleet
    ):
        """A setting that names a session that does not exist cannot break the
        common spawn: it falls back to the snapshot and says why.

        SOFT GOLDEN UPDATED for F-966: this node's premise was that the unnamed
        spawn OPENED the shared profile, so the setting was never consulted. It is
        a clone now, so the setting IS consulted, and the guarantee under test —
        the spawn still succeeds — holds through ``clone_seed``'s fallback."""
        selection = await _selection()

        assert selection["profile_role"] == "clone"
        assert "does not exist" in selection["seed_warning"]

    async def test_a_new_clone_is_copied_from_it_with_its_live_jar(
        self, tmp_session_root, seeded_by_fleet
    ):
        fleet = tmp_session_root["sessions"] / "fleet"
        await _selection(session="fleet")
        (fleet / COOKIE_JAR).parent.mkdir(parents=True, exist_ok=True)
        (fleet / COOKIE_JAR).write_bytes(LOGIN)
        master = tmp_session_root["master"]
        held_profile(master)
        held_profile(fleet)

        selection = await _selection(driven=_driving(master, fleet))

        clone = Path(selection["user_data_dir"])
        assert selection["profile_role"] == "clone"
        assert (clone / COOKIE_JAR).read_bytes() == LOGIN
        assert selection[clone_storage.LIVE_SEED_KEY] == str(fleet), (
            "the jar must come from the fleet, not from the master that was "
            "held when the clone was made"
        )

    @pytest.mark.parametrize("attempt", [0, 1], ids=["retry", "final"])
    async def test_a_retry_clone_is_seeded_from_it_not_from_the_snapshot(
        self, tmp_session_root, seeded_by_fleet, attempt
    ):
        """A spawn that failed once re-clones through the fallback. Without the
        setting honoured there it would quietly copy master-snapshot: a second
        way to seed, and a clone that has none of the fleet's login."""
        fleet = tmp_session_root["sessions"] / "fleet"
        await _selection(session="fleet")
        (fleet / COOKIE_JAR).parent.mkdir(parents=True, exist_ok=True)
        (fleet / COOKIE_JAR).write_bytes(LOGIN)
        previous = await clone_storage.resolve_profile_selection(None)

        retry = await clone_storage._fallback_profile_selection(previous, attempt)

        assert retry is not None
        clone = Path(retry["user_data_dir"])
        assert clone != Path(previous["user_data_dir"])
        assert (clone / COOKIE_JAR).read_bytes() == LOGIN
        assert profile_seed.provenance(clone)["seeded_from"] == "fleet"

    async def test_an_unnamed_clone_falls_back_when_the_seed_is_held_by_a_stranger(
        self, tmp_session_root, seeded_by_fleet
    ):
        """It asked for no particular profile, so it must not fail; it gets the
        snapshot and the answer says why the configured session was not used."""
        fleet = tmp_session_root["sessions"] / "fleet"
        await _selection(session="fleet")
        (fleet / COOKIE_JAR).parent.mkdir(parents=True, exist_ok=True)
        (fleet / COOKIE_JAR).write_bytes(LOGIN)
        master = tmp_session_root["master"]
        held_profile(master)
        held_profile(fleet)

        selection = await _selection(driven=_driving(master))

        clone = Path(selection["user_data_dir"])
        assert selection["profile_role"] == "clone"
        assert not (clone / COOKIE_JAR).exists() or (
            (clone / COOKIE_JAR).read_bytes() != LOGIN
        )
        warning = selection["seed_warning"]
        assert "STEALTH_MCP_SEED_SESSION" in warning
        assert "snapshot" in warning and "fleet" in warning

    async def test_an_unnamed_clone_falls_back_when_the_seed_is_gone(
        self, tmp_session_root, seeded_by_fleet
    ):
        forced = await clone_storage.resolve_profile_selection(None)
        assert "does not exist" in forced["seed_warning"]
        assert forced["profile_role"] == "clone"

    async def test_a_new_named_session_under_the_setting_still_refuses_by_name(
        self, tmp_session_root, seeded_by_fleet
    ):
        fleet = tmp_session_root["sessions"] / "fleet"
        await _selection(session="fleet")
        held_profile(fleet)

        with pytest.raises(ToolError, match="fleet"):
            await _selection(session="job-e")

        assert not (tmp_session_root["sessions"] / "job-e").exists()

    @pytest.mark.parametrize("snapshot", [True, False], ids=["snapshot", "none"])
    async def test_a_retry_never_replaces_the_original_error_with_the_seeds(
        self, tmp_session_root, seeded_by_fleet, snapshot
    ):
        """The seed session is gone: the fallback must neither raise the
        setting's ToolError over the spawn error that caused the retry, nor
        fail to retry because of it."""
        previous = {
            "profile_role": "clone",
            "user_data_dir": str(tmp_session_root["sessions"] / "gone"),
        }
        if not snapshot:
            import shutil

            shutil.rmtree(clone_storage.master_snapshot_dir(), ignore_errors=True)

        retry = await clone_storage._fallback_profile_selection(previous, 0)

        # With no snapshot either it is a seedless clone (T-11911), not None.
        assert retry is not None
        assert "does not exist" in retry["seed_warning"]

    def test_the_warning_reaches_the_top_level_of_the_answer(self):
        merged = fleet_session.seed_warning(
            {"seed_warning": "the seed was not used"},
            {"seed_warning": "cookies were not carried"},
            {},
        )

        assert merged == {
            "seed_warning": "the seed was not used cookies were not carried"
        }
        assert fleet_session.seed_warning({}, {}) == {}

    def test_the_setting_is_a_name_not_a_path(self, monkeypatch, tmp_session_root):
        monkeypatch.setenv("STEALTH_MCP_SEED_SESSION", os.fspath(Path("/x/y")))
        get_settings.cache_clear()
        try:
            with pytest.raises(ToolError, match="NAME"):
                fleet_session.default_seed(None, None)
        finally:
            get_settings.cache_clear()


class TestARotationGuardForNamedSessionsSeededLive:
    """F-939 for named sessions: a NEW named session whose jar was handed over
    from a LIVE browser holds a second copy of that browser's Google chain, so
    its launch is guarded -- the first one and every later one."""

    async def _live_named(self, tmp_session_root) -> dict:
        fleet = await _fleet(tmp_session_root)
        held_profile(fleet)
        landed = clone_storage.require_allowed_user_data_dir(None, "job-g")
        return await clone_storage.resolve_profile_selection(
            landed, seed_from="fleet", driven=_driving(fleet)
        )

    async def test_the_creation_launch_is_guarded(self, tmp_session_root):
        selection = await self._live_named(tmp_session_root)

        assert selection["profile_role"] == "explicit"
        assert fleet_session.guards_rotation(selection) is True

    async def test_the_source_itself_is_not(self, tmp_session_root):
        await _fleet(tmp_session_root)
        selection = await clone_storage.resolve_profile_selection(
            clone_storage.require_allowed_user_data_dir(None, "fleet")
        )

        assert fleet_session.guards_rotation(selection) is False

    async def test_a_session_copied_from_a_closed_source_is_not(self, tmp_session_root):
        await _fleet(tmp_session_root)
        selection = await clone_storage.resolve_profile_selection(
            clone_storage.require_allowed_user_data_dir(None, "job-h"),
            seed_from="fleet",
        )

        assert fleet_session.guards_rotation(selection) is False

    async def test_a_relaunch_is_guarded_from_the_marker(self, tmp_session_root):
        selection = await self._live_named(tmp_session_root)
        created = Path(selection["user_data_dir"])
        fleet_session.record_live_seed(selection, {"seeded_via": "cdp-cookies"})
        assert (
            json.loads((created / profile_seed.MARKER_NAME).read_text("utf-8"))[
                "seeded_via"
            ]
            == "cdp-cookies"
        )

        relaunch = {"profile_role": "explicit", "user_data_dir": str(created)}

        assert fleet_session.guards_rotation(relaunch) is True

    async def test_a_failed_handoff_stamps_nothing(self, tmp_session_root):
        selection = await self._live_named(tmp_session_root)
        created = Path(selection["user_data_dir"])

        fleet_session.record_live_seed(
            selection, {"seeded_via": "copy", "cookie_handoff_error": "X"}
        )

        assert "seeded_via" not in profile_seed.read_marker(created)
        relaunch = {"profile_role": "explicit", "user_data_dir": str(created)}
        assert fleet_session.guards_rotation(relaunch) is False

    async def test_the_spawn_hands_the_manager_the_flag(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        selection = await self._live_named(tmp_session_root)
        seen: list = []

        async def fake_resolve(*_a, **_k):
            return selection

        async def fake_launch(options):
            seen.append(options)
            raise RuntimeError("stop after the options are built")

        manager = BrowserManager()
        monkeypatch.setattr(clone_storage, "resolve_profile_selection", fake_resolve)
        monkeypatch.setattr(manager, "spawn_browser", fake_launch)
        srv = patched_server(browser_manager=manager)

        with pytest.raises(ToolError):
            await call_tool(
                srv,
                "spawn_browser",
                headless=True,
                sandbox=False,
                session="job-g2",
            )

        assert seen and seen[0].guard_rotation is True
        assert seen[0].auto_clone is False, "the session must stay persistent"

    async def test_the_manager_arms_it_without_making_it_disposable(
        self, monkeypatch, tmp_path
    ):
        from test_google_rotation_guard import TestTheSpawnArmsClonesOnly as Arms

        armed: list = []

        async def fake_arm(browser, *args, **_kw):
            armed.append(browser)

        monkeypatch.setattr(google_rotation_guard, "arm", fake_arm)
        options = BrowserOptions(user_data_dir=str(tmp_path), guard_rotation=True)

        browser = await Arms()._post_launch_with(options, monkeypatch)

        assert armed == [browser]


class TestTheNamedSessionWarningTellsTheTruth:
    """F-958. ``profile_selection.warning`` says "Named session created" only
    when THIS spawn made the directory; a session that was already on disk is
    reopened, and saying otherwise sends a caller hunting for a duplicate."""

    def _manager(self) -> "FakeBrowserManager":
        return FakeBrowserManager(
            spawn_instance=SimpleNamespace(
                instance_id="i1",
                state="active",
                headless=True,
                viewport={"width": 800, "height": 600},
            ),
            spawn_diagnostics={},
        )

    async def _warning(self, call_tool, patched_server, monkeypatch, session):
        monkeypatch.setattr(browser_reattach, "held_by", lambda *_a, **_k: None)
        answer = await call_tool(
            patched_server(browser_manager=self._manager()),
            "spawn_browser",
            headless=True,
            sandbox=False,
            session=session,
        )
        return answer["spawn_diagnostics"]["profile_selection"]["warning"]

    async def test_a_session_this_spawn_makes_is_called_created(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        warning = await self._warning(
            call_tool, patched_server, monkeypatch, "brand-new"
        )

        assert warning.startswith("Named session created")
        assert "NOT auto-cleaned" in warning

    async def test_a_session_already_on_disk_is_not_called_created(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        await _selection(session="kept")

        warning = await self._warning(call_tool, patched_server, monkeypatch, "kept")

        assert not warning.startswith("Named session created")
        assert "already existed" in warning
        assert "NOT auto-cleaned" in warning


class TestASiblingBackendsFleetIsRefusedWhole:
    """F-958, the other half of "the fleet survives across sessions".

    A caller on THIS backend is handed the running fleet; a caller on a
    DIFFERENT backend (another version, another identity) cannot be, because no
    connection of ours reaches that browser. It is refused BY NAME at the tool,
    and the refusal is all that happens: the browser keeps running, its login
    stays in its directory, and nothing is launched, killed or copied beside it.
    """

    async def test_the_tool_refuses_and_touches_nothing(
        self, call_tool, patched_server, monkeypatch, tmp_session_root
    ):
        fleet = await _fleet(tmp_session_root)
        held_profile(fleet)
        before = sorted(p.name for p in tmp_session_root["sessions"].iterdir())
        killed: list = []
        monkeypatch.setattr(os, "kill", lambda *a, **_k: killed.append(a))
        monkeypatch.setattr(
            browser_reattach,
            "held_by",
            lambda *_a, **_k: (_ for _ in ()).throw(
                browser_reattach.Refused("a sibling backend owns it")
            ),
        )
        manager = FakeBrowserManager(
            spawn_instance=SimpleNamespace(
                instance_id="i-new", state="active", headless=True, viewport={}
            )
        )

        with pytest.raises(ToolError, match="fleet") as refusal:
            await call_tool(
                patched_server(browser_manager=manager),
                "spawn_browser",
                headless=True,
                sandbox=False,
                session="fleet",
            )

        assert "a sibling backend owns it" in str(refusal.value)
        assert manager.spawn_calls == [], "a browser was launched beside the held one"
        # ``os.kill(pid, 0)`` is POSIX's "is it alive?" probe and delivers
        # nothing; the hold check makes it there (Windows asks another way).
        signalled = [args for args in killed if args[1:] != (0,)]
        assert signalled == [], "the holder was signalled"
        assert (fleet / COOKIE_JAR).read_bytes() == LOGIN, "the login was touched"
        after = sorted(p.name for p in tmp_session_root["sessions"].iterdir())
        assert after == before, "a copy or a walked fleet-2 was left on disk"
