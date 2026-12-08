"""A tab the seal kept is dropped when Chrome says it is gone, never before (T-25399).

``login_seal`` keeps a target sealed after a login when the backend could not close
it (``keep``, ``end(..., unclosed=)``, ``seal_popup``). Until T-25399 nothing removed
such an entry: ``release`` had one caller (a popup, once its own close was confirmed),
so ``any_sealing()`` stayed true until the backend restarted and every tool call paid
for it. Now the guard's ``targetDestroyed`` handler releases the target, and a closed
instance drops what it had kept.

The invariant these tests pin from both sides: the seal is never lifted while the tab
is open (an event for another target, a changed address, a close that was only tried
do not lift it), and it is lifted once Chrome says the target is destroyed.

Hermetic: a fake DevTools endpoint and fakes for the browser manager; no Chrome. The
real-Chrome walk of the cancel that starts all this is ``test_login_flow``'s
``test_a_tab_kept_after_a_cancelled_arming_is_released_when_chrome_closes_it``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
    login_flow,
    login_seal,
    tab_open,
)
from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager
from stealth_chrome_devtools_mcp.embedded.models import BrowserInstance, BrowserState
from test_close_instance_offload import _make_fake_browser
from test_debug_port_guard import FakeEndpoint, _wait_until
from vault_helpers import reset, sealed_state

A, B = "inst-a", "inst-b"
KEPT, OTHER = "T-KEPT", "T-OTHER"
PORT = 54321


@pytest.fixture(autouse=True)
def _clean_seal():
    reset()
    yield
    reset()


@pytest.fixture
async def endpoint():
    fake = FakeEndpoint()
    await fake.start()
    yield fake
    await fake.stop()


async def _guard(endpoint):
    guard = debug_port_guard._Guard(endpoint.url, PORT)
    await guard.start()
    return guard


def _destroyed(target):
    return ("Target.targetDestroyed", {"targetId": target})


# ------------------------------------------------------------ the unit


def test_release_drops_a_kept_tab_and_the_seal_goes_down():
    login_seal.keep(A, KEPT)
    assert login_seal.is_sealed(A, KEPT)
    assert login_seal.any_sealing()
    login_seal.release(KEPT)
    assert not login_seal.is_sealed(A, KEPT)
    assert not login_seal.any_sealing(), sealed_state()


def test_release_of_another_target_leaves_a_kept_tab_sealed():
    login_seal.keep(A, KEPT)
    login_seal.release(OTHER)
    assert login_seal.is_sealed(A, KEPT)
    assert login_seal.any_sealing()


def test_release_takes_only_the_target_it_names_in_every_instance():
    login_seal.keep(A, KEPT)
    login_seal.keep(A, OTHER)
    login_seal.keep(B, "T-B")
    login_seal.release(KEPT)
    assert not login_seal.is_sealed(A, KEPT)
    assert login_seal.is_sealed(A, OTHER)
    assert login_seal.is_sealed(B, "T-B")


def test_a_tab_the_login_could_not_close_is_released_like_a_kept_one():
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.end(A, unclosed=KEPT)
    assert login_seal.any_sealing()
    login_seal.release(KEPT)
    assert not login_seal.any_sealing(), sealed_state()


def test_release_drops_the_internal_and_webui_marks_of_a_gone_target():
    login_seal.mark_internal(KEPT, True)
    login_seal._webui.add(KEPT)  # mark_webui marks only while a vault exists
    login_seal.release(KEPT)
    assert KEPT not in login_seal._internal
    assert KEPT not in login_seal._webui


def test_release_instance_drops_what_that_instance_kept_and_no_other():
    login_seal.keep(A, KEPT)
    login_seal.keep(B, OTHER)
    login_seal.release_instance(A)
    assert not login_seal.is_sealed(A, KEPT)
    assert login_seal.is_sealed(B, OTHER)
    assert login_seal.any_sealing()
    login_seal.release_instance(B)
    assert not login_seal.any_sealing(), sealed_state()


def test_release_instance_leaves_a_login_that_is_still_running():
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.release_instance(A)
    assert login_seal.sealing(A)
    assert login_seal.is_sealed(A, KEPT)  # its own end() takes it down
    login_seal.end(A)
    assert not login_seal.any_sealing(), sealed_state()


def test_release_instance_of_an_instance_that_kept_nothing_is_harmless():
    login_seal.release_instance(A)
    assert not login_seal.any_sealing()


# ------------------------------------- a late report from a login of a gone instance


def test_a_tab_a_login_could_not_close_is_not_kept_for_an_instance_that_left():
    """The losing order: ``close_instance`` released the instance while a login was
    still running in it, and the login's cleanup then reported its tab unclosed."""
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.release_instance(A)
    login_seal.end(A, unclosed=KEPT)
    assert not login_seal.is_sealed(A, KEPT)
    assert not login_seal.any_sealing(), sealed_state()


