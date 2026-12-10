"""T-26615: every browser this backend drives is watched for a captcha from the
moment it is usable, with no tool call, and the watching is cheap while idle.

The defect (measured on the live backend, 2.1.7x, Chrome 158): after
``spawn_browser`` + ``navigate`` to a Turnstile page ``get_captcha_status`` said
``active: false`` and nothing was clicked; only ``enable_captcha_auto_click``
started the monitor. Detection and click were fine. Nothing started the watcher.

Hermetic (``tests/fakes.py``; the real Chrome halves are
``tests/test_captcha_integration.py`` and ``tests/test_e2e_captcha_autowatch.py``):

* **Started where an instance becomes usable.** A spawn, a startup re-attach and a
  held-profile re-attach each register the instance in ``BrowserManager._instances``
  and nowhere else; the opt-out setting and a disabled ``captcha`` section start
  nothing; ``disable_captcha_auto_click`` stays off.

The cost and the late widget are ``tests/test_captcha_idle_watch.py``'s.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from fakes import FakeBrowser, FakeTab
from stealth_chrome_devtools_mcp.embedded import (
    browser_connect,
    browser_manager,
    browser_reattach,
    captcha_autostart,
    captcha_clicker,
    cdp_attach,
    login_persistence,
    process_exit,
    tab_open,
    tool_registry,
    window_sizing,
)
from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager
from stealth_chrome_devtools_mcp.embedded.captcha_clicker import (
    FIRST_CLICK_AGE,
    RETRY_AFTER,
    CaptchaMonitor,
)
from stealth_chrome_devtools_mcp.embedded.models import BrowserOptions
from stealth_chrome_devtools_mcp.embedded.process_cleanup import process_cleanup
from stealth_chrome_devtools_mcp.settings import Settings, get_settings
from test_captcha_clicker import (
    CaptchaTab,
    manager_with,
)

IID = "iid-26615"
CHROME_PID = 7777
SPAWN_BOUND = 5.0


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    """No waiting on the clock unless a test asks for it."""
    for kind in FIRST_CLICK_AGE:
        monkeypatch.setitem(FIRST_CLICK_AGE, kind, 0.0)
        monkeypatch.setitem(RETRY_AFTER, kind, 60.0)


@pytest.fixture()
def monitor():
    fresh = CaptchaMonitor(interval=0.01)
    yield fresh
    for instance_id in list(fresh._monitors):
        fresh.cleanup(instance_id)


@pytest.fixture()
def autostart_on(monkeypatch):
    """The product's default, made explicit: a developer's own environment may set
    the opt-out, and a node about the automatic start must not depend on it."""
    monkeypatch.delenv("STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK", raising=False)
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture()
def opted_out(monkeypatch):
    monkeypatch.setenv("STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK", "1")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _no_monitor_left_behind():
    yield
    for instance_id in list(captcha_clicker.monitor._monitors):
        captcha_clicker.monitor.cleanup(instance_id)


# ---------------------------------------------------------------------------
# The setting
# ---------------------------------------------------------------------------


class TestTheOptOutIsDeclared:
    def test_it_is_a_setting_that_is_off_by_default(self, monkeypatch):
        monkeypatch.delenv("STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK", raising=False)
        assert Settings(_env_file=None).no_captcha_auto_click is False

    def test_the_env_var_turns_it_on(self, monkeypatch):
        monkeypatch.setenv("STEALTH_MCP_NO_CAPTCHA_AUTO_CLICK", "1")
        assert Settings(_env_file=None).no_captcha_auto_click is True


# ---------------------------------------------------------------------------
# What starts the watcher
# ---------------------------------------------------------------------------


class TestAutostart:
    async def test_a_usable_instance_is_watched(self, monitor, autostart_on):
        assert captcha_autostart.autostart("i1", manager_with(CaptchaTab()), monitor)
        assert monitor.status("i1")["active"] is True
        assert monitor.status("i1")["interval"] == monitor._default_interval

    async def test_the_opt_out_starts_nothing(self, monitor, opted_out):
        assert (
            captcha_autostart.autostart("i1", manager_with(CaptchaTab()), monitor)
            is False
        )
        assert monitor.status("i1")["active"] is False

    async def test_a_disabled_captcha_section_starts_nothing(
        self, monitor, autostart_on, monkeypatch
    ):
        monkeypatch.setattr(tool_registry, "DISABLED_SECTIONS", {"captcha"})
        assert (
            captcha_autostart.autostart("i1", manager_with(CaptchaTab()), monitor)
            is False
        )
        assert monitor.status("i1")["active"] is False

    async def test_an_instance_already_watched_is_left_as_it_is(
        self, monitor, autostart_on
    ):
        """An explicit ``enable_captcha_auto_click`` interval is not undone."""
        manager = manager_with(CaptchaTab())
        monitor.start("i1", manager, 2.0)
        first = monitor._monitors["i1"]
        assert captcha_autostart.autostart("i1", manager, monitor) is False
        assert monitor._monitors["i1"] is first
        assert monitor.status("i1")["interval"] == 2.0

    async def test_a_start_that_raises_is_logged_not_raised(
        self, monitor, autostart_on, monkeypatch
    ):
        def refuse(*args, **kwargs):
            raise RuntimeError("no loop")

        monkeypatch.setattr(monitor, "start", refuse)
        assert (
            captcha_autostart.autostart("i1", manager_with(CaptchaTab()), monitor)
            is False
        )

    def test_the_section_name_is_the_one_the_tools_register_under(self):
        from stealth_chrome_devtools_mcp.embedded.tool_sections import captcha

        assert captcha.SECTION == captcha_clicker.SECTION == "captcha"


@pytest.fixture
def launched(monkeypatch) -> FakeBrowser:
    """A browser for the REAL ``spawn_browser``; only what needs a real Chrome is
    stubbed (the shape of ``test_session_restore_off_the_spawn_path``)."""
    monkeypatch.setattr(process_cleanup, "track_browser_process", lambda *a, **kw: None)

    async def no_measure(tab, options):
        return {"actual": None}

    async def no_reconcile(tab, executable):
        return None

    async def no_hooks(self, tab, instance_id):
        return True

    async def never(*_args, **_kwargs):
        await asyncio.Event().wait()

    main = FakeTab(target_id="T-main")
    browser = FakeBrowser(main_tab=main)

    async def launch(self, *args, **kwargs):
        return browser

    async def first_page(_browser):
        return main

    monkeypatch.setattr(window_sizing, "apply_and_measure", no_measure)
    monkeypatch.setattr(
        browser_manager, "reconcile_launched_browser_version", no_reconcile
    )
    monkeypatch.setattr(
        BrowserManager, "_resolve_launch_args", lambda *a, **k: ([], "chrome", [])
    )
    monkeypatch.setattr(BrowserManager, "_launch_browser", launch)
    monkeypatch.setattr(BrowserManager, "_setup_dynamic_hooks", no_hooks)
    monkeypatch.setattr(browser_connect, "first_page", first_page)
    monkeypatch.setattr(process_exit, "browser_is_alive", lambda _browser: True)
    monkeypatch.setattr(tab_open, "open_tab", never)
    monkeypatch.setattr(login_persistence, "start_session_restore", lambda *a: None)
    return browser


class TestASpawnIsWatched:
    @pytest.mark.parametrize(
        "options",
        [
            pytest.param(BrowserOptions(), id="unnamed"),
            pytest.param(BrowserOptions(auto_clone=False), id="named"),
        ],
    )
    async def test_with_no_tool_call(self, launched, autostart_on, options, tmp_path):
        if options.auto_clone is False:
            options = options.model_copy(update={"user_data_dir": str(tmp_path)})
        manager = BrowserManager()
        await asyncio.wait_for(
            manager.spawn_browser(options, instance_id=IID), SPAWN_BOUND
        )
        status = captcha_clicker.monitor.status(IID)
        assert status["active"] is True
        assert status["interval"] == captcha_clicker.DEFAULT_INTERVAL

    async def test_the_opt_out_spawns_an_unwatched_browser(
        self, launched, opted_out, tmp_path
    ):
        await asyncio.wait_for(
            BrowserManager().spawn_browser(BrowserOptions(), instance_id=IID),
            SPAWN_BOUND,
        )
        assert captcha_clicker.monitor.status(IID)["active"] is False

    async def test_a_spawn_that_fails_is_not_watched(self, launched, autostart_on):
        async def refuse(self, *args, **kwargs):
            raise RuntimeError("no Chrome")

        with patch.object(BrowserManager, "_launch_browser", refuse):
            with pytest.raises(Exception, match="no Chrome"):
                await BrowserManager().spawn_browser(BrowserOptions(), instance_id=IID)
        assert captcha_clicker.monitor.status(IID)["active"] is False

    async def test_a_failing_start_does_not_fail_the_spawn(
        self, launched, autostart_on, monkeypatch
    ):
        """The watcher is a convenience: whatever its start does, a browser that
        launched is handed back."""

        def refuse(self, *args, **kwargs):
            raise RuntimeError("no loop")

        monkeypatch.setattr(CaptchaMonitor, "start", refuse)
        manager = BrowserManager()
        await asyncio.wait_for(
            manager.spawn_browser(BrowserOptions(), instance_id=IID), SPAWN_BOUND
        )
        assert IID in manager._instances


@pytest.fixture
def closable(monkeypatch):
    """What ``close_instance`` needs a real Chrome for, answered by doubles; the
    order of its phases is recorded in ``steps``."""
    steps: list[tuple[str, bool]] = []

    async def graceful(instance_id, browser):
        steps.append(("graceful_close", captcha_clicker.monitor.status(IID)["active"]))

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(process_exit, "graceful_close", graceful)
    monkeypatch.setattr(process_exit, "settle", nothing)
    monkeypatch.setattr(login_persistence, "settle_session_restore", nothing)
    monkeypatch.setattr(BrowserManager, "_end_browser", nothing)
    return steps


class TestClosingAnInstanceStopsItsWatcher:
    async def test_close_instance_forgets_it(self, launched, autostart_on, closable):
        manager = BrowserManager()
        await asyncio.wait_for(
            manager.spawn_browser(BrowserOptions(), instance_id=IID), SPAWN_BOUND
        )
        assert captcha_clicker.monitor.status(IID)["active"] is True
        assert await manager.close_instance(IID) is True
        assert captcha_clicker.monitor.status(IID)["active"] is False

    async def test_it_is_stopped_before_the_browser_is_closed(
        self, launched, autostart_on, closable
    ):
        """A scan in flight sends through its tab, and a tab whose socket is gone
        RECONNECTS: a watcher that outlives the close talks to a dying Chrome."""
        manager = BrowserManager()
        await asyncio.wait_for(
            manager.spawn_browser(BrowserOptions(), instance_id=IID), SPAWN_BOUND
        )
        await manager.close_instance(IID)
        assert closable == [("graceful_close", False)]


class TestTheWatcherReadsWithoutSideEffect:
    async def test_a_liveness_miss_during_a_sweep_discards_nothing(
        self, launched, autostart_on, monkeypatch
    ):
        """``get_instance`` probes the process and DISCARDS the instance on a miss
        (for a re-attached browser a pid read that fails once is a miss): the
        watcher sweeps several times a second and must not be the thing that
        decides a browser is dead."""
        monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01)
        manager = BrowserManager()
        await asyncio.wait_for(
            manager.spawn_browser(BrowserOptions(), instance_id=IID), SPAWN_BOUND
        )
        sweeps = []
        real = captcha_clicker.monitor._scan_tabs

        async def counted(*args):
            sweeps.append(1)
            return await real(*args)

        monkeypatch.setattr(captcha_clicker.monitor, "_scan_tabs", counted)
        captcha_clicker.monitor.start(IID, manager, 0.01)
        monkeypatch.setattr(process_exit, "browser_is_alive", lambda _browser: False)
        for _ in range(200):
            if len(sweeps) >= 3:
                break
            await asyncio.sleep(0.01)
        assert len(sweeps) >= 3
        assert IID in manager._instances
        assert captcha_clicker.monitor.status(IID)["active"] is True

    async def test_an_instance_that_is_gone_still_ends_the_loop(
        self, launched, autostart_on, monkeypatch
    ):
        monkeypatch.setattr(captcha_clicker, "COLD_TICK", 0.01)
        manager = BrowserManager()
        await asyncio.wait_for(
            manager.spawn_browser(BrowserOptions(), instance_id=IID), SPAWN_BOUND
        )
        captcha_clicker.monitor.start(IID, manager, 0.01)
        manager._instances.pop(IID)
        for _ in range(200):
            if not captcha_clicker.monitor.status(IID)["active"]:
                break
            await asyncio.sleep(0.01)
        assert captcha_clicker.monitor.status(IID)["active"] is False


class TestDisableStaysOffForTheProfile:
    """``disable_captcha_auto_click`` outlives the browser's process within this
    backend: a health relaunch closes the instance and spawns it again under the
    same id and profile, and that is the same browser to whoever disabled it."""

    @pytest.fixture
    def wired(self, launched, autostart_on, closable, patched_server, tmp_path):
        manager = BrowserManager()
        server = patched_server(browser_manager=manager)
        options = BrowserOptions(auto_clone=False, user_data_dir=str(tmp_path))
        yield manager, server, options

    async def _spawn(self, manager, options):
        await asyncio.wait_for(
            manager.spawn_browser(options, instance_id=IID), SPAWN_BOUND
        )

    async def test_a_relaunch_under_the_same_id_stays_unwatched(self, wired, call_tool):
        manager, server, options = wired
        await self._spawn(manager, options)
        await call_tool(server, "disable_captcha_auto_click", instance_id=IID)
        await manager.close_instance(IID)  # what the health relaunch does
        await self._spawn(manager, options)
        assert captcha_clicker.monitor.status(IID)["active"] is False

    async def test_enable_turns_it_back_on_for_the_next_relaunch_too(
        self, wired, call_tool
    ):
        manager, server, options = wired
        await self._spawn(manager, options)
        await call_tool(server, "disable_captcha_auto_click", instance_id=IID)
        await call_tool(server, "enable_captcha_auto_click", instance_id=IID)
        await manager.close_instance(IID)
        await self._spawn(manager, options)
        assert captcha_clicker.monitor.status(IID)["active"] is True

    async def test_another_profile_is_unaffected(self, wired, call_tool, tmp_path):
        manager, server, options = wired
        await self._spawn(manager, options)
        await call_tool(server, "disable_captcha_auto_click", instance_id=IID)
        other = options.model_copy(update={"user_data_dir": str(tmp_path / "other")})
        await asyncio.wait_for(
            manager.spawn_browser(other, instance_id="another"), SPAWN_BOUND
        )
        assert captcha_clicker.monitor.status("another")["active"] is True

    async def test_a_disposable_clone_keeps_no_opt_out(self, wired, call_tool):
        """Round 2, N5. A clone directory is named from the client's session seed and
        reused when free, so the next ``spawn_browser()`` can land on the same one:
        a disable that outlived its browser would leave an unrelated browser
        unwatched. Only a profile the caller NAMED (``on_persistent_profile``,
        which a heal or relaunch brings back) keeps the opt-out."""
        manager, server, options = wired
        clone = options.model_copy(update={"auto_clone": True})
        await self._spawn(manager, clone)
        await call_tool(server, "disable_captcha_auto_click", instance_id=IID)
        assert captcha_clicker.monitor.status(IID)["active"] is False
        await manager.close_instance(IID)
        await self._spawn(manager, clone)
        assert captcha_clicker.monitor.status(IID)["active"] is True


def _adoptable(instance_id="i-kept"):
    return browser_reattach.Adoptable(
        instance_id=instance_id, pid=CHROME_PID, user_data_dir="C:/p", port=9223
    )


def _cleanup_double(tmp_path):
    double = MagicMock()
    double.pid_file = tmp_path / "browser_pids.json"
    double._owner_backend_alive.return_value = False
    return double


class TestAReattachedBrowserIsWatched:
    """Both ways back to a browser a dead backend left running (F-888): the
    startup pass over the record, and a client naming a held profile (F-950)."""

    async def test_the_startup_pass(self, autostart_on, tmp_path):
        manager = BrowserManager()
        browser = FakeBrowser(alive=True, pid=CHROME_PID, main_tab=FakeTab())
        with (
            patch.object(cdp_attach, "config_for", return_value=SimpleNamespace()),
            patch.object(cdp_attach, "attach", return_value=browser),
            patch.object(
                browser_reattach,
                "adoptable_for",
                return_value=browser_reattach.Classified(
                    adoptable={"i-kept": _adoptable()}, unclassifiable=set()
                ),
            ),
        ):
            adopted = await browser_reattach.run(manager, _cleanup_double(tmp_path))
        assert adopted == ["i-kept"]
        assert captcha_clicker.monitor.status("i-kept")["active"] is True

    async def test_the_held_profile_path(self, autostart_on, tmp_path):
        manager = BrowserManager()
        browser = FakeBrowser(alive=None, pid=CHROME_PID, main_tab=FakeTab())
        with (
            patch.object(
                browser_reattach, "held_by", return_value=_adoptable("i-held")
            ),
            patch.object(cdp_attach, "config_for", return_value=SimpleNamespace()),
            patch.object(cdp_attach, "attach", return_value=browser),
        ):
            held = await browser_reattach.adopt_held_profile(
                manager, _cleanup_double(tmp_path), "C:/p"
            )
        assert held.instance_id == "i-held"
        assert captcha_clicker.monitor.status("i-held")["active"] is True

    async def test_the_opt_out_adopts_an_unwatched_browser(self, opted_out, tmp_path):
        manager = BrowserManager()
        browser = FakeBrowser(alive=None, pid=CHROME_PID, main_tab=FakeTab())
        with (
            patch.object(
                browser_reattach, "held_by", return_value=_adoptable("i-held")
            ),
            patch.object(cdp_attach, "config_for", return_value=SimpleNamespace()),
            patch.object(cdp_attach, "attach", return_value=browser),
        ):
            await browser_reattach.adopt_held_profile(
                manager, _cleanup_double(tmp_path), "C:/p"
            )
        assert captcha_clicker.monitor.status("i-held")["active"] is False


# ---------------------------------------------------------------------------
# The three tools, now that the watcher is already on
# ---------------------------------------------------------------------------


class TestTheToolsOnAWatchedInstance:
    @pytest.fixture
    def wired(self, patched_server, monkeypatch, autostart_on):
        fresh = CaptchaMonitor(interval=0.01)
        monkeypatch.setattr(captcha_clicker, "monitor", fresh)
        tab = CaptchaTab()
        server = patched_server(browser_manager=manager_with(tab))
        yield server, fresh, tab
        fresh.cleanup("i1")

    async def test_status_is_active_before_anyone_enabled_it(self, wired, call_tool):
        server, fresh, _ = wired
        captcha_autostart.autostart("i1", rt_manager(server), fresh)
        status = await call_tool(server, "get_captcha_status", instance_id="i1")
        assert status["active"] is True
        assert status["interval_seconds"] == fresh._default_interval

    async def test_disable_stays_off_until_enabled_again(self, wired, call_tool):
        server, fresh, tab = wired
        captcha_autostart.autostart("i1", rt_manager(server), fresh)
        disabled = await call_tool(
            server, "disable_captcha_auto_click", instance_id="i1"
        )
        assert disabled == {"enabled": False, "instance_id": "i1"}
        sweeps = tab.methods().count("Page.getFrameTree")
        await asyncio.sleep(0.2)
        assert tab.methods().count("Page.getFrameTree") == sweeps
        status = await call_tool(server, "get_captcha_status", instance_id="i1")
        assert status["active"] is False

        enabled = await call_tool(
            server, "enable_captcha_auto_click", instance_id="i1", interval_seconds=0.5
        )
        assert enabled["interval_seconds"] == 0.5
        status = await call_tool(server, "get_captcha_status", instance_id="i1")
        assert (status["active"], status["interval_seconds"]) == (True, 0.5)


def rt_manager(server):
    """The manager the tools under test were wired to."""
    from stealth_chrome_devtools_mcp.embedded import tool_runtime

    return tool_runtime.browser_manager
