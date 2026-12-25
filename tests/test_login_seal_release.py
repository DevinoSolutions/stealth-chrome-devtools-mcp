"""A tab the seal kept is dropped when Chrome says it is gone, never before (T-25399).

``login_seal`` keeps a target sealed after a login when the backend could not close
it (``keep``, ``end(..., unclosed=)``, ``seal_popup``). Until T-25399 nothing removed
such an entry: ``release`` had one caller (a popup, once its own close was confirmed),
so ``any_sealing()`` stayed true until the backend restarted and every tool call paid
for it. Now the guard's ``targetDestroyed`` handler releases the target, and a browser
that has really ended (``process_cleanup.finalize_browser_process``: no live pid, no
browser on its profile) drops what its instance had kept.

The invariant these tests pin from both sides: the seal is never lifted while the tab
is open (an event for another target, a changed address, a crash or a detach, a close
that was only tried, an instance id that left the backend while Chrome still runs do
not lift it), and it is lifted once Chrome says the target is destroyed or the browser
is gone.

Hermetic: a fake DevTools endpoint and fakes for the browser manager; no Chrome. The
real-Chrome walk of the cancel that starts all this is ``test_login_flow``'s
``test_a_tab_kept_after_a_cancelled_arming_is_released_when_chrome_closes_it``.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from nodriver.core.connection import ProtocolException

from stealth_chrome_devtools_mcp.embedded import (
    debug_port_guard,
    login_close,
    login_flow,
    login_seal,
    pid_alive,
    tab_open,
)
from stealth_chrome_devtools_mcp.embedded.browser_manager import BrowserManager
from stealth_chrome_devtools_mcp.embedded.models import BrowserInstance, BrowserState
from stealth_chrome_devtools_mcp.embedded.process_cleanup import process_cleanup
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
    assert not login_seal._gone


# ------------------------------------- a late report from a login of a gone browser


def test_a_tab_a_login_could_not_close_is_not_kept_once_its_browser_ended():
    """The losing order: the browser ended while a login was still running in it, and
    the login's cleanup then reported its tab unclosed."""
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.release_instance(A)
    login_seal.end(A, unclosed=KEPT)
    assert not login_seal.is_sealed(A, KEPT)
    assert not login_seal.any_sealing(), sealed_state()


def test_only_the_tabs_of_the_gone_login_are_refused_never_another_tab():
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.release_instance(A)
    login_seal.end(A, unclosed=OTHER)  # a tab it never sealed: kept as always
    assert login_seal.is_sealed(A, OTHER)
    assert not login_seal.is_sealed(A, KEPT)


def test_a_stray_found_while_a_login_was_opening_its_tab_is_kept_as_always():
    """The strays of an opening login are not sealed by id, so they cannot be told
    from a legitimate keep; a browser that ended cannot be probed for them either."""
    hold = login_seal.hold_new(A, [])
    login_seal.release_instance(A)
    login_seal.keep(A, KEPT)
    login_seal.release_new(A, hold)
    assert login_seal.is_sealed(A, KEPT)


def test_seal_popup_says_whether_it_kept_the_popup():
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    assert login_seal.seal_popup(KEPT, "T-POPUP") is True
    login_seal.release_instance(A)
    assert login_seal.seal_popup(KEPT, KEPT) is False  # a tab of the gone browser
    assert login_seal.seal_popup("T-nobody", "T-POPUP-2") is False
    login_seal.end(A)


def test_a_new_login_under_a_reused_instance_id_keeps_its_tab():
    """A fleet relaunch reuses the id of the browser it replaces, while the old
    login may still be in its cleanup: the old login's late report is refused and the
    new login's is kept."""
    old, new = "T-OLD", "T-NEW"
    login_seal.begin(A)
    login_seal.seal_tab(A, old)
    login_seal.release_instance(A)  # the old browser ended
    login_seal.begin(A)  # a login in the browser started under the same id
    login_seal.seal_tab(A, new)
    login_seal.end(A, unclosed=old)  # the old login's late cleanup
    login_seal.end(A, unclosed=new)
    assert login_seal.is_sealed(A, new)
    assert not login_seal.is_sealed(A, old)


def test_the_record_of_a_gone_browser_goes_when_no_login_is_in_flight():
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.release_instance(A)
    assert login_seal._gone
    login_seal.end(A)
    assert not login_seal._gone
    hold = login_seal.hold_new(A, [])
    login_seal.release_instance(A)
    assert login_seal._gone
    login_seal.release_new(A, hold)
    assert not login_seal._gone