def test_a_stray_kept_by_a_login_that_was_opening_its_tab_is_not_kept_either():
    hold = login_seal.hold_new(A, [])
    login_seal.release_instance(A)
    login_seal.keep(A, KEPT)
    login_seal.release_new(A, hold)
    assert not login_seal.any_sealing(), sealed_state()


def test_a_popup_of_a_login_of_a_gone_instance_is_not_kept():
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.release_instance(A)
    login_seal.seal_popup(KEPT, "T-POPUP")
    login_seal.end(A)
    assert not login_seal.any_sealing(), sealed_state()


def test_a_new_login_under_a_reused_instance_id_keeps_its_tab_again():
    """A fleet relaunch reuses the id of the browser it replaces."""
    login_seal.begin(A)
    login_seal.release_instance(A)
    login_seal.end(A)
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.end(A, unclosed=KEPT)
    assert login_seal.is_sealed(A, KEPT)


def test_an_instance_that_had_no_login_in_flight_is_not_marked_gone():
    login_seal.release_instance(A)
    login_seal.keep(A, KEPT)
    assert login_seal.is_sealed(A, KEPT)


# ------------------------------------------------- the guard hears Chrome


async def test_a_kept_tab_is_released_when_chrome_destroys_it(endpoint):
    guard = await _guard(endpoint)
    login_seal.keep(A, KEPT)
    await endpoint.emit(*_destroyed(KEPT))
    await _wait_until(lambda: not login_seal.any_sealing(), "still sealed")
    assert not login_seal.is_sealed(A, KEPT)
    await guard.stop()


async def test_a_kept_tab_stays_sealed_while_it_is_open(endpoint):
    """What Chrome says about OTHER targets, or about this one while it lives, never
    lifts the seal; only its own ``targetDestroyed`` does. The sentinel: the guard
    reads its events in order, so once the second kept tab is gone every earlier
    event has been handled."""
    guard = await _guard(endpoint)
    login_seal.keep(A, KEPT)
    login_seal.keep(A, "T-SENTINEL")
    await endpoint.emit(*_destroyed(OTHER))
    info = {"targetInfo": {"targetId": KEPT, "type": "page", "url": "about:blank"}}
    await endpoint.emit("Target.targetInfoChanged", info)
    await endpoint.emit("Target.targetCreated", info)
    await endpoint.emit(*_destroyed("T-SENTINEL"))
    await _wait_until(
        lambda: not login_seal.is_sealed(A, "T-SENTINEL"), "sentinel not handled"
    )
    assert login_seal.is_sealed(A, KEPT)
    assert login_seal.any_sealing()
    await endpoint.emit(*_destroyed(KEPT))
    await _wait_until(lambda: not login_seal.any_sealing(), "still sealed")
    await guard.stop()


async def test_one_browsers_destroyed_target_releases_only_its_own_tab(endpoint):
    guard = await _guard(endpoint)
    login_seal.keep(A, KEPT)
    login_seal.keep(B, OTHER)
    await endpoint.emit(*_destroyed(KEPT))
    await _wait_until(lambda: not login_seal.is_sealed(A, KEPT), "not released")
    assert login_seal.is_sealed(B, OTHER)
    await guard.stop()


async def test_a_popup_kept_sealed_is_released_by_the_same_event(endpoint):
    """``tab_open._close_popup`` releases a popup only after IT saw Chrome drop it;
    one whose close failed before that stayed in the set for good."""
    guard = await _guard(endpoint)
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    assert login_seal.seal_popup(KEPT, "T-POPUP")
    login_seal.end(A)
    assert login_seal.is_sealed(A, "T-POPUP")
    await endpoint.emit(*_destroyed("T-POPUP"))
    await _wait_until(lambda: not login_seal.any_sealing(), "still sealed")
    await guard.stop()


