"""The sealed login tab is never armed (S2) and ignores service workers (S1) (T-22231).

Interception, hooks and header overrides are per tab. They never reached the sealed
tab only because no caller armed it; a future "arm every tab again" path would have
opened it silently. ``BrowserManager._arm_tracked_tab`` now refuses a tab the backend
opened for itself (``tab_open.is_internal``).
"""

from __future__ import annotations

import pytest

from fakes import FakeBrowser, FakeTab
from stealth_chrome_devtools_mcp.embedded import process_exit, tab_open
from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager
from stealth_chrome_devtools_mcp.embedded.dynamic_hook_system import (
    DynamicHookSystem,
)
from stealth_chrome_devtools_mcp.embedded.models import BrowserOptions

IID = "iid-sealed"


@pytest.fixture
def armed(monkeypatch):
    """A manager whose one armer is the hook system's, and an instance it tracks."""
    monkeypatch.setattr(process_exit, "browser_is_alive", lambda _browser: True)
    hooks = DynamicHookSystem()
    hooks._armed_tabs[IID] = {}  # the instance has registered, as at spawn
    manager = BrowserManager(tab_armers=(hooks.arm_tab,))
    browser = FakeBrowser(main_tab=FakeTab(target_id="T-main"))
    manager._instances[IID] = {"browser": browser, "options": BrowserOptions()}
    return manager, hooks, browser


async def test_a_caller_tab_is_armed_and_the_sealed_tab_never_is(armed):
    manager, hooks, browser = armed
    caller, sealed = FakeTab(target_id="T-caller"), FakeTab(target_id="T-sealed")
    tab_open.mark_internal(browser, sealed)

    await manager._arm_tracked_tab(IID, caller)
    await manager._arm_tracked_tab(IID, sealed)

    # the control: arming works, so the sealed tab's absence is the guard's doing
    assert set(hooks._armed_tabs[IID]) == {"T-caller"}
    assert caller.cdp_frames, "the caller's tab got its overrides and hooks"
    assert sealed.cdp_frames == []  # not one command: no override, no interception


async def test_arming_the_sealed_tab_again_later_still_does_nothing(armed):
    manager, hooks, browser = armed
    sealed = FakeTab(target_id="T-sealed")
    tab_open.mark_internal(browser, sealed)
    for _ in range(3):
        await manager._arm_tracked_tab(IID, sealed)
    assert "T-sealed" not in hooks._armed_tabs[IID]
    assert sealed.cdp_frames == []


async def test_the_sealed_tab_is_told_to_bypass_service_workers_network_first():
    """Review S1, the hermetic half (the real-Chrome half is
    test_login_flow.py::test_the_sealed_tab_ignores_the_sites_own_service_worker):
    the bypass only holds once Network is enabled, so the two go in that order."""
    tab = FakeTab(target_id="T-sealed")
    await tab_open.bypass_service_workers(tab)
    sent = [(f["method"], f.get("params")) for f in tab.cdp_frames]
    assert sent == [
        ("Network.enable", sent[0][1]),
        ("Network.setBypassServiceWorker", {"bypass": True}),
    ]