def test_the_record_of_a_gone_browser_stays_while_a_login_is_in_flight():
    login_seal.begin(A)
    login_seal.begin(A)
    login_seal.seal_tab(A, KEPT)
    login_seal.release_instance(A)
    login_seal.end(A)
    assert login_seal._gone  # one login is still in flight
    login_seal.end(A, unclosed=KEPT)
    assert not login_seal.any_sealing(), sealed_state()
    assert not login_seal._gone


# ------------------------------------------------- the guard hears Chrome


async def test_a_kept_tab_is_released_when_chrome_destroys_it(endpoint):
    guard = await _guard(endpoint)
    login_seal.keep(A, KEPT)
    await endpoint.emit(*_destroyed(KEPT))
    await _wait_until(lambda: not login_seal.any_sealing(), "still sealed")
    assert not login_seal.is_sealed(A, KEPT)
    await guard.stop()


async def test_a_kept_tab_stays_sealed_while_it_is_open(endpoint):
    """What Chrome says about OTHER targets, or about this one while it lives (a new
    address, a crash, a detach), never lifts the seal; only its own
    ``targetDestroyed`` does. The sentinel: the guard reads its events in order, so
    once the second kept tab is gone every earlier event has been handled."""
    guard = await _guard(endpoint)
    login_seal.keep(A, KEPT)
    login_seal.keep(A, "T-SENTINEL")
    await endpoint.emit(*_destroyed(OTHER))
    info = {"targetInfo": {"targetId": KEPT, "type": "page", "url": "about:blank"}}
    await endpoint.emit("Target.targetInfoChanged", info)
    await endpoint.emit("Target.targetCreated", info)
    await endpoint.emit("Target.targetCrashed", {"targetId": KEPT, "status": "crashed"})
    await endpoint.emit(
        "Target.detachedFromTarget", {"sessionId": "S-KEPT", "targetId": KEPT}
    )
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


# ------------------------------- process_cleanup: is the browser really gone?


@pytest.fixture
def table(monkeypatch):
    """The process table and the records of ``process_cleanup``: ``live`` is the set
    of pids that count as listed, ``on_profile`` the browsers found on any profile."""
    state = SimpleNamespace(live=set(), on_profile=set())
    monkeypatch.setattr(process_cleanup, "browser_processes", {})
    monkeypatch.setattr(pid_alive, "listed", lambda pid: pid in state.live)
    monkeypatch.setattr(
        process_cleanup,
        "_get_browser_pids_for_profile",
        lambda d: set(state.on_profile),
    )
    return state


def _record(instance_id, pid=4242):
    process_cleanup.browser_processes[instance_id] = {
        "pid": pid,
        "user_data_dir": "/profile",
    }


def test_a_browser_with_no_record_is_gone(table):
    assert process_cleanup.browser_gone(A) is True


def test_a_browser_whose_pid_is_still_listed_is_not_gone(table):
    _record(A)
    table.live.add(4242)
    assert process_cleanup.browser_gone(A) is False


def test_a_browser_still_on_its_profile_is_not_gone(table):
    _record(A)
    table.on_profile.add(777)
    assert process_cleanup.browser_gone(A) is False


def test_a_browser_with_no_pid_and_none_on_its_profile_is_gone(table):
    _record(A)
    assert process_cleanup.browser_gone(A) is True
    _record(A, pid=None)
    assert process_cleanup.browser_gone(A) is True


def test_finalize_drops_the_kept_tabs_only_once_the_browser_is_gone(table):
    login_seal.keep(A, KEPT)
    _record(A)
    table.live.add(4242)
    assert process_cleanup.finalize_browser_process(A) is False
    assert login_seal.is_sealed(A, KEPT)
    table.live.clear()
    table.on_profile.add(777)
    process_cleanup.finalize_browser_process(A)
    assert login_seal.is_sealed(A, KEPT)
    table.on_profile.clear()
    process_cleanup.browser_processes.pop(A)  # no record: gone
    process_cleanup.finalize_browser_process(A)
    assert not login_seal.any_sealing(), sealed_state()


# ------------------------------------------------- close_instance and discard


@pytest.fixture
def manager(monkeypatch, table):
    """A manager with two fake instances; nothing real is killed and the process
    table is ``table``'s."""
    from stealth_chrome_devtools_mcp.embedded.in_memory_storage import (
        in_memory_storage,
    )

    monkeypatch.setattr(process_cleanup, "kill_browser_process", MagicMock())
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


def _dead(manager, instance_id):
    manager._instances[instance_id]["browser"]._process = SimpleNamespace(
        poll=lambda: 1, returncode=1
    )