async def test_a_tab_a_login_could_not_close_is_released_by_the_event(endpoint):
    guard = await _guard(endpoint)
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.end(A, unclosed=KEPT)
    assert login_seal.is_sealed(A, KEPT)
    await endpoint.emit(*_destroyed(KEPT))
    await _wait_until(lambda: not login_seal.any_sealing(), "still sealed")
    await guard.stop()


# ------------------------------------------------- close_instance


@pytest.fixture
def manager(monkeypatch):
    """A manager with two fake instances; nothing real is killed."""
    from stealth_chrome_devtools_mcp.embedded.in_memory_storage import (
        in_memory_storage,
    )
    from stealth_chrome_devtools_mcp.embedded.process_cleanup import process_cleanup

    monkeypatch.setattr(process_cleanup, "kill_browser_process", MagicMock())
    monkeypatch.setattr(process_cleanup, "finalize_browser_process", MagicMock())
    monkeypatch.setattr(process_cleanup, "cleanup_deferred_profiles", MagicMock())
    monkeypatch.setattr(in_memory_storage, "remove_instance", MagicMock())
    manager = BrowserManager()
    for instance_id in (A, B):
        manager._instances[instance_id] = {
            "browser": _make_fake_browser(),
            "instance": BrowserInstance(
                instance_id=instance_id, state=BrowserState.READY
            ),
        }
    return manager


async def test_close_instance_drops_what_the_instance_kept(manager):
    login_seal.keep(A, KEPT)
    login_seal.keep(B, OTHER)
    assert await manager.close_instance(A) is True
    assert not login_seal.is_sealed(A, KEPT)
    assert login_seal.is_sealed(B, OTHER)  # another browser's tab is not touched
    assert login_seal.any_sealing()
    assert await manager.close_instance(B) is True
    assert not login_seal.any_sealing(), sealed_state()


async def test_an_instance_discarded_as_dead_drops_what_it_kept(manager):
    """``list_instances`` discards a browser whose process is gone."""
    manager._instances[A]["browser"]._process = SimpleNamespace(
        poll=lambda: 1, returncode=1
    )
    manager._instances[B]["browser"]._process = SimpleNamespace(
        poll=lambda: None, returncode=None
    )
    login_seal.keep(A, KEPT)
    login_seal.keep(B, OTHER)
    await manager.list_instances()
    assert A not in manager._instances
    assert not login_seal.is_sealed(A, KEPT)
    assert login_seal.is_sealed(B, OTHER)


async def test_a_login_that_reports_its_tab_unclosed_after_close_instance_leaves_nothing(
    manager,
):
    login_seal.begin(A, 9222)
    login_seal.seal_tab(A, KEPT)
    assert await manager.close_instance(A) is True
    login_seal.end(A, unclosed=KEPT)  # the login's cleanup, after the close
    assert not login_seal.any_sealing(), sealed_state()


# ------------------------------------------ _close_tab on a browser that is gone


class _Manager:
    def __init__(self, browser):
        self.browser = browser

    async def get_browser(self, instance_id):
        return self.browser

    async def close_tab(self, instance_id, tab_id):
        return False


_TAB = SimpleNamespace(target=SimpleNamespace(target_id="T-LOGIN"))


async def test_a_tab_of_an_instance_the_backend_no_longer_has_counts_as_closed():
    assert await login_flow._close_tab(_Manager(None), A, _TAB) is True


async def test_a_tab_of_a_browser_this_backend_closed_counts_as_closed():
    browser = SimpleNamespace()
    tab_open.mark_closed(browser)
    assert await login_flow._close_tab(_Manager(browser), A, _TAB) is True


async def test_a_tab_a_live_browser_still_lists_is_not_closed(monkeypatch):
    async def listed(browser, target):
        return True

    async def nothing(*args):
        return None

    monkeypatch.setattr(login_flow, "_is_open", listed)
    monkeypatch.setattr(tab_open, "send", nothing)
    monkeypatch.setattr(login_flow, "_CLOSE_RETRY_S", 0)
    assert await login_flow._close_tab(_Manager(SimpleNamespace()), A, _TAB) is False