def _alive(manager, instance_id):
    manager._instances[instance_id]["browser"]._process = SimpleNamespace(
        poll=lambda: None, returncode=None
    )


async def test_close_instance_drops_what_a_browser_that_ended_kept(manager):
    login_seal.keep(A, KEPT)
    login_seal.keep(B, OTHER)
    assert await manager.close_instance(A) is True
    assert not login_seal.is_sealed(A, KEPT)
    assert login_seal.is_sealed(B, OTHER)  # another browser's tab is not touched
    assert login_seal.any_sealing()
    assert await manager.close_instance(B) is True
    assert not login_seal.any_sealing(), sealed_state()


async def test_close_instance_keeps_the_seal_while_the_profile_still_has_a_live_pid(
    manager, table
):
    """The kill timed out (or the browser outlived it): the profile can be
    re-attached under the recorded id, with the login's tab still open."""
    login_seal.keep(A, KEPT)
    _record(A)
    table.live.add(4242)
    await manager.close_instance(A)
    assert A not in manager._instances
    assert login_seal.is_sealed(A, KEPT)
    # the profile is re-attached under the same id: the tab is still sealed
    manager._instances[A] = {
        "browser": _make_fake_browser(),
        "instance": BrowserInstance(instance_id=A, state=BrowserState.READY),
    }
    assert login_seal.is_sealed(A, KEPT)
    # and it is dropped once that browser really ends
    table.live.clear()
    process_cleanup.browser_processes.pop(A)
    process_cleanup.finalize_browser_process(A)
    assert not login_seal.is_sealed(A, KEPT)


async def test_close_instance_keeps_the_seal_while_a_browser_is_on_the_profile(
    manager, table
):
    login_seal.keep(A, KEPT)
    _record(A, pid=None)
    table.on_profile.add(777)
    await manager.close_instance(A)
    assert login_seal.is_sealed(A, KEPT)


async def test_an_instance_discarded_as_dead_drops_what_it_kept(manager):
    """``list_instances`` discards a browser whose process is gone."""
    _dead(manager, A)
    _alive(manager, B)
    login_seal.keep(A, KEPT)
    login_seal.keep(B, OTHER)
    await manager.list_instances()
    assert A not in manager._instances
    assert not login_seal.is_sealed(A, KEPT)
    assert login_seal.is_sealed(B, OTHER)


async def test_a_discard_keeps_the_seal_when_the_profile_still_has_a_live_pid(
    manager, table
):
    """``browser_is_alive`` counts a pid it cannot read as dead; the process table
    says otherwise, and the profile can be re-attached under the same id."""
    _dead(manager, A)
    login_seal.keep(A, KEPT)
    _record(A)
    table.live.add(4242)
    await manager.list_instances()
    assert A not in manager._instances
    assert login_seal.is_sealed(A, KEPT)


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


async def test_a_tab_of_a_browser_this_backend_closed_counts_as_closed():
    browser = SimpleNamespace()
    tab_open.mark_closed(browser)
    assert await login_flow._close_tab(_Manager(browser), A, _TAB) is True


async def test_a_tab_of_an_instance_the_backend_no_longer_has_is_not_called_closed(
    monkeypatch,
):
    """Not having the instance says nothing about Chrome: only ``mark_closed`` does."""
    monkeypatch.setattr(login_flow, "_CLOSE_RETRY_S", 0)
    assert await login_flow._close_tab(_Manager(None), A, _TAB) is False


async def test_a_tab_a_live_browser_still_lists_is_not_closed(monkeypatch):
    async def listed(browser, target):
        return True

    async def nothing(*args):
        return None

    monkeypatch.setattr(login_close, "is_open", listed)
    monkeypatch.setattr(tab_open, "send", nothing)
    monkeypatch.setattr(login_flow, "_CLOSE_RETRY_S", 0)
    monkeypatch.setattr(login_close, "WAIT_S", 0.05)
    assert await login_flow._close_tab(_Manager(SimpleNamespace()), A, _TAB) is False


# ----------------------- _close_tab: "already gone" is closed, and a slow tab is waited for
#
# A login that walked to an identity host of another origin ended with "closing the tab
# failed (ProtocolException)" and a detail that said the login's tab could not be closed,
# while the tab was in fact gone from the browser's targets a moment later. The answer
# must be the browser's own: the target list, read after the close was asked.


def _gone_error():
    return ProtocolException(
        {"message": "No target with given id found", "code": -32602}
    )


class _Listing:
    """The browser's target list for one tab: listed until ``gone_after`` seconds after
    the first read, or until ``close()`` is called, or for good (``None``)."""

    def __init__(self, gone_after):
        self.gone_after = gone_after
        self.first = None
        self.open = True

    def close(self):
        self.open = False

    async def __call__(self, browser, target):
        import time

        self.first = self.first if self.first is not None else time.monotonic()
        if self.gone_after is None:
            return self.open
        return self.open and time.monotonic() - self.first < self.gone_after


class _Raising(_Manager):
    """A manager whose ``close_tab`` raises after the tab went (its repoint after a
    close can)."""

    def __init__(self, browser, error, listing):
        super().__init__(browser)
        self.error, self.listing, self.asked = error, listing, 0

    async def close_tab(self, instance_id, tab_id):
        self.asked += 1
        self.listing.close()
        raise self.error


async def test_a_tab_gone_after_a_close_that_raised_is_closed(monkeypatch):
    """The close raised (``ProtocolException``) but the browser no longer lists the
    tab: the tab is closed, and that is read from the browser, not from the call."""
    listing = _Listing(gone_after=None)
    monkeypatch.setattr(login_close, "is_open", listing)
    monkeypatch.setattr(login_flow, "_CLOSE_RETRY_S", 0)
    monkeypatch.setattr(login_close, "WAIT_S", 0.05)

    async def send(browser, command, *args):
        raise _gone_error()

    monkeypatch.setattr(tab_open, "send", send)
    manager = _Raising(SimpleNamespace(), _gone_error(), listing)
    assert await login_flow._close_tab(manager, A, _TAB) is True
    assert manager.asked == 1


async def test_a_tab_the_browser_never_listed_is_closed_without_asking_to_close_it(
    monkeypatch,
):
    sent = []

    async def send(browser, command, *args):
        sent.append(command)

    monkeypatch.setattr(login_close, "is_open", _Listing(gone_after=0))
    monkeypatch.setattr(tab_open, "send", send)
    manager = _Raising(
        SimpleNamespace(), RuntimeError("must not be asked"), _Listing(1)
    )
    assert await login_flow._close_tab(manager, A, _TAB) is True
    assert manager.asked == 0 and sent == []


async def test_a_tab_that_takes_a_while_to_go_after_chrome_was_told_to_close_it_is_waited_for(
    monkeypatch,
):
    """A page that is slow to unload leaves its target listed for a moment after
    ``Target.closeTarget``; a second ``closeTarget`` then answers "No target with
    given id". Neither is a failure: the answer is the listing once it is empty."""
    listing = _Listing(gone_after=1.5)
    asked = []

    async def close_tab(instance_id, tab_id):
        asked.append(tab_id)
        return True  # Chrome took the close

    async def send(browser, command, *args):
        raise _gone_error()

    manager = _Manager(SimpleNamespace())
    manager.close_tab = close_tab
    monkeypatch.setattr(login_close, "is_open", listing)
    monkeypatch.setattr(tab_open, "send", send)
    assert await login_flow._close_tab(manager, A, _TAB) is True
    assert asked == ["T-LOGIN"], "a tab Chrome took the close of is not closed again"


async def test_a_tab_that_stays_listed_is_not_called_closed_and_the_wait_is_bounded(
    monkeypatch,
):
    """A real failure is never hidden: a tab the browser still lists after every wait is
    reported not closed, in a bounded time."""
    import time

    async def close_tab(instance_id, tab_id):
        return True

    manager = _Manager(SimpleNamespace())
    manager.close_tab = close_tab
    monkeypatch.setattr(login_close, "is_open", _Listing(gone_after=None))
    monkeypatch.setattr(login_close, "WAIT_S", 0.3)
    monkeypatch.setattr(login_flow, "_CLOSE_RETRY_S", 0.01)
    started = time.monotonic()
    assert await login_flow._close_tab(manager, A, _TAB) is False
    assert time.monotonic() - started < 5


async def test_a_listing_that_cannot_be_read_is_not_a_closed_tab(monkeypatch):
    async def unreadable(browser, target):
        raise ProtocolException({"message": "Target closed", "code": -32000})

    async def nothing(*args):
        return None

    monkeypatch.setattr(login_close, "is_open", unreadable)
    monkeypatch.setattr(tab_open, "send", nothing)
    monkeypatch.setattr(login_flow, "_CLOSE_RETRY_S", 0)
    monkeypatch.setattr(login_close, "WAIT_S", 0.05)
    assert await login_flow._close_tab(_Manager(SimpleNamespace()), A, _TAB) is False
